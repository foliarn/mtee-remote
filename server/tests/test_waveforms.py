"""The waveform of an item, computed on the server (plan 143 D): 202, then 200, user-scoped."""

from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any

import pytest
from mtee.domain.waveform import WaveformPoints

from helpers import make_audio
from test_uploads import Env, blob
from test_uploads import env as env
from test_uploads import other as other

DURATION_TOLERANCE_US = 60_000


def url(item: dict[str, Any]) -> str:
    return f"/api/v1/items/{item['item_id']}/waveform"


def until_done(env_: Env, item: dict[str, Any], timeout: float = 60.0) -> Any:
    """Ask again while the server answers 202 (computing), and return the last answer."""
    deadline = time.monotonic() + timeout
    while True:
        response = env_.client.get(url(item), headers=env_.headers)
        if response.status_code != 202 or time.monotonic() > deadline:
            return response
        time.sleep(0.1)


@pytest.fixture
def tone(env: Env, tmp_path: Path) -> dict[str, Any]:
    # 30 s of audio is 1500 bins of 20 ms: the waveform keeps the 1200 points of the core's format.
    wav = make_audio(tmp_path / "tone.wav", "wav", seconds=30.0)
    return env.upload("rock/tone.wav", wav.read_bytes())


def test_the_first_request_computes_and_a_later_one_returns_the_waveform(
    env: Env, tone: dict[str, Any]
) -> None:
    first = env.client.get(url(tone), headers=env.headers)
    assert first.status_code == 202
    assert first.headers["Retry-After"] == "2"
    assert first.json() == {"status": "computing"}

    done = until_done(env, tone)
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["item_id"] == tone["item_id"]
    assert body["revision"] == tone["revision"]
    assert body["algorithm_version"] >= 1
    assert abs(body["duration_us"] - 30_000_000) <= DURATION_TOLERANCE_US
    points = WaveformPoints.from_bytes(body["duration_us"], base64.b64decode(body["points"]))
    assert len(points) == 1200  # the core's fixed resolution
    assert all(-32768 <= value <= 32767 for value in points.highs)


def test_a_stored_waveform_is_read_without_computing_it_again(
    env: Env, tone: dict[str, Any]
) -> None:
    first = until_done(env, tone)
    assert first.status_code == 200
    again = env.client.get(url(tone), headers=env.headers)
    assert again.status_code == 200
    assert again.json() == first.json()


def test_another_users_item_is_not_found(env: Env, other: Env, tone: dict[str, Any]) -> None:
    response = other.client.get(url(tone), headers=other.headers)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_an_unknown_item_is_not_found(env: Env) -> None:
    response = env.client.get("/api/v1/items/no-such-item/waveform", headers=env.headers)
    assert response.status_code == 404


def test_a_file_without_audio_fails_once_and_the_next_request_starts_again(
    env: Env,
) -> None:
    junk = env.upload("rock/junk.flac", blob(4000, "junk"))
    assert env.client.get(url(junk), headers=env.headers).status_code == 202

    failed = until_done(env, junk)
    assert failed.status_code == 422
    assert failed.json()["error"]["code"] == "waveform_failed"

    restarted = env.client.get(url(junk), headers=env.headers)
    assert restarted.status_code == 202
