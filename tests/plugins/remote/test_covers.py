"""The covers of server songs (plan 144, W2c): the prefetch, and one download per item in flight."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, cast

import pytest
from mtee.plugins.remote.client import (  # pyright: ignore[reportMissingImports]
    NetworkError,
    RemoteClient,
)
from mtee.plugins.remote.covers import (  # pyright: ignore[reportMissingImports]
    COVER_SIZE,
    CoverStore,
    prefetch_covers,
)
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    RemoteStore,
    ServerRow,
    upsert_server_item,
)
from tests.plugins.remote.helpers import FakeLibrary, fake_job, make_context

from mtee.plugins.api import PluginContext  # pyright: ignore[reportMissingImports]

WAIT_S = 5.0
JPEG = b"\xff\xd8\xff\xe0cover"


class FakeCoverClient:
    """Serves a cover per item; counts the calls and the most running at once."""

    def __init__(self, delay: float = 0.0, fail_after: int | None = None) -> None:
        self.delay = delay
        self.fail_after = fail_after
        self.asked: list[str] = []
        self._lock = threading.Lock()
        self._running = 0
        self.most_running = 0

    def cover(self, item_id: str, size: str = "m") -> bytes | None:
        assert size == COVER_SIZE
        with self._lock:
            if self.fail_after is not None and len(self.asked) >= self.fail_after:
                raise NetworkError()
            self.asked.append(item_id)
            self._running += 1
            self.most_running = max(self.most_running, self._running)
        try:
            time.sleep(self.delay)
            return JPEG + item_id.encode()
        finally:
            with self._lock:
                self._running -= 1


class FlagJob:
    """A job whose cancellation can be set from the test."""

    def __init__(self) -> None:
        self.cancelled = False

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise RuntimeError("cancelled")

    def report_progress(self, value: float) -> None:
        del value


@pytest.fixture
def context(tmp_path: Path) -> PluginContext:
    return make_context(tmp_path, FakeLibrary([], []))


def _add_items(store: RemoteStore, count: int) -> list[str]:
    ids: list[str] = []
    with store.transaction() as conn:
        for index in range(count):
            item_id = f"item-{index:03d}"
            ids.append(item_id)
            upsert_server_item(
                conn,
                ServerRow(
                    item_id=item_id,
                    root_id="root-1",
                    relative_path=f"Artist/Album/{index:03d}.flac",
                    size_bytes=1000,
                    sha256=f"{index:064d}",
                    audio_hash=None,
                    revision=1,
                    metadata_json=None,
                    updated_at_utc="2026-11-26T10:00:00Z",
                ),
            )
    return ids


def test_prefetch_downloads_the_missing_covers_and_skips_the_others(context: PluginContext) -> None:
    store = RemoteStore(context)
    covers = CoverStore(context.data_dir)
    ids = _add_items(store, 3)
    covers.path_of(ids[1], 1).write_bytes(JPEG)  # already on disk: not asked again
    client = FakeCoverClient()

    result = prefetch_covers(context, store, covers, cast(RemoteClient, client), fake_job())

    assert result.downloaded == 2
    assert result.stopped is False
    assert client.asked == [ids[0], ids[2]]
    assert covers.path_of(ids[0], 1).read_bytes() == JPEG + ids[0].encode()
    assert covers.path_of(ids[2], 1).is_file()


def test_prefetch_runs_four_downloads_at_a_time(context: PluginContext) -> None:
    store = RemoteStore(context)
    covers = CoverStore(context.data_dir)
    _add_items(store, 12)
    client = FakeCoverClient(delay=0.05)

    result = prefetch_covers(context, store, covers, cast(RemoteClient, client), fake_job())

    assert result.downloaded == 12
    assert client.most_running == 4


def test_prefetch_stops_when_the_connection_goes_away(context: PluginContext) -> None:
    store = RemoteStore(context)
    covers = CoverStore(context.data_dir)
    _add_items(store, 10)
    client = FakeCoverClient()
    connected = {"value": True}

    def is_connected() -> bool:
        # Still connected for the first three downloads, then offline.
        return len(client.asked) < 3 and connected["value"]

    result = prefetch_covers(
        context,
        store,
        covers,
        cast(RemoteClient, client),
        fake_job(),
        is_connected=is_connected,
        workers=1,
    )

    assert result.stopped is True
    assert result.downloaded == 3
    assert len(client.asked) == 3


def test_a_network_error_stops_the_prefetch(context: PluginContext) -> None:
    store = RemoteStore(context)
    covers = CoverStore(context.data_dir)
    _add_items(store, 8)
    client = FakeCoverClient(fail_after=2)

    result = prefetch_covers(
        context, store, covers, cast(RemoteClient, client), fake_job(), workers=1
    )

    assert result.stopped is True
    assert result.downloaded == 2


def test_a_cancelled_prefetch_ends_with_the_cancellation(context: PluginContext) -> None:
    store = RemoteStore(context)
    covers = CoverStore(context.data_dir)
    _add_items(store, 5)
    job = FlagJob()
    job.cancelled = True

    with pytest.raises(RuntimeError, match="cancelled"):
        prefetch_covers(
            context, store, covers, cast(RemoteClient, FakeCoverClient()), cast(Any, job)
        )


def test_one_download_per_item_is_in_flight(tmp_path: Path) -> None:
    covers = CoverStore(tmp_path)
    calls: list[str] = []
    release = threading.Event()
    started = threading.Event()

    def fetch() -> bytes | None:
        calls.append("download")
        started.set()
        release.wait(WAIT_S)
        return JPEG

    answers: list[bytes | None] = []
    leader = threading.Thread(target=lambda: answers.append(covers.read("item-1", 1, fetch)))
    leader.start()
    assert started.wait(WAIT_S)
    # A second row of the same item, asked while the first download runs, waits for it.
    follower = threading.Thread(target=lambda: answers.append(covers.read("item-1", 1, fetch)))
    follower.start()
    time.sleep(0.05)
    release.set()
    leader.join(WAIT_S)
    follower.join(WAIT_S)

    assert calls == ["download"]
    assert answers == [JPEG, JPEG]
    assert covers.path_of("item-1", 1).read_bytes() == JPEG


def test_a_cover_already_on_disk_is_not_downloaded(tmp_path: Path) -> None:
    covers = CoverStore(tmp_path)
    covers.path_of("item-2", 3).write_bytes(JPEG)

    def fetch() -> bytes | None:
        raise AssertionError("the cover is on disk")

    assert covers.read("item-2", 3, fetch) == JPEG
