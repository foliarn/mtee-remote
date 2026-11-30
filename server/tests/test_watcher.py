"""The folder watcher: debounce, event rules, fallback, the on/off switch.

The debounce and event rules run on every platform, with a fake backend. The inotify tests need
Linux and are skipped elsewhere; on other systems the watcher falls back to periodic rescans.
"""

from __future__ import annotations

import logging
import os
import struct
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from mtee_remote.app import create_app
from mtee_remote.config import Settings
from mtee_remote.watcher import (
    IN_CLOSE_WRITE,
    IN_CREATE,
    IN_DELETE_SELF,
    IN_IGNORED,
    IN_ISDIR,
    IN_MOVE_SELF,
    IN_MOVED_FROM,
    IN_MOVED_TO,
    IN_Q_OVERFLOW,
    Debouncer,
    InotifyBackend,
    RawEvent,
    RootWatcher,
    WatchLimitError,
    WatchTable,
    WatchUnavailableError,
    _parse_events,
    is_watched_name,
)

LINUX_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="inotify is a Linux kernel interface"
)


class FakeLibrary:
    """Records the roots the watcher asks to scan."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        self._lock = threading.Lock()

    def request_scan(self, root_id: str) -> None:
        with self._lock:
            self.requests.append(root_id)


class FakeBackend:
    """Stands in for inotify: remembers the folders it was asked to watch, and returns queued
    events on `read`."""

    def __init__(self, limit: int | None = None) -> None:
        self.limit = limit
        self.paths: dict[int, str] = {}
        self.added: list[str] = []
        self.removed: list[int] = []
        self.closed = False
        self._next = 1
        self._queue: list[RawEvent] = []
        self._ready = threading.Event()

    def add(self, directory: str) -> int | None:
        if self.limit is not None and len(self.paths) >= self.limit:
            raise WatchLimitError("the kernel watch limit is reached")
        if not os.path.isdir(directory):
            return None
        wd = self._next
        self._next += 1
        self.paths[wd] = directory
        self.added.append(directory)
        return wd

    def remove(self, wd: int) -> None:
        self.removed.append(wd)
        self.paths.pop(wd, None)

    def read(self, timeout: float) -> list[RawEvent]:
        if not self._queue:
            self._ready.wait(timeout)
        self._ready.clear()
        events, self._queue = self._queue, []
        return events

    def wake(self) -> None:
        self._ready.set()

    def close(self) -> None:
        self.closed = True

    def push(self, wd: int, mask: int, name: str = "") -> None:
        self._queue.append(RawEvent(wd, mask, name))
        self._ready.set()

    def wd_of(self, directory: str) -> int:
        return next(wd for wd, path in self.paths.items() if path == directory)


def wait_for(predicate: Callable[[], bool], timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


def make_tree(root: Path) -> None:
    (root / "artists" / "deep").mkdir(parents=True)
    (root / ".mtee-trash" / "old").mkdir(parents=True)
    (root / ".mtee-tmp").mkdir()


# -- debounce ------------------------------------------------------------------------


def test_debouncer_fires_after_a_quiet_period() -> None:
    debouncer = Debouncer(quiet_s=5, max_wait_s=60)
    debouncer.mark("r", "/a", 0)
    assert debouncer.due(4.9) == []
    assert debouncer.next_due_in(0) == 5
    debouncer.mark("r", "/b", 4)
    assert debouncer.due(8.9) == []
    assert debouncer.due(9.0) == [("r", {"/a", "/b"})]
    assert debouncer.next_due_in(9) is None


def test_debouncer_caps_a_busy_root_at_max_wait() -> None:
    debouncer = Debouncer(quiet_s=5, max_wait_s=60)
    for second in range(60):
        debouncer.mark("r", "/a", second)
        assert debouncer.due(second) == []
    # The root never went quiet, but 60 s passed since its first change.
    assert debouncer.due(60) == [("r", {"/a"})]


def test_debouncer_keeps_roots_apart_and_can_discard() -> None:
    debouncer = Debouncer(quiet_s=1, max_wait_s=60)
    debouncer.mark("one", "/a", 0)
    debouncer.mark("two", "/b", 0)
    debouncer.discard("two")
    assert debouncer.due(1) == [("one", {"/a"})]


def test_parse_events_reads_kernel_records() -> None:
    name = b"a.flac".ljust(16, b"\0")
    data = struct.pack("iIII", 3, IN_CLOSE_WRITE, 0, len(name)) + name
    data += struct.pack("iIII", 4, IN_ISDIR | IN_CREATE, 0, 0)
    assert _parse_events(data) == [
        RawEvent(3, IN_CLOSE_WRITE, "a.flac"),
        RawEvent(4, IN_ISDIR | IN_CREATE, ""),
    ]


def test_hidden_names_are_not_watched() -> None:
    assert is_watched_name("artists")
    assert not is_watched_name(".mtee-trash")
    assert not is_watched_name(".mtee-tmp")
    assert not is_watched_name(".hidden")


# -- event rules (fake backend, every platform) ----------------------------------------


def test_table_watches_visible_folders_only(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root)
    backend = FakeBackend()
    debouncer = Debouncer(5, 60)
    table = WatchTable(backend, debouncer)
    table.sync_roots({"r1": str(root)}, now=0)
    assert sorted(backend.paths.values()) == sorted(
        [str(root), str(root / "artists"), str(root / "artists" / "deep")]
    )
    assert (table.watch_count, table.root_count) == (3, 1)
    # The start marks nothing: the server does not scan on its own at start.
    assert debouncer.due(5) == []
    other = tmp_path / "other"
    other.mkdir()
    table.sync_roots({"r1": str(root), "r2": str(other)}, now=6)
    assert debouncer.due(11) == [("r2", {str(other)})]


def test_table_watches_a_new_folder_and_marks_the_root(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root)
    backend = FakeBackend()
    debouncer = Debouncer(5, 60)
    table = WatchTable(backend, debouncer)
    table.sync_roots({"r1": str(root)}, now=0)
    debouncer.due(10)
    (root / "fresh" / "inner").mkdir(parents=True)
    table.handle(RawEvent(backend.wd_of(str(root)), IN_CREATE | IN_ISDIR, "fresh"), 1.0)
    assert str(root / "fresh" / "inner") in backend.paths.values()
    assert debouncer.due(6) == [("r1", {str(root)})]


def test_table_marks_the_folder_of_a_file_change(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root)
    backend = FakeBackend()
    debouncer = Debouncer(5, 60)
    table = WatchTable(backend, debouncer)
    table.sync_roots({"r1": str(root)}, now=0)
    debouncer.due(10)
    artists = backend.wd_of(str(root / "artists"))
    table.handle(RawEvent(artists, IN_CLOSE_WRITE, "a.flac"), 20)
    assert debouncer.due(30) == [("r1", {str(root / "artists")})]


def test_table_ignores_hidden_names_and_server_folders(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root)
    backend = FakeBackend()
    debouncer = Debouncer(5, 60)
    table = WatchTable(backend, debouncer)
    table.sync_roots({"r1": str(root)}, now=0)
    debouncer.due(10)
    top = backend.wd_of(str(root))
    table.handle(RawEvent(top, IN_CREATE | IN_ISDIR, ".mtee-trash2"), 20)
    table.handle(RawEvent(top, IN_CLOSE_WRITE, ".part"), 20)
    table.handle(RawEvent(top, IN_MOVED_FROM | IN_ISDIR, ".mtee-tmp"), 20)
    assert table.watch_count == 3
    assert debouncer.due(100) == []


def test_table_forgets_a_folder_moved_away(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root)
    backend = FakeBackend()
    table = WatchTable(backend, Debouncer(5, 60))
    table.sync_roots({"r1": str(root)}, now=0)
    deep = backend.wd_of(str(root / "artists" / "deep"))
    table.handle(
        RawEvent(backend.wd_of(str(root / "artists")), IN_MOVED_FROM | IN_ISDIR, "deep"), 1
    )
    assert deep in backend.removed
    assert table.watch_count == 2


def test_table_watches_a_folder_moved_in(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root)
    (root / "moved" / "inner").mkdir(parents=True)
    backend = FakeBackend()
    table = WatchTable(backend, Debouncer(5, 60))
    table.sync_roots({"r1": str(root)}, now=0)
    table.handle(RawEvent(backend.wd_of(str(root)), IN_MOVED_TO | IN_ISDIR, "moved"), 1)
    assert str(root / "moved" / "inner") in backend.paths.values()


def test_table_drops_deleted_and_ignored_watches(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root)
    backend = FakeBackend()
    debouncer = Debouncer(5, 60)
    table = WatchTable(backend, debouncer)
    table.sync_roots({"r1": str(root)}, now=0)
    debouncer.due(10)
    artists = backend.wd_of(str(root / "artists"))
    table.handle(RawEvent(artists, IN_DELETE_SELF, ""), 20)
    assert table.watch_count == 2
    assert debouncer.due(30) == [("r1", {str(root / "artists")})]
    table.handle(RawEvent(artists, IN_IGNORED, ""), 31)  # already dropped: no error
    table.handle(RawEvent(backend.wd_of(str(root)), IN_MOVE_SELF, ""), 32)
    assert debouncer.due(100) == [("r1", {str(root)})]


def test_table_rewatches_everything_after_queue_overflow(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root)
    backend = FakeBackend()
    debouncer = Debouncer(5, 60)
    table = WatchTable(backend, debouncer)
    table.sync_roots({"r1": str(root)}, now=0)
    debouncer.due(10)
    table.handle(RawEvent(-1, IN_Q_OVERFLOW, ""), 20)
    assert len(backend.removed) == 3
    assert table.watch_count == 3
    assert debouncer.due(30) == [("r1", {str(root)})]


def test_table_drops_removed_roots_and_retries_missing_ones(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root)
    backend = FakeBackend()
    table = WatchTable(backend, Debouncer(5, 60))
    table.sync_roots({"r1": str(root), "r2": str(tmp_path / "missing")}, now=0)
    assert table.root_count == 1
    table.sync_roots({}, now=1)
    assert (table.watch_count, table.root_count) == (0, 0)
    assert len(backend.removed) == 3


def test_table_propagates_the_watch_limit(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root)
    table = WatchTable(FakeBackend(limit=2), Debouncer(5, 60))
    with pytest.raises(WatchLimitError):
        table.sync_roots({"r1": str(root)}, now=0)


# -- the thread (fake backend) ---------------------------------------------------------


def test_watcher_scans_a_root_after_its_folders_change(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root)
    backend = FakeBackend()
    library = FakeLibrary()
    watcher = RootWatcher(
        library,
        roots=lambda: {"r1": str(root)},
        backend_factory=lambda: backend,
        quiet_s=0.1,
        max_wait_s=5,
        refresh_s=3600,
        fallback_interval_s=3600,
    )
    watcher.start()
    try:
        assert wait_for(lambda: watcher.mode == "inotify" and watcher.watched_folders == 3)
        time.sleep(0.3)  # longer than the quiet period: the start must not have scanned
        assert library.requests == []
        backend.push(backend.wd_of(str(root / "artists")), IN_CLOSE_WRITE, "a.flac")
        assert wait_for(lambda: library.requests == ["r1"])
    finally:
        watcher.stop()
    assert backend.closed


def test_watcher_falls_back_when_inotify_is_missing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    roots = {"r1": str(tmp_path), "r2": str(tmp_path)}
    library = FakeLibrary()
    closed: list[bool] = []

    def unavailable() -> FakeBackend:
        raise WatchUnavailableError("inotify exists only on Linux")

    watcher = RootWatcher(
        library,
        roots=lambda: roots,
        backend_factory=unavailable,
        fallback_interval_s=0.05,
        on_exit=lambda: closed.append(True),
    )
    with caplog.at_level(logging.WARNING, logger="mtee_remote.watcher"):
        watcher.start()
        assert wait_for(lambda: {"r1", "r2"} <= set(library.requests))
        watcher.stop()
    assert watcher.mode == "fallback"
    assert closed == [True]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "unavailable" in warnings[0].getMessage()


def test_watcher_falls_back_when_the_watch_limit_is_reached(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root)
    library = FakeLibrary()
    watcher = RootWatcher(
        library,
        roots=lambda: {"r1": str(root)},
        backend_factory=lambda: FakeBackend(limit=1),
        fallback_interval_s=0.05,
    )
    watcher.start()
    try:
        assert wait_for(lambda: "r1" in library.requests)
    finally:
        watcher.stop()
    assert watcher.mode == "fallback"


def test_watcher_fallback_rescans_periodically(tmp_path: Path) -> None:
    library = FakeLibrary()

    def unavailable() -> FakeBackend:
        raise WatchUnavailableError("no inotify")

    watcher = RootWatcher(
        library,
        roots=lambda: {"r1": str(tmp_path)},
        backend_factory=unavailable,
        fallback_interval_s=0.05,
    )
    watcher.start()
    try:
        assert wait_for(lambda: library.requests.count("r1") >= 3)
    finally:
        watcher.stop()


def test_disabled_watcher_starts_no_thread() -> None:
    library = FakeLibrary()

    def must_not_run() -> FakeBackend:
        raise AssertionError("the backend must not be created when watching is off")

    watcher = RootWatcher(
        library, roots=lambda: {"r1": "/nowhere"}, enabled=False, backend_factory=must_not_run
    )
    watcher.start()
    watcher.stop()
    assert watcher.mode == "off"
    assert library.requests == []


def test_watcher_stops_promptly() -> None:
    watcher = RootWatcher(
        FakeLibrary(),
        roots=lambda: {},
        backend_factory=FakeBackend,
        refresh_s=3600,
    )
    watcher.start()
    assert wait_for(lambda: watcher.mode == "inotify")
    started = time.monotonic()
    watcher.stop()
    assert time.monotonic() - started < 2.0


def test_inotify_backend_refuses_on_other_systems() -> None:
    if sys.platform.startswith("linux"):
        pytest.skip("inotify is available on Linux")
    with pytest.raises(WatchUnavailableError, match="Linux"):
        InotifyBackend()


# -- real inotify (Linux) --------------------------------------------------------------


@LINUX_ONLY
def test_inotify_backend_basics(tmp_path: Path) -> None:
    backend = InotifyBackend()
    try:
        folder = tmp_path / "f"
        folder.mkdir()
        (folder / "a.flac").write_bytes(b"x")
        assert backend.add(str(folder)) is not None
        assert backend.add(str(folder / "a.flac")) is None  # a file is not watched
        assert backend.add(str(tmp_path / "gone")) is None
        assert backend.read(0) == []
    finally:
        backend.close()


@LINUX_ONLY
def test_inotify_sees_files_copied_by_hand(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root)
    library = FakeLibrary()
    watcher = RootWatcher(
        library,
        roots=lambda: {"r1": str(root)},
        quiet_s=0.3,
        max_wait_s=5,
        refresh_s=3600,
        fallback_interval_s=3600,
    )
    watcher.start()
    try:
        assert wait_for(lambda: watcher.mode == "inotify" and watcher.watched_folders == 3)
        (root / "artists" / "new.flac").write_bytes(b"x")
        assert wait_for(lambda: "r1" in library.requests)
        library.requests.clear()
        # A folder made by hand, then a file in it: the new folder is watched in time.
        (root / "fresh").mkdir()
        assert wait_for(lambda: "r1" in library.requests)
        library.requests.clear()
        (root / "fresh" / "b.flac").write_bytes(b"x")
        assert wait_for(lambda: "r1" in library.requests)
    finally:
        watcher.stop()


@LINUX_ONLY
def test_inotify_ignores_the_servers_own_folders(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root)
    library = FakeLibrary()
    watcher = RootWatcher(
        library,
        roots=lambda: {"r1": str(root)},
        quiet_s=0.3,
        max_wait_s=5,
        refresh_s=3600,
        fallback_interval_s=3600,
    )
    watcher.start()
    try:
        assert wait_for(lambda: watcher.mode == "inotify" and watcher.watched_folders == 3)
        (root / ".mtee-trash" / "old" / "x.flac").write_bytes(b"x")
        time.sleep(1.0)  # longer than the quiet period: nothing may be requested
        assert library.requests == []
    finally:
        watcher.stop()


# -- the switch and the server ---------------------------------------------------------


def test_watch_switch_reads_on_and_off() -> None:
    base = {"MTEE_REMOTE_DATA": "/d", "MTEE_REMOTE_MUSIC": "/m"}
    assert Settings.from_env(base).watch is True
    for value in ("1", "true", "yes", "on"):
        assert Settings.from_env({**base, "MTEE_REMOTE_WATCH": value}).watch is True
    for value in ("0", "false", "no", "off"):
        assert Settings.from_env({**base, "MTEE_REMOTE_WATCH": value}).watch is False
    with pytest.raises(ValueError, match="MTEE_REMOTE_WATCH"):
        Settings.from_env({**base, "MTEE_REMOTE_WATCH": "maybe"})


def test_server_watcher_is_on_by_default(app: Starlette) -> None:
    with TestClient(app):
        watcher = app.state.watcher
        assert watcher.mode in ("inotify", "fallback")


def test_server_watcher_is_off_with_the_switch(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data", music_dir=tmp_path / "music", watch=False)
    settings.music_dir.mkdir()
    app = create_app(settings)
    with TestClient(app):
        assert app.state.watcher.mode == "off"
