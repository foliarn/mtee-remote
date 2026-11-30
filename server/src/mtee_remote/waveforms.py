"""The waveform of an item, computed on the server with ffmpeg (plan 143 D).

The first audio stream of the file is decoded to mono 16-bit PCM at 22050 Hz. Its samples are
binned in 20 ms slices (the core's analysis bins), each slice keeps its minimum, maximum and energy,
and the bins are reduced to the core's fixed 1200 points by the core's own reduction
(``mtee.services.analysis.waveform.reduce_waveform``). The stored bytes are the core's format
(``mtee.domain.waveform.WaveformPoints.to_bytes``), so a device stores them as they are.

Decoding is one ffmpeg process with no shell and stdin closed; its stderr goes to a temporary file.
The result is kept per item and revision in ``item_waveforms`` (migration 0004).
"""

from __future__ import annotations

import logging
import sqlite3
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from mtee.domain.analysis import WAVEFORM_ALGORITHM_VERSION
from mtee.domain.waveform import WaveformPoints
from mtee.services.analysis.waveform import reduce_waveform

from mtee_remote import clock, tools
from mtee_remote.db import Database

log = logging.getLogger(__name__)

# The core's analysis rate and its 20 ms bins (see mtee.services.analysis.features).
DECODE_RATE = 22_050
BIN_SAMPLES = DECODE_RATE // 50
_READ_BYTES = 1024 * 1024
_TIMEOUT_S = 900
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

__all__ = [
    "WaveformError",
    "compute",
    "save",
    "stored",
]


class WaveformError(Exception):
    """The waveform of a file cannot be computed; the message says why, readably."""


def compute(path: Path) -> WaveformPoints:
    """Decode ``path`` and return its 1200-point waveform; ``WaveformError`` without audio."""
    try:
        ffmpeg = tools.ffmpeg_path()
    except RuntimeError as error:
        raise WaveformError(str(error)) from None
    command = [
        ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(DECODE_RATE),
        "-f",
        "s16le",
        "-",
    ]
    with tempfile.TemporaryFile() as stderr:
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=stderr,
                creationflags=_CREATE_NO_WINDOW,
            )
        except OSError as error:
            raise WaveformError(f"ffmpeg could not start: {error}") from None
        try:
            bins, frames = _bins(process)
            code = process.wait(timeout=_TIMEOUT_S)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if code != 0:
            stderr.seek(0)
            tail = stderr.read().decode("utf-8", "replace").strip()[-300:]
            raise WaveformError(f"ffmpeg failed on this file: {tail}")
    if frames == 0:
        raise WaveformError("No decodable audio frames were found for the waveform.")
    low, high, sumsq, count = bins
    try:
        return reduce_waveform(
            low, high, sumsq, count, duration_us=frames * 1_000_000 // DECODE_RATE
        )
    except ValueError as error:
        raise WaveformError(str(error)) from None


def _bins(process: subprocess.Popen[bytes]) -> tuple[tuple[Any, Any, Any, Any], int]:
    """Read the PCM of ``process`` and return its 20 ms bins and the number of samples."""
    lows: list[np.ndarray] = []
    highs: list[np.ndarray] = []
    sums: list[np.ndarray] = []
    counts: list[np.ndarray] = []
    frames = 0
    pending = np.zeros(0, dtype=np.int16)
    leftover = b""
    stdout = process.stdout
    assert stdout is not None
    while raw := stdout.read(_READ_BYTES):
        buffer = leftover + raw
        usable = len(buffer) - len(buffer) % 2
        leftover = buffer[usable:]
        samples = np.frombuffer(buffer[:usable], dtype="<i2")
        pending = np.concatenate((pending, samples)) if pending.size else samples
        whole = (pending.size // BIN_SAMPLES) * BIN_SAMPLES
        if whole:
            _append_bins(pending[:whole].reshape(-1, BIN_SAMPLES), lows, highs, sums, counts)
            frames += whole
            pending = pending[whole:]
    if pending.size:
        _append_bins(pending.reshape(1, -1), lows, highs, sums, counts)
        frames += pending.size
    if not lows:
        return (np.zeros(0), np.zeros(0), np.zeros(0), np.zeros(0)), 0
    return (
        (np.concatenate(lows), np.concatenate(highs), np.concatenate(sums), np.concatenate(counts)),
        frames,
    )


def _append_bins(
    bins: np.ndarray,
    lows: list[np.ndarray],
    highs: list[np.ndarray],
    sums: list[np.ndarray],
    counts: list[np.ndarray],
) -> None:
    wide = bins.astype(np.int64)
    lows.append(wide.min(axis=1))
    highs.append(wide.max(axis=1))
    sums.append((wide * wide).sum(axis=1))
    counts.append(np.full(bins.shape[0], bins.shape[1], dtype=np.int64))


def stored(conn: sqlite3.Connection, item_id: str, revision: int) -> WaveformPoints | None:
    """The waveform kept for this revision of the item, or ``None`` when there is none."""
    row = conn.execute(
        "SELECT duration_us, points FROM item_waveforms"
        " WHERE item_id = ? AND revision = ? AND algorithm_version = ?",
        (item_id, revision, WAVEFORM_ALGORITHM_VERSION),
    ).fetchone()
    if row is None:
        return None
    try:
        return WaveformPoints.from_bytes(int(row["duration_us"]), bytes(row["points"]))
    except ValueError:
        return None


def save(db: Database, item_id: str, revision: int, points: WaveformPoints) -> None:
    """Keep the waveform of one revision of an item, replacing the one kept before."""
    with db.transaction() as tx:
        tx.conn.execute(
            "INSERT INTO item_waveforms(item_id, revision, duration_us, algorithm_version,"
            " points, computed_at_utc) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(item_id) DO UPDATE SET revision = excluded.revision,"
            " duration_us = excluded.duration_us, algorithm_version = excluded.algorithm_version,"
            " points = excluded.points, computed_at_utc = excluded.computed_at_utc",
            (
                item_id,
                revision,
                points.duration_us,
                WAVEFORM_ALGORITHM_VERSION,
                points.to_bytes(),
                clock.to_iso(clock.utc_now()),
            ),
        )


class Workers:
    """The waveforms being computed on this server, and the last failure of each (plan 143 D).

    One computation per (item, revision) at a time. A failure is reported once, by the request that
    asked next, and the next request starts the computation again.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: set[tuple[str, int]] = set()
        self._failed: dict[tuple[str, int], str] = {}

    def start(self, key: tuple[str, int], job: Callable[[], None]) -> bool:
        """Start ``job`` in a thread unless this key is computed already; True when started."""
        with self._lock:
            if key in self._running:
                return False
            self._running.add(key)
        thread = threading.Thread(target=job, name="waveform", daemon=True)
        thread.start()
        return True

    def failure(self, key: tuple[str, int]) -> str | None:
        """Return and forget the failure of this key, if the last computation failed."""
        with self._lock:
            return self._failed.pop(key, None)

    def finish(self, key: tuple[str, int], error: str | None = None) -> None:
        with self._lock:
            self._running.discard(key)
            if error is not None:
                self._failed[key] = error
