"""The covers of server songs, kept under ``<data-dir>/covers`` (plan 144, W2c).

``CoverStore.read`` returns the cover of an item: the file on disk, or a download. One download
runs per item at a time: two rows of the same item (or a row and the prefetch) share it, so the
server is asked once. ``prefetch_covers`` downloads the covers that are missing for every server
song that has no local file, four at a time, in the order of the library (relative path), and
stops when the connection goes away or the plugin unloads.

The file is keyed by the item and its revision, as before: the server exposes no album or cover
hash, so covers are not shared between the songs of one album.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from mtee.plugins.api import JobContext, PluginContext

from .client import ApiError, NetworkError, RemoteClient
from .store import RemoteStore

COVER_DIR = "covers"
# The size the player and the lists use (512 px); the server keeps the same size for both.
COVER_SIZE = "m"
PREFETCH_WORKERS = 4

_LOGGER = logging.getLogger(__name__)


@dataclass
class _Flight:
    """A download in progress: the followers wait on ``done`` and take ``data``."""

    done: threading.Event = field(default_factory=threading.Event)
    data: bytes | None = None


class CoverStore:
    """The covers on disk, and the downloads in progress (one per item)."""

    def __init__(self, data_dir: Path) -> None:
        self._folder = data_dir / COVER_DIR
        self._lock = threading.Lock()
        self._flights: dict[str, _Flight] = {}

    def path_of(self, item_id: str, revision: int) -> Path:
        self._folder.mkdir(parents=True, exist_ok=True)
        return self._folder / f"{item_id}-{revision}.jpg"

    def read(self, item_id: str, revision: int, fetch: Callable[[], bytes | None]) -> bytes | None:
        """The cover from disk, else from ``fetch`` (kept on disk); None when there is none.

        A second caller for the same item waits for the download in progress and gets its bytes.
        An error of ``fetch`` reaches the caller that started the download; the others get None.
        """
        path = self.path_of(item_id, revision)
        key = path.name
        with self._lock:
            flight = self._flights.get(key)
            leader = flight is None
            if flight is None:
                # Checked under the lock: a download that finished since the last look is on disk.
                if path.is_file():
                    return path.read_bytes()
                flight = _Flight()
                self._flights[key] = flight
        if not leader:
            flight.done.wait()
            return flight.data
        try:
            data = fetch()
            if data:
                part = path.with_name(path.name + ".part")
                part.write_bytes(data)
                os.replace(part, path)
            flight.data = data or None
            return flight.data
        finally:
            flight.done.set()
            with self._lock:
                self._flights.pop(key, None)


@dataclass
class PrefetchResult:
    """What one prefetch did: the covers downloaded, and whether it stopped before the end."""

    downloaded: int = 0
    stopped: bool = False


def prefetch_covers(
    context: PluginContext,
    store: RemoteStore,
    covers: CoverStore,
    client: RemoteClient,
    job: JobContext,
    *,
    is_connected: Callable[[], bool] = lambda: True,
    workers: int = PREFETCH_WORKERS,
) -> PrefetchResult:
    """Download the missing covers of the server songs; runs on a job thread.

    The songs with a local file are skipped (their cover is the file's). ``is_connected`` is asked
    before each download: once it is false, or the server is unreachable, nothing else starts and
    the prefetch ends. A cancelled job ends it the same way.
    """
    del context
    rows = (
        store.connection()
        .execute(
            "SELECT item_id, revision FROM remote_server_items WHERE item_id NOT IN"
            " (SELECT item_id FROM remote_links) ORDER BY relative_path COLLATE NOCASE"
        )
        .fetchall()
    )
    todo = [
        (str(row["item_id"]), int(row["revision"]))
        for row in rows
        if not covers.path_of(str(row["item_id"]), int(row["revision"])).is_file()
    ]
    result = PrefetchResult()
    stop = threading.Event()
    lock = threading.Lock()

    def fetch_one(item_id: str, revision: int) -> None:
        if stop.is_set() or not is_connected():
            stop.set()
            return
        try:
            data = covers.read(item_id, revision, lambda: client.cover(item_id, COVER_SIZE))
        except NetworkError:
            stop.set()
            return
        except ApiError as error:
            _LOGGER.debug("The cover of %s could not be read: %s", item_id, error)
            return
        if data is not None and not stop.is_set():
            with lock:
                result.downloaded += 1

    with ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="covers") as pool:
        futures = [pool.submit(fetch_one, item_id, revision) for item_id, revision in todo]
        try:
            for future in futures:
                job.raise_if_cancelled()
                future.result()
                if stop.is_set():
                    break
        finally:
            stop.set()
            for future in futures:
                future.cancel()
    result.stopped = stop.is_set() and result.downloaded < len(todo)
    return result
