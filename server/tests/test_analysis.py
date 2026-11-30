"""The server's own analysis of its songs (plan 144, W2a): the worker, the layers it writes, the
priority route and the switch."""

from __future__ import annotations

import base64
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from conftest import MakeDevice, MakeUser
from mtee_remote import analysis, records
from mtee_remote.config import Settings
from mtee_remote.library import store
from mtee_remote.paths import disk_path
from test_records import _item

RATE = 22_050


def write_click_track(path: Path, seconds: float, bpm: float = 120.0) -> None:
    """A stereo WAV of clicks at `bpm` over a quiet tone: a steady pulse the tempo can find."""
    count = int(RATE * seconds)
    time_axis = np.arange(count) / RATE
    tone = 0.1 * np.sin(2 * np.pi * 220.0 * time_axis)
    clicks = np.zeros(count)
    period = int(RATE * 60.0 / bpm)
    decay = np.linspace(1.0, 0.0, 400)
    for start in range(0, count, period):
        width = min(len(decay), count - start)
        clicks[start : start + width] += 0.9 * decay[:width]
    mono = np.clip(tone + clicks, -1.0, 1.0)
    pcm = (mono * 32767).astype("<i2")
    stereo = np.stack([pcm, pcm], axis=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(2)
        writer.setsampwidth(2)
        writer.setframerate(RATE)
        writer.writeframes(stereo.tobytes())


def _item_with_file(app: Starlette, settings: Settings, user: Any, name: str) -> str:
    """A present item of `user` whose file is written in its library folder."""
    item_id = _item(app, user, relative_path=name)
    conn = app.state.db.conn()
    row = conn.execute("SELECT root_id FROM items WHERE item_id = ?", (item_id,)).fetchone()
    root = store.root_path(settings, conn, str(row["root_id"]))
    write_click_track(disk_path(root, name), seconds=12.0)
    return item_id


def _worker(app: Starlette, settings: Settings) -> analysis.AnalysisWorker:
    return analysis.AnalysisWorker(app.state.db, settings, idle_s=0.05, retry_s=3600.0)


def _layers(app: Starlette, user_id: str, item_id: str) -> dict[str, Any]:
    return records.get_track_data(app.state.db, user_id, item_id)["layers"]


def _journal_kinds(app: Starlette, user_id: str) -> list[str]:
    rows = (
        app.state.db.conn()
        .execute("SELECT kind FROM journal WHERE user_id = ? ORDER BY seq", (user_id,))
        .fetchall()
    )
    return [str(row["kind"]) for row in rows]


def test_analyse_file_measures_tempo_key_loudness_and_waveform(tmp_path: Path) -> None:
    path = tmp_path / "clicks.wav"
    write_click_track(path, seconds=30.0, bpm=120.0)
    started = time.perf_counter()
    result = analysis.analyse_file(path)
    seconds = time.perf_counter() - started
    print(f"\nanalysis of 30 s of audio on this machine: {seconds:.2f} s")
    assert result.duration_us == pytest.approx(30_000_000, abs=50_000)
    assert result.analysis["bpm"] is not None
    assert 110 <= result.analysis["bpm"] <= 130
    assert result.analysis["algorithm_version"] >= 1
    assert result.analysis["bpm_user_edited"] is False
    assert result.loudness["integrated_lufs"] is not None
    assert result.loudness["loudness_version"] >= 1
    points = base64.b64decode(result.waveform["points"], validate=True)
    # 1200 points of (minimum, maximum, RMS): 6 bytes each, the core's `<hhH` records.
    assert len(points) == 1200 * 6
    assert result.waveform["duration_us"] == result.duration_us


def test_the_worker_analyses_an_item_and_stores_the_layers_and_a_journal_entry(
    app: Starlette, settings: Settings, make_user: MakeUser
) -> None:
    alice = make_user(app, "alice")
    item_id = _item_with_file(app, settings, alice, "clicks.wav")
    worker = _worker(app, settings)

    song = worker._next()
    assert song is not None
    assert song.item_id == item_id
    worker._analyse(song)

    layers = _layers(app, alice["user_id"], item_id)
    assert set(layers) == {"analysis", "loudness", "waveform"}
    assert layers["analysis"]["bpm"] is not None
    assert "integrated_lufs" in layers["loudness"]
    assert "points" in layers["waveform"]
    assert "track_data" in _journal_kinds(app, alice["user_id"])
    # Nothing is left to analyse for this item.
    assert worker._next() is None


def test_the_worker_skips_an_item_a_device_already_analysed(
    app: Starlette, settings: Settings, make_user: MakeUser
) -> None:
    alice = make_user(app, "alice")
    item_id = _item_with_file(app, settings, alice, "clicks.wav")
    records.put_track_data(app.state.db, alice["user_id"], item_id, {"analysis": {"bpm": 99.0}})
    worker = _worker(app, settings)

    assert worker._next() is None
    assert _layers(app, alice["user_id"], item_id) == {"analysis": {"bpm": 99.0}}


def test_the_worker_keeps_an_existing_waveform_and_adds_only_what_is_missing(
    app: Starlette, settings: Settings, make_user: MakeUser
) -> None:
    alice = make_user(app, "alice")
    item_id = _item_with_file(app, settings, alice, "clicks.wav")
    kept = {"duration_us": 1_000_000, "points": base64.b64encode(bytes(4800)).decode("ascii")}
    records.put_track_data(app.state.db, alice["user_id"], item_id, {"waveform": kept})
    worker = _worker(app, settings)

    song = worker._next()
    assert song is not None
    worker._analyse(song)

    assert _layers(app, alice["user_id"], item_id)["waveform"] == kept


def test_a_requested_item_goes_first_and_a_failed_one_waits(
    app: Starlette, settings: Settings, make_user: MakeUser
) -> None:
    alice = make_user(app, "alice")
    first = _item_with_file(app, settings, alice, "a.wav")
    second = _item_with_file(app, settings, alice, "b.wav")
    worker = _worker(app, settings)
    # The item the worker would take first is the lower id; the request moves the other one ahead.
    lower, higher = sorted([first, second])
    assert worker._next() is not None
    assert worker._next().item_id == lower  # type: ignore[union-attr]

    worker.request(alice["user_id"], higher)
    song = worker._next()
    assert song is not None
    assert song.item_id == higher

    worker._mark_failed((alice["user_id"], higher))
    assert worker._next().item_id == lower  # type: ignore[union-attr]


def test_the_switch_turns_the_worker_off() -> None:
    assert analysis.enabled({}) is True
    assert analysis.enabled({"MTEE_REMOTE_ANALYSE": "1"}) is True
    assert analysis.enabled({"MTEE_REMOTE_ANALYSE": "0"}) is False


def test_the_analyse_route_queues_the_item_and_refuses_another_user(
    app: Starlette,
    settings: Settings,
    client: TestClient,
    make_user: MakeUser,
    make_device: MakeDevice,
) -> None:
    alice = make_user(app, "alice")
    bob = make_user(app, "bob")
    headers = make_device(app, alice)["headers"]
    item_id = _item_with_file(app, settings, alice, "clicks.wav")
    worker = _worker(app, settings)
    app.state.analysis = worker

    queued = client.post(f"/api/v1/items/{item_id}/analyse", headers=headers)
    assert queued.status_code == 202, queued.text
    assert queued.json() == {"item_id": item_id, "status": "queued"}
    assert worker._next() is not None
    assert worker._next().item_id == item_id  # type: ignore[union-attr]

    other = make_device(app, bob)["headers"]
    refused = client.post(f"/api/v1/items/{item_id}/analyse", headers=other)
    assert refused.status_code == 404

    app.state.analysis = None
    off = client.post(f"/api/v1/items/{item_id}/analyse", headers=headers)
    assert off.status_code == 409
    assert off.json()["error"]["code"] == "analysis_disabled"
