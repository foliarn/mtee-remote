"""Watch the library folders and ask a rescan of a root when its folders change.

On Linux the watcher uses inotify, called through `ctypes` (no third-party package). It watches
every folder of every root, recursively, and never reads a file. It collects the folders that
changed, per root; once a root has been quiet for `QUIET_S` seconds (at most `MAX_WAIT_S` after
its first change) it asks the library service to scan that root. The scanner compares sizes and
modification times, so unchanged files cost little. Scans go through `LibraryService.request_scan`:
one scan thread, one scan at a time, under the root lock.

Where inotify is missing (not Linux) or the kernel's watch limit is reached, the watcher logs one
warning and rescans every root every `FALLBACK_INTERVAL_S` seconds instead.

Folders whose name starts with a dot are never watched. That covers `.mtee-trash` and
`.mtee-tmp`, the server's own folders.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import logging
import os
import select
import struct
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import NamedTuple, Protocol

from mtee_remote.config import Settings
from mtee_remote.db import Database
from mtee_remote.errors import ApiError
from mtee_remote.library import store

log = logging.getLogger(__name__)

QUIET_S = 5.0
MAX_WAIT_S = 60.0
FALLBACK_INTERVAL_S = 600.0
ROOT_REFRESH_S = 60.0
_JOIN_TIMEOUT_S = 10.0
_MAX_SELECT_S = 5.0
_MAX_FOLDERS_PER_ROOT = 5000  # bound for the folder names kept for the log line

# Linux inotify constants (<sys/inotify.h>, <fcntl.h>).
IN_CLOSE_WRITE = 0x00000008
IN_MOVED_FROM = 0x00000040
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_Q_OVERFLOW = 0x00004000
IN_IGNORED = 0x00008000
IN_ONLYDIR = 0x01000000
IN_ISDIR = 0x40000000
IN_NONBLOCK = 0o4000
IN_CLOEXEC = 0o2000000

WATCH_MASK = (
    IN_CLOSE_WRITE
    | IN_MOVED_FROM
    | IN_MOVED_TO
    | IN_CREATE
    | IN_DELETE
    | IN_DELETE_SELF
    | IN_MOVE_SELF
    | IN_ONLYDIR
)
_HEADER = struct.Struct("iIII")  # wd, mask, cookie, name length
_READ_BYTES = 65536


class WatchUnavailableError(Exception):
    """inotify cannot be used here; the watcher falls back to periodic rescans."""


class WatchLimitError(WatchUnavailableError):
    """The kernel's per-user watch limit (fs.inotify.max_user_watches) is reached."""


class RawEvent(NamedTuple):
    wd: int
    mask: int
    name: str


class WatchBackend(Protocol):
    """What the watcher needs from the kernel: add and remove folder watches, read events."""

    def add(self, directory: str) -> int | None: ...
    def remove(self, wd: int) -> None: ...
    def read(self, timeout: float) -> list[RawEvent]: ...
    def wake(self) -> None: ...
    def close(self) -> None: ...


class RescanTarget(Protocol):
    """The library service: asks for a scan of one root."""

    def request_scan(self, root_id: str) -> None: ...


def is_watched_name(name: str) -> bool:
    """False for hidden names, which covers the server's `.mtee-trash` and `.mtee-tmp`."""
    return not name.startswith(".")


def _parse_events(data: bytes) -> list[RawEvent]:
    events: list[RawEvent] = []
    offset = 0
    while offset + _HEADER.size <= len(data):
        wd, mask, _cookie, length = _HEADER.unpack_from(data, offset)
        start = offset + _HEADER.size
        name = os.fsdecode(data[start : start + length].split(b"\0", 1)[0])
        events.append(RawEvent(wd, mask, name))
        offset = start + length
    return events


class InotifyBackend:
    """inotify through libc, with `ctypes`. Linux only; raises `WatchUnavailableError` elsewhere."""

    def __init__(self) -> None:
        if not sys.platform.startswith("linux"):
            raise WatchUnavailableError("inotify exists only on Linux")
        libc = ctypes.CDLL(None, use_errno=True)
        libc.inotify_init1.argtypes = [ctypes.c_int]
        libc.inotify_init1.restype = ctypes.c_int
        libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        libc.inotify_add_watch.restype = ctypes.c_int
        libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
        libc.inotify_rm_watch.restype = ctypes.c_int
        libc.read.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
        libc.read.restype = ctypes.c_ssize_t
        self._libc = libc
        fd = libc.inotify_init1(IN_NONBLOCK | IN_CLOEXEC)
        if fd < 0:
            raise WatchUnavailableError(f"inotify_init1 failed ({os.strerror(ctypes.get_errno())})")
        self._fd = fd
        self._wake_read, self._wake_write = os.pipe()
        os.set_blocking(self._wake_read, False)
        os.set_blocking(self._wake_write, False)

    def add(self, directory: str) -> int | None:
        wd = self._libc.inotify_add_watch(self._fd, os.fsencode(directory), WATCH_MASK)
        if wd >= 0:
            return int(wd)
        err = ctypes.get_errno()
        if err == errno.ENOSPC:
            raise WatchLimitError("the kernel watch limit is reached (fs.inotify.max_user_watches)")
        if err in (errno.ENOENT, errno.ENOTDIR, errno.EACCES):
            return None  # vanished or not readable: nothing to watch
        raise WatchUnavailableError(f"inotify_add_watch failed ({os.strerror(err)})")

    def remove(self, wd: int) -> None:
        # The kernel may already have dropped the watch (folder deleted): that is not an error.
        self._libc.inotify_rm_watch(self._fd, wd)

    def read(self, timeout: float) -> list[RawEvent]:
        ready, _, _ = select.select([self._fd, self._wake_read], [], [], timeout)
        if self._wake_read in ready:
            self._drain_wake()
        if self._fd not in ready:
            return []
        buf = ctypes.create_string_buffer(_READ_BYTES)
        size = self._libc.read(self._fd, buf, _READ_BYTES)
        if size < 0:
            err = ctypes.get_errno()
            if err in (errno.EAGAIN, errno.EINTR):
                return []
            raise WatchUnavailableError(f"reading inotify failed ({os.strerror(err)})")
        return _parse_events(buf.raw[:size])

    def wake(self) -> None:
        with contextlib.suppress(BlockingIOError):
            os.write(self._wake_write, b"x")

    def close(self) -> None:
        for fd in (self._fd, self._wake_read, self._wake_write):
            with contextlib.suppress(OSError):
                os.close(fd)

    def _drain_wake(self) -> None:
        while True:
            try:
                chunk = os.read(self._wake_read, 512)
            except BlockingIOError:
                return
            if not chunk:
                return


@dataclass
class _Folder:
    root_id: str
    path: str


@dataclass
class _Quiet:
    first: float
    last: float
    folders: set[str] = field(default_factory=set)


class Debouncer:
    """Per root: a scan is due once the root has been quiet for `quiet_s`, or `max_wait_s`
    after its first change, whichever comes first. Pure logic; the caller passes the clock."""

    def __init__(self, quiet_s: float, max_wait_s: float) -> None:
        self._quiet_s = quiet_s
        self._max_wait_s = max_wait_s
        self._pending: dict[str, _Quiet] = {}

    def mark(self, root_id: str, folder: str, now: float) -> None:
        entry = self._pending.get(root_id)
        if entry is None:
            entry = _Quiet(first=now, last=now)
            self._pending[root_id] = entry
        entry.last = now
        if len(entry.folders) < _MAX_FOLDERS_PER_ROOT:
            entry.folders.add(folder)

    def discard(self, root_id: str) -> None:
        self._pending.pop(root_id, None)

    def due(self, now: float) -> list[tuple[str, set[str]]]:
        ready: list[tuple[str, set[str]]] = []
        for root_id, entry in list(self._pending.items()):
            if self._deadline(entry) <= now:
                ready.append((root_id, entry.folders))
                del self._pending[root_id]
        return ready

    def next_due_in(self, now: float) -> float | None:
        if not self._pending:
            return None
        deadline = min(self._deadline(entry) for entry in self._pending.values())
        return max(0.0, deadline - now)

    def _deadline(self, entry: _Quiet) -> float:
        return min(entry.last + self._quiet_s, entry.first + self._max_wait_s)


class WatchTable:
    """Which folder each watch stands for, and what each event means. Pure logic over a
    backend, so it is tested with a fake backend on every platform."""

    def __init__(self, backend: WatchBackend, debouncer: Debouncer) -> None:
        self._backend = backend
        self._debounce = debouncer
        self._folders: dict[int, _Folder] = {}
        self._roots: dict[str, str] = {}  # root_id -> folder, for roots that are watched
        self._wanted: dict[str, str] = {}  # the roots the database listed at the last sync
        self._synced = False  # the first sync is the start: no scan for it (see sync_roots)

    @property
    def watch_count(self) -> int:
        return len(self._folders)

    @property
    def root_count(self) -> int:
        return len(self._roots)

    def sync_roots(self, roots: Mapping[str, str], now: float) -> None:
        """Make the watches match the database: drop removed roots, watch new ones.

        A root that appears after the start (created, or its folder made) is marked changed, so
        it is scanned once. The start itself marks nothing: with `MTEE_REMOTE_SCAN_INTERVAL=0`
        the server scans only on request. A root whose folder does not exist yet is tried again
        at the next sync.
        """
        self._wanted = dict(roots)
        mark_new = self._synced
        self._synced = True
        for root_id in list(self._roots):
            if root_id not in roots or self._roots[root_id] != roots[root_id]:
                self._forget_root(root_id)
        for root_id, folder in roots.items():
            if root_id in self._roots or not os.path.isdir(folder):
                continue
            self._roots[root_id] = folder
            self._add_tree(root_id, folder)
            if mark_new:
                self._debounce.mark(root_id, folder, now)

    def handle(self, event: RawEvent, now: float) -> None:
        if event.mask & IN_Q_OVERFLOW:
            # Events were lost: watch the roots again and rescan all of them.
            log.warning("inotify lost events (queue overflow): every root is rescanned.")
            for root_id in list(self._roots):
                self._forget_root(root_id)
            self.sync_roots(self._wanted, now)
            return
        if event.mask & IN_IGNORED:
            self._folders.pop(event.wd, None)
            return
        where = self._folders.get(event.wd)
        if where is None:
            return
        mask = event.mask
        if mask & IN_DELETE_SELF:
            self._folders.pop(event.wd, None)
            self._debounce.mark(where.root_id, where.path, now)
            return
        if mask & IN_MOVE_SELF:
            # The parent folder reports the move too (IN_MOVED_FROM / IN_MOVED_TO).
            self._debounce.mark(where.root_id, where.path, now)
            return
        if not event.name or not is_watched_name(event.name):
            return
        self._debounce.mark(where.root_id, where.path, now)
        if not mask & IN_ISDIR:
            return
        child = os.path.join(where.path, event.name)
        if mask & (IN_CREATE | IN_MOVED_TO):
            self._add_tree(where.root_id, child)
        elif mask & (IN_MOVED_FROM | IN_DELETE):
            self._forget_prefix(child)

    # -- internals ------------------------------------------------------------------

    def _add_tree(self, root_id: str, folder: str) -> None:
        stack = [folder]
        while stack:
            directory = stack.pop()
            wd = self._backend.add(directory)
            if wd is None:
                continue
            self._folders[wd] = _Folder(root_id, directory)
            stack.extend(_child_folders(directory))

    def _forget_root(self, root_id: str) -> None:
        for wd, folder in list(self._folders.items()):
            if folder.root_id == root_id:
                del self._folders[wd]
                self._backend.remove(wd)
        self._roots.pop(root_id, None)
        self._debounce.discard(root_id)

    def _forget_prefix(self, folder: str) -> None:
        prefix = folder + os.sep
        for wd, watched in list(self._folders.items()):
            if watched.path == folder or watched.path.startswith(prefix):
                del self._folders[wd]
                self._backend.remove(wd)


def _child_folders(directory: str) -> list[str]:
    try:
        with os.scandir(directory) as entries:
            return [
                entry.path
                for entry in entries
                if is_watched_name(entry.name) and entry.is_dir(follow_symlinks=False)
            ]
    except OSError:
        return []


def root_folders(db: Database, settings: Settings) -> dict[str, str]:
    """Return `{root_id: folder}` for every root, on the calling thread's connection."""
    conn = db.conn()
    folders: dict[str, str] = {}
    for row in conn.execute("SELECT root_id FROM roots").fetchall():
        try:
            folders[row[0]] = str(store.root_path(settings, conn, row[0]))
        except ApiError:
            continue
    return folders


class RootWatcher:
    """The watcher thread. `mode` is "off", "inotify" or "fallback" once started.

    `roots` returns `{root_id: folder}` and is called on the watcher thread; `on_exit` runs when
    the thread ends (to close its database connection). Clock, timings and backend are injectable.
    """

    def __init__(
        self,
        library: RescanTarget,
        *,
        roots: Callable[[], Mapping[str, str]],
        enabled: bool = True,
        on_exit: Callable[[], None] | None = None,
        backend_factory: Callable[[], WatchBackend] = InotifyBackend,
        quiet_s: float = QUIET_S,
        max_wait_s: float = MAX_WAIT_S,
        fallback_interval_s: float = FALLBACK_INTERVAL_S,
        refresh_s: float = ROOT_REFRESH_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._library = library
        self._roots = roots
        self._enabled = enabled
        self._on_exit = on_exit
        self._backend_factory = backend_factory
        self._quiet_s = quiet_s
        self._max_wait_s = max_wait_s
        self._fallback_interval_s = fallback_interval_s
        self._refresh_s = refresh_s
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._backend: WatchBackend | None = None
        self.mode = "off"
        self.watched_folders = 0

    def start(self) -> None:
        if self._thread is not None:
            return
        if not self._enabled:
            log.info("Folder watching is off (MTEE_REMOTE_WATCH=0).")
            return
        self._thread = threading.Thread(target=self._run, name="library-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        backend = self._backend
        if backend is not None:
            with contextlib.suppress(OSError):
                backend.wake()
        if self._thread is not None:
            self._thread.join(_JOIN_TIMEOUT_S)
            self._thread = None

    # -- thread ---------------------------------------------------------------------

    def _run(self) -> None:
        try:
            failure = self._watch_with_inotify()
            if failure is None:
                return
            self.mode = "fallback"
            log.warning(
                "Folder watching is unavailable (%s). Every root is rescanned every %s minutes"
                " instead.",
                failure,
                f"{self._fallback_interval_s / 60:g}",
            )
            self._fallback_loop()
        finally:
            if self._on_exit is not None:
                self._on_exit()

    def _watch_with_inotify(self) -> str | None:
        """Watch until stopped (returns None) or until inotify fails (returns the reason)."""
        try:
            backend = self._backend_factory()
        except Exception as exc:
            return str(exc) or type(exc).__name__
        self._backend = backend
        self.mode = "inotify"
        try:
            self._watch_loop(backend)
            return None
        except Exception as exc:
            if self._stop.is_set():
                return None
            return str(exc) or type(exc).__name__
        finally:
            self._backend = None
            backend.close()

    def _watch_loop(self, backend: WatchBackend) -> None:
        debouncer = Debouncer(self._quiet_s, self._max_wait_s)
        table = WatchTable(backend, debouncer)
        now = self._clock()
        self._refresh(table, now)
        self.watched_folders = table.watch_count
        log.info("Watching %d folders of %d roots.", table.watch_count, table.root_count)
        next_refresh = now + self._refresh_s
        while not self._stop.is_set():
            now = self._clock()
            timeout = min(_MAX_SELECT_S, max(0.0, next_refresh - now))
            due_in = debouncer.next_due_in(now)
            if due_in is not None:
                timeout = min(timeout, due_in)
            for event in backend.read(timeout):
                table.handle(event, self._clock())
            if self._stop.is_set():
                break
            now = self._clock()
            if now >= next_refresh:
                self._refresh(table, now)
                next_refresh = now + self._refresh_s
            for root_id, folders in debouncer.due(now):
                log.info("Rescanning root %s: %d changed folder(s).", root_id, len(folders))
                self._library.request_scan(root_id)
            self.watched_folders = table.watch_count

    def _refresh(self, table: WatchTable, now: float) -> None:
        try:
            roots = self._roots()
        except Exception:
            log.exception("Reading the library roots failed.")
            return
        table.sync_roots(roots, now)

    def _fallback_loop(self) -> None:
        while not self._stop.wait(self._fallback_interval_s):
            self._request_all()

    def _request_all(self) -> None:
        if self._stop.is_set():
            return
        try:
            roots = self._roots()
        except Exception:
            log.exception("Reading the library roots failed.")
            return
        for root_id in roots:
            self._library.request_scan(root_id)
