"""Analysis of the server's songs on the server's CPU (plan 144, W2a).

A background worker analyses every present item that no device has analysed (no `analysis` track
data layer for its user), one at a time, at a low priority. An item requested by
`POST /api/v1/items/{id}/analyse` goes first. The results are stored as the user's track data
layers `analysis`, `loudness` and, when none is kept yet, `waveform`, through the same function the
`PUT /api/v1/records/track-data/{id}` route uses, so a journal `track_data` entry is written and the
devices pull the layers like any other change.

The analysis is the core's own: the same feature extractor, tempo, key, loudness and waveform
reduction as `mtee.services.audio_analyzer.AudioAnalyzer`, fed by ffmpeg with the server's ffmpeg
(`mtee_remote.tools`). The core's decoder and file-access coordinator are device-side, so the server
decodes its own files with the same PCM format; the measurements are the core's.

`MTEE_REMOTE_ANALYSE=0` turns the worker off (no thread, the request route answers 409).
"""

from __future__ import annotations

import base64
import logging
import os
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mtee.domain.analysis import (
    ANALYSIS_ALGORITHM_VERSION,
    LOUDNESS_ALGORITHM_VERSION,
    AnalysisSettings,
)
from mtee.domain.loudness import LoudnessResult
from mtee.domain.musical_key import MusicalKey
from mtee.domain.waveform import WaveformPoints
from mtee.services.analysis.features import ENVELOPE_RATE, SAMPLE_RATE, FeatureExtractor
from mtee.services.analysis.key import estimate_key
from mtee.services.analysis.loudness import LoudnessMeter
from mtee.services.analysis.tempo import estimate_tempo
from mtee.services.analysis.waveform import reduce_waveform

from mtee_remote import records, tools
from mtee_remote.config import Settings
from mtee_remote.db import Database
from mtee_remote.library import store
from mtee_remote.paths import disk_path

log = logging.getLogger(__name__)

ENV_SWITCH = "MTEE_REMOTE_ANALYSE"
NICE_INCREMENT = 10
IDLE_S = 60.0
RETRY_FAILED_S = 6 * 3600.0
# A multiple of the 4 bytes of one stereo 16-bit frame.
BLOCK_BYTES = 256 * 1024
_JOIN_TIMEOUT_S = 10.0
_ANALYSIS_LAYER = "analysis"

__all__ = [
    "AnalysisError",
    "AnalysisLayers",
    "AnalysisStoppedError",
    "AnalysisWorker",
    "analyse_file",
    "enabled",
]


class AnalysisError(Exception):
    """The song cannot be analysed; the message says why, readably."""


class AnalysisStoppedError(Exception):
    """The worker stopped while the song was being analysed."""


@dataclass(frozen=True, slots=True)
class AnalysisLayers:
    """The layers one analysis produced, as the JSON the server keeps, and the audio duration."""

    analysis: dict[str, Any]
    loudness: dict[str, Any]
    waveform: dict[str, Any]
    duration_us: int


def enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Whether the worker runs: `MTEE_REMOTE_ANALYSE` is off only when it is set to `0`."""
    source: Mapping[str, str] = os.environ if environ is None else environ
    return str(source.get(ENV_SWITCH, "1")).strip() != "0"


def _decode(path: Path, is_cancelled: Callable[[], bool]) -> Iterator[bytes]:
    """Yield the first audio stream as stereo 16-bit little-endian PCM at the core's rate.

    Each block holds whole stereo frames only. One ffmpeg process, no shell, stdin closed; its
    stderr goes to a temporary file kept for the error message.
    """
    try:
        ffmpeg = tools.ffmpeg_path()
    except RuntimeError as error:
        raise AnalysisError(str(error)) from None
    command = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-f",
        "s16le",
        "-acodec",
        "pcm_s16le",
        "-ar",
        str(SAMPLE_RATE),
        "-ac",
        "2",
        "pipe:1",
    ]
    with tempfile.TemporaryFile() as stderr:
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr
        )
        try:
            assert process.stdout is not None
            carry = b""
            while True:
                if is_cancelled():
                    raise AnalysisStoppedError("the analysis was stopped")
                chunk = process.stdout.read(BLOCK_BYTES)
                if not chunk:
                    break
                data = carry + chunk
                usable = len(data) - len(data) % 4
                carry = data[usable:]
                if usable:
                    yield data[:usable]
            code = process.wait()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if code != 0:
            stderr.seek(0)
            text = stderr.read(2000).decode("utf-8", "replace").strip()
            raise AnalysisError(text or "ffmpeg could not read the audio.")


def analyse_file(
    path: Path,
    *,
    settings: AnalysisSettings | None = None,
    is_cancelled: Callable[[], bool] = lambda: False,
    now: datetime | None = None,
) -> AnalysisLayers:
    """Analyse one audio file with the core's features and return its layers.

    The tempo range comes from `AnalysisSettings` (70 to 180 BPM by default), as on a device. A
    value that cannot be measured (no steady pulse, no tonal evidence, silence) is `None`.
    """
    chosen = (settings or AnalysisSettings()).normalized()
    extractor = FeatureExtractor(rhythm=True, tonality=True)
    meter = LoudnessMeter(SAMPLE_RATE)
    for block in _decode(path, is_cancelled):
        extractor.feed(block)
        meter.feed(block)
    features = extractor.finish()
    if features.frames < 1:
        raise AnalysisError("No decodable audio frames were found.")
    duration_us = features.duration_us
    waveform: WaveformPoints = reduce_waveform(
        features.waveform_low,
        features.waveform_high,
        features.waveform_sumsq,
        features.waveform_count,
        duration_us,
    )
    tempo = estimate_tempo(
        features.onset_envelope, ENVELOPE_RATE, float(chosen.bpm_min), float(chosen.bpm_max)
    )
    key_estimate = estimate_key(features.pitch_profile, features.bass_profile)
    key: MusicalKey | None = key_estimate.key if key_estimate is not None else None
    measured: LoudnessResult = meter.finish()
    stamp = (now or datetime.now(UTC)).isoformat(timespec="seconds")
    analysis: dict[str, Any] = {
        "bpm": tempo.bpm if tempo is not None else None,
        "key_tonic": key.tonic if key is not None else None,
        "key_minor": key.minor if key is not None else None,
        "bpm_user_edited": False,
        "key_user_edited": False,
        "source_duration_us": duration_us,
        "algorithm_version": ANALYSIS_ALGORITHM_VERSION,
        "analyzed_at_utc": stamp,
    }
    loudness: dict[str, Any] = {
        "integrated_lufs": measured.integrated_lufs,
        "sample_peak_dbfs": measured.sample_peak_dbfs,
        "loudness_version": LOUDNESS_ALGORITHM_VERSION,
        "source_duration_us": duration_us,
    }
    wave: dict[str, Any] = {
        "duration_us": waveform.duration_us,
        "points": base64.b64encode(waveform.to_bytes()).decode("ascii"),
    }
    return AnalysisLayers(analysis, loudness, wave, duration_us)


@dataclass(frozen=True, slots=True)
class _Song:
    user_id: str
    item_id: str
    root_id: str
    relative_path: str


def _lower_priority() -> None:
    """Lower the priority of the worker thread; on Linux its ffmpeg children inherit it."""
    nice = getattr(os, "nice", None)
    if nice is None:
        return
    try:
        nice(NICE_INCREMENT)
    except OSError:
        log.info("The analysis worker could not lower its priority.")


class AnalysisWorker:
    """The analysis of the server's songs on one background thread with its own connection.

    `request` puts an item first in the queue; the other songs are taken in item order. A song
    that fails is skipped for `retry_s` seconds, so a broken file does not block the others.
    """

    def __init__(
        self,
        db: Database,
        settings: Settings,
        *,
        idle_s: float = IDLE_S,
        retry_s: float = RETRY_FAILED_S,
    ) -> None:
        self._db = db
        self._settings = settings
        self._idle_s = idle_s
        self._retry_s = retry_s
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._queue: list[tuple[str, str]] = []
        self._failed: dict[tuple[str, str], float] = {}
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="analysis", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(_JOIN_TIMEOUT_S)
            self._thread = None

    def request(self, user_id: str, item_id: str) -> None:
        """Analyse this item next; an earlier failure of it no longer holds it back."""
        key = (user_id, item_id)
        with self._lock:
            if key not in self._queue:
                self._queue.append(key)
            self._failed.pop(key, None)
        self._wake.set()

    def _run(self) -> None:
        _lower_priority()
        try:
            while not self._stop.is_set():
                song = self._next()
                if song is None:
                    self._wake.wait(self._idle_s)
                    self._wake.clear()
                    continue
                try:
                    self._analyse(song)
                except Exception:
                    log.exception("The analysis of item %s stopped unexpectedly.", song.item_id)
                    self._mark_failed((song.user_id, song.item_id))
        finally:
            self._db.close()

    def _mark_failed(self, key: tuple[str, str]) -> None:
        """Skip the song for `retry_s` seconds and take it out of the requested queue."""
        with self._lock:
            self._failed[key] = time.monotonic()
            if key in self._queue:
                self._queue.remove(key)

    def _in_retry(self, key: tuple[str, str], now: float) -> bool:
        with self._lock:
            failed_at = self._failed.get(key)
        return failed_at is not None and now - failed_at < self._retry_s

    def _next(self) -> _Song | None:
        conn = self._db.conn()
        now = time.monotonic()
        with self._lock:
            requested = list(self._queue)
        for key in requested:
            if self._in_retry(key, now):
                continue
            song = self._requested_song(key)
            if song is not None:
                return song
            with self._lock:
                if key in self._queue:
                    self._queue.remove(key)
        rows = conn.execute(
            "SELECT i.user_id, i.item_id, i.root_id, i.relative_path FROM items i"
            " WHERE i.state = 'present' AND NOT EXISTS (SELECT 1 FROM record_track_data r"
            " WHERE r.user_id = i.user_id AND r.item_id = i.item_id AND r.layer = ?)"
            " ORDER BY i.item_id",
            (_ANALYSIS_LAYER,),
        ).fetchall()
        for row in rows:
            key = (str(row["user_id"]), str(row["item_id"]))
            if self._in_retry(key, now):
                continue
            return _Song(key[0], key[1], str(row["root_id"]), str(row["relative_path"]))
        return None

    def _requested_song(self, key: tuple[str, str]) -> _Song | None:
        """The requested song when it still needs analysis; ``None`` when it is done or gone."""
        conn = self._db.conn()
        row = conn.execute(
            "SELECT root_id, relative_path FROM items WHERE user_id = ? AND item_id = ?"
            " AND state = 'present'",
            key,
        ).fetchone()
        if row is None:
            return None
        layers = records.get_track_data(self._db, key[0], key[1])["layers"]
        if _ANALYSIS_LAYER in layers:
            return None
        return _Song(key[0], key[1], str(row["root_id"]), str(row["relative_path"]))

    def _analyse(self, song: _Song) -> None:
        key = (song.user_id, song.item_id)
        started = time.monotonic()
        try:
            root = store.root_path(self._settings, self._db.conn(), song.root_id)
            path = disk_path(root, song.relative_path)
            result = analyse_file(path, is_cancelled=self._stop.is_set, now=datetime.now(UTC))
        except AnalysisStoppedError:
            return
        except Exception as error:
            self._mark_failed(key)
            log.warning("The analysis of item %s failed: %s", song.item_id, error)
            return
        if self._stop.is_set():
            return
        existing = records.get_track_data(self._db, song.user_id, song.item_id)["layers"]
        if _ANALYSIS_LAYER in existing:
            # A device analysed the song meanwhile: its result stays.
            return
        layers: dict[str, Any] = {"analysis": result.analysis, "loudness": result.loudness}
        if "waveform" not in existing:
            layers["waveform"] = result.waveform
        records.put_track_data(self._db, song.user_id, song.item_id, layers)
        log.info(
            "Item %s analysed on the server in %.1f s (%.0f s of audio).",
            song.item_id,
            time.monotonic() - started,
            result.duration_us / 1_000_000,
        )
