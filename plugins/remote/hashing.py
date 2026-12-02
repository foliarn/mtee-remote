"""The hashes of the local tracks: the SHA-256 of the file and the audio hash (plan 126.2).

The audio hash is the one the server computes (``server/src/mtee_remote/library/hashing.py``),
with the tags and the cover art left out, so a tag edit keeps it. For an MP3 it is the SHA-256 of
the MPEG audio frames only (``mpeg_audio.py``: ffmpeg's copied stream of an MP3 also carries
appended tag bytes). For every other format it is the SHA-256 of the copied audio stream; the
command below is the server's command, argument for argument, run without a shell.

Hashing runs on a job thread, under the read lease of each track (``context.files.read_lease``),
so a tag write never races it. The results are cached per path, size and modification time in
``remote_hash_cache``, with the time at which they were computed (``hashed_at_ns``): a file that
did not change is never hashed twice, unless it is "racy" (see ``_trusted``).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mtee.plugins.api import JobContext, PluginContext

from .mpeg_audio import MpegAudioError, mpeg_audio_hash
from .store import CachedHashes, RemoteStore

log = logging.getLogger(__name__)

CHUNK_BYTES = 1024 * 1024
AUDIO_HASH_TIMEOUT_S = 600
# Coarse file system timestamps (FAT: 2 s) can hide an edit that keeps the size: see _trusted.
RACY_MARGIN_NS = 2_000_000_000
_BATCH = 400
# Files hashed at once by hash_tracks: each runs ffmpeg and reads the whole file.
HASH_WORKERS = 3
_STREAMHASH = re.compile(r"SHA256=([0-9A-Fa-f]{64})")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Why a track has no hash: the reasons shown in the summary and in the log.
SKIP_MISSING = "missing"
SKIP_NOT_A_FILE = "not_a_file"
SKIP_UNREADABLE = "unreadable"
SKIP_BUSY = "busy"
SKIP_UNKNOWN = "unknown"


@dataclass(frozen=True)
class FileHashes:
    sha256: str
    audio_hash: str | None


@dataclass
class HashReport:
    """The hashes of the tracks that could be read, and why the others were skipped."""

    hashes: dict[str, FileHashes] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    cached: int = 0
    hashed: int = 0


def file_sha256(path: Path) -> str:
    """Return the SHA-256 (lowercase hex) of the whole file, read in 1 MiB chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def audio_hash(ffmpeg: Path, path: Path) -> str | None:
    """Return the audio hash of ``path``, or None when it cannot be computed.

    None covers a missing or non-audio file, a failed run and a timeout; the SHA-256 is then the
    only key the match can use for that file. An MP3 (extension ``.mp3``, or a file that starts as
    a layer III stream) is hashed in Python from its frames; if that is not possible (no frame
    found, free-format stream) or the file is another format, ffmpeg's streamhash is used.
    """
    try:
        return mpeg_audio_hash(path, anywhere=path.suffix.lower() == ".mp3")
    except (MpegAudioError, OSError):
        pass
    command = [
        str(ffmpeg),
        "-v",
        "error",
        "-i",
        str(path),
        "-map",
        "0:a",
        "-c",
        "copy",
        "-f",
        "streamhash",
        "-hash",
        "sha256",
        "-",
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=AUDIO_HASH_TIMEOUT_S,
            check=False,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        log.warning("The audio hash of a file could not be computed.", exc_info=True)
        return None
    if result.returncode != 0:
        return None
    lines = result.stdout.decode("ascii", errors="replace").splitlines()
    if not lines:
        return None
    found = _STREAMHASH.search(lines[0])
    return found.group(1).lower() if found else None


def hash_tracks(context: PluginContext, track_ids: Sequence[str], job: JobContext) -> HashReport:
    """Hash each track of ``track_ids`` on a job thread; skip and count those that cannot be read.

    Reports progress per track and stops when the job is cancelled (``JobCancelledError``). A
    track without a local file, a missing file and a file that cannot be read are skipped with
    their reason; the report keeps them.

    Several files are hashed at once (``HASH_WORKERS`` threads: an ffmpeg run per file is the
    slow part of a first match). The workers only read files, each under its read lease; the
    cache rows they compare with are read before, and the new hashes stored after, on this
    thread, so no worker opens a database connection.
    """
    store = RemoteStore(context)
    ffmpeg = context.ffmpeg_path()
    report = HashReport()
    ids = list(dict.fromkeys(track_ids))
    total = len(ids)
    if not total:
        return report
    known = {
        path_key(track.path) for track in context.library.tracks(ids) if track.path is not None
    }
    rows = _cache_rows(store, known)

    def one(track_id: str) -> tuple[str, _Outcome | str]:
        job.raise_if_cancelled()
        try:
            with context.files.read_lease(track_id) as path:
                return track_id, _hash_one(ffmpeg, Path(path), rows)
        except FileNotFoundError:
            return track_id, SKIP_MISSING
        except TimeoutError:
            return track_id, SKIP_BUSY
        except LookupError:
            return track_id, SKIP_UNKNOWN
        except ValueError:
            # A track without a local file: the lease refuses it with a ValueError.
            return track_id, SKIP_NOT_A_FILE
        except OSError:
            return track_id, SKIP_UNREADABLE

    for done, (track_id, outcome) in enumerate(
        _run_each(one, ids, min(HASH_WORKERS, total)), start=1
    ):
        if isinstance(outcome, str):
            report.skipped[track_id] = outcome
        else:
            report.hashes[track_id] = outcome.hashes
            if outcome.fresh is None:
                report.cached += 1
            else:
                report.hashed += 1
                _remember(store, *outcome.fresh, outcome.hashes)
        job.report_progress(done / total)
    return report


@dataclass(frozen=True)
class _Outcome:
    """The hashes of one file; ``fresh`` holds (key, size, mtime, hashed at) when computed now."""

    hashes: FileHashes
    fresh: tuple[str, int, int, int] | None


def _hash_one(ffmpeg: Path, path: Path, rows: Mapping[str, Any]) -> _Outcome:
    """The hashes of a file under its lease, from ``rows`` (the cache) when they can be trusted."""
    hashed_at_ns = time.time_ns()
    info = os.stat(path)
    key = path_key(path)
    row = rows.get(key)
    if (
        row is not None
        and row["size_bytes"] == info.st_size
        and row["mtime_ns"] == info.st_mtime_ns
    ):
        cached = _trusted(row, info.st_mtime_ns)
        if cached is not None:
            return _Outcome(FileHashes(cached.sha256, cached.audio_hash), None)
    hashes = FileHashes(file_sha256(path), audio_hash(ffmpeg, path))
    return _Outcome(hashes, (key, info.st_size, info.st_mtime_ns, hashed_at_ns))


def _cache_rows(store: RemoteStore, keys: set[str]) -> dict[str, dict[str, Any]]:
    """The cache rows of ``keys``, as plain mappings a worker thread can read."""
    found: dict[str, dict[str, Any]] = {}
    ordered = sorted(keys)
    conn = store.connection()
    for start in range(0, len(ordered), _BATCH):
        chunk = ordered[start : start + _BATCH]
        marks = ", ".join("?" for _ in chunk)
        for row in conn.execute(
            "SELECT path, size_bytes, mtime_ns, sha256, audio_hash, hashed_at_ns"
            f" FROM remote_hash_cache WHERE path IN ({marks})",
            chunk,
        ):
            found[str(row["path"])] = dict(row)
    return found


def _run_each[T, R](work: Callable[[T], R], items: Sequence[T], workers: int) -> Iterator[R]:
    """``work`` of each item, on ``workers`` threads, as they finish; the first error stops it."""
    if workers <= 1:
        for item in items:
            yield work(item)
        return
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="remote-hash")
    try:
        futures = [pool.submit(work, item) for item in items]
        for future in as_completed(futures):
            yield future.result()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def _trusted(row: Any, mtime_ns: int) -> CachedHashes | None:
    """The cached hashes of a row of the same path, size and time, when they can be trusted.

    The rule is the one of Git's "racy" entries. Two saves can keep the size and fall in the same
    clock tick (or, on a coarse file system, in the same two seconds): the cache key then does not
    change, and the second content would get the first content's hash. So an entry is trusted only
    when the file's modification time is older than the time at which the hash was computed, minus
    2 seconds (``RACY_MARGIN_NS``). A file touched in that window is hashed again, and the new
    hashes are stored with the new time. An entry without that time (stored before migration 004,
    or by another writer) is not trusted.
    """
    if row is None or row["hashed_at_ns"] is None:
        return None
    if mtime_ns >= int(row["hashed_at_ns"]) - RACY_MARGIN_NS:
        return None
    return CachedHashes(str(row["sha256"]), row["audio_hash"])


def path_key(path: str | os.PathLike[str]) -> str:
    """The key of a file in ``remote_hash_cache``: its absolute path, case-folded on Windows."""
    return os.path.normcase(os.path.abspath(path))


def trusted_hashes(
    store: RemoteStore, files: Mapping[str, tuple[int, int]]
) -> dict[str, FileHashes]:
    """The cached hashes that can be trusted for ``{key: (size, mtime_ns)}``, read in batches.

    The same rule as ``_trusted``, without a read lease: nothing of the file is read, only
    the size and time the caller took with ``os.stat``. A file that is missing here is hashed by
    ``hash_tracks`` under its lease. A pass over an unchanged library therefore reads no file and
    takes no lease.
    """
    found: dict[str, FileHashes] = {}
    keys = list(files)
    conn = store.connection()
    for start in range(0, len(keys), _BATCH):
        chunk = keys[start : start + _BATCH]
        marks = ", ".join("?" for _ in chunk)
        for row in conn.execute(
            "SELECT path, size_bytes, mtime_ns, sha256, audio_hash, hashed_at_ns"
            f" FROM remote_hash_cache WHERE path IN ({marks})",
            chunk,
        ):
            key = str(row["path"])
            size_bytes, mtime_ns = files[key]
            if int(row["size_bytes"]) != size_bytes or int(row["mtime_ns"]) != mtime_ns:
                continue
            cached = _trusted(row, mtime_ns)
            if cached is not None:
                found[key] = FileHashes(cached.sha256, cached.audio_hash)
    return found


def _remember(
    store: RemoteStore,
    key: str,
    size_bytes: int,
    mtime_ns: int,
    hashed_at_ns: int,
    hashes: FileHashes,
) -> None:
    """Store the hashes of a file with the time at which they were computed."""
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO remote_hash_cache"
            " (path, size_bytes, mtime_ns, sha256, audio_hash, hashed_at_ns)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (path) DO UPDATE SET size_bytes = excluded.size_bytes,"
            " mtime_ns = excluded.mtime_ns, sha256 = excluded.sha256,"
            " audio_hash = excluded.audio_hash, hashed_at_ns = excluded.hashed_at_ns",
            (key, size_bytes, mtime_ns, hashes.sha256, hashes.audio_hash, hashed_at_ns),
        )
