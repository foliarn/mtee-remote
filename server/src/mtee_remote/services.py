"""Background services of the server.

`start` runs when the application starts and `stop` when it shuts down.
"""

from __future__ import annotations

import logging
import threading
from functools import partial
from pathlib import Path

from starlette.applications import Starlette

from mtee_remote import trash
from mtee_remote.analysis import AnalysisWorker
from mtee_remote.analysis import enabled as analysis_enabled
from mtee_remote.config import Settings
from mtee_remote.db import Database
from mtee_remote.library.service import LibraryService
from mtee_remote.streaming import settings as streaming_settings
from mtee_remote.streaming.cache import TranscodeCache
from mtee_remote.watcher import RootWatcher, root_folders

log = logging.getLogger(__name__)

GIGABYTE = 1024**3
HOUSEKEEPING_FIRST_S = 60.0
HOUSEKEEPING_EVERY_S = 24 * 3600.0
_JOIN_TIMEOUT_S = 10.0


def start(app: Starlette) -> None:
    """Start the library service (scan and hash threads), the folder watcher, the daily
    housekeeping and the transcode cache.

    The streaming settings are read here, once: a changed setting applies at the next start.
    The results are `app.state.streaming_settings` and `app.state.transcodes`.
    """
    settings = app.state.settings
    service = LibraryService(app.state.db, settings)
    app.state.library = service
    service.start()

    watcher = RootWatcher(
        service,
        roots=partial(root_folders, app.state.db, settings),
        enabled=settings.watch,
        on_exit=app.state.db.close,
    )
    app.state.watcher = watcher
    watcher.start()

    housekeeping = Housekeeping(app.state.db, settings)
    app.state.housekeeping = housekeeping
    housekeeping.start()

    streaming = streaming_settings.server_streaming_settings(app.state.db.conn())
    app.state.streaming_settings = streaming
    cache_dir: Path = settings.data_dir / "cache" / "transcodes"
    cache = TranscodeCache(
        cache_dir,
        max_concurrent=int(streaming["max_transcodes"]),
        limit_bytes=int(streaming["cache_limit_gb"]) * GIGABYTE,
        music_dir=settings.music_dir,
    )
    cache.clear_stale_parts()
    app.state.transcodes = cache

    # The server's own analysis of the songs no device analysed (plan 144, W2a). Off with
    # MTEE_REMOTE_ANALYSE=0.
    analysis: AnalysisWorker | None = None
    if analysis_enabled():
        analysis = AnalysisWorker(app.state.db, settings)
        analysis.start()
    app.state.analysis = analysis


async def stop(app: Starlette) -> None:
    """Stop the background services: the analysis worker, the watcher and housekeeping, the library
    threads, then running transcodes."""
    analysis: AnalysisWorker | None = getattr(app.state, "analysis", None)
    if analysis is not None:
        analysis.stop()
    watcher: RootWatcher | None = getattr(app.state, "watcher", None)
    if watcher is not None:
        watcher.stop()
    housekeeping: Housekeeping | None = getattr(app.state, "housekeeping", None)
    if housekeeping is not None:
        housekeeping.stop()
    service: LibraryService | None = getattr(app.state, "library", None)
    if service is not None:
        service.stop()
    cache: TranscodeCache | None = getattr(app.state, "transcodes", None)
    if cache is not None:
        await cache.close()


def purge_old_trash(db: Database, settings: Settings) -> tuple[int, int] | None:
    """Empty the trash entries older than the admin's setting (`trash.trash_days`, 30 by default).

    Returns (count, bytes), or None when the setting is 0 (auto-empty off).
    """
    days = trash.trash_days(db)
    if days <= 0:
        return None
    count, size = trash.purge_older_than(db, settings, days=days)
    log.info(
        "Trash auto-empty: purged %d entries (%d bytes) trashed more than %d days ago.",
        count,
        size,
        days,
    )
    return count, size


def run_housekeeping(db: Database, settings: Settings) -> None:
    """One housekeeping pass. A failure is logged, never raised: the next pass tries again."""
    try:
        purge_old_trash(db, settings)
    except Exception:
        log.exception("Trash auto-empty failed.")


class Housekeeping:
    """The daily housekeeping, on its own thread and database connection. The first pass runs
    `first_s` seconds after start, then one every `every_s` seconds."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        *,
        first_s: float = HOUSEKEEPING_FIRST_S,
        every_s: float = HOUSEKEEPING_EVERY_S,
    ) -> None:
        self._db = db
        self._settings = settings
        self._first_s = first_s
        self._every_s = every_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="housekeeping", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(_JOIN_TIMEOUT_S)
            self._thread = None

    def _run(self) -> None:
        try:
            if self._stop.wait(self._first_s):
                return
            while True:
                run_housekeeping(self._db, self._settings)
                if self._stop.wait(self._every_s):
                    return
        finally:
            self._db.close()
