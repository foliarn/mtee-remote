"""A transcode that is complete answers Range with 206 and a Content-Length (seek in a live track).

The desktop reopens a server track at a transcode level when the user seeks: it waits for the
prepare call to report the transcode ready, then loads the same stream URL. That URL must then be
a whole file, so mpv can seek in it.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from helpers import make_audio
from test_uploads import Env
from test_uploads import env as env

POLL_LIMIT_S = 30
QUERY = "level=320&codecs=aac"


def audio(tmp_path: Path, name: str, fmt: str, seconds: float = 1.0) -> bytes:
    return make_audio(tmp_path / name, fmt, seconds=seconds).read_bytes()


def item_path(item: dict[str, Any], action: str, query: str) -> str:
    return f"/api/v1/items/{item['item_id']}/{action}?{query}"


def test_a_ready_transcode_answers_a_range_with_206_and_a_content_length(
    env: Env, tmp_path: Path
) -> None:
    item = env.upload("rock/take.wav", audio(tmp_path, "take.wav", "wav"))
    started = env.client.post(item_path(item, "prepare", QUERY), headers=env.headers)
    assert started.status_code == 202

    deadline = time.monotonic() + POLL_LIMIT_S
    while True:
        polled = env.client.post(item_path(item, "prepare", QUERY), headers=env.headers)
        if polled.status_code == 200:
            break
        assert time.monotonic() < deadline, "the prepared transcode did not finish in time"
        time.sleep(0.05)

    whole = env.client.get(item_path(item, "stream", QUERY), headers=env.headers)
    assert whole.status_code == 200
    assert whole.headers["content-length"] == str(len(whole.content))
    assert whole.headers["accept-ranges"] == "bytes"

    size = len(whole.content)
    ranged = env.client.get(
        item_path(item, "stream", QUERY),
        headers={**env.headers, "Range": "bytes=100-199"},
    )
    assert ranged.status_code == 206
    assert ranged.headers["content-range"] == f"bytes 100-199/{size}"
    assert ranged.headers["content-length"] == "100"
    assert ranged.content == whole.content[100:200]
