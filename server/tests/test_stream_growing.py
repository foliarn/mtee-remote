"""A level that is not cached yet is streamed while ffmpeg writes it (plan 143, part C).

The timing tests call the app inside the TestClient's event loop and watch the bytes as they
are sent, so a response that only arrives at the end of the transcode would fail them. The fake
ffmpeg writes a head, then waits for the test to release it.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast

import pytest
from starlette.applications import Starlette

from helpers import make_audio
from mtee_remote.streaming import transcode
from mtee_remote.streaming.transcode import TranscodeError
from test_uploads import Env
from test_uploads import env as env

HEAD = b"HEAD-" * 200
TAIL = b"TAIL-" * 200
FULL = HEAD + TAIL
LOSSLESS = "level=lossless"  # a WAV at this level becomes FLAC: a streamable format


def audio(tmp_path: Path, name: str, fmt: str, seconds: float = 1.0) -> bytes:
    return make_audio(tmp_path / name, fmt, seconds=seconds).read_bytes()


def stream_path(item: dict[str, Any], query: str = "") -> str:
    suffix = f"?{query}" if query else ""
    return f"/api/v1/items/{item['item_id']}/stream{suffix}"


class FakeFfmpeg:
    """Stands in for `transcode.run_transcode`: writes HEAD, then TAIL when released."""

    def __init__(self) -> None:
        self.calls = 0
        self.release = threading.Event()
        self.finished = threading.Event()
        self.fail_first = False
        self.block = True

    def __call__(
        self,
        ffmpeg: str,
        source: Path,
        plan: Any,
        output: Path,
        *,
        timeout: float = 0,
        cancel: threading.Event | None = None,
    ) -> None:
        self.calls += 1
        attempt = self.calls
        try:
            with output.open("wb") as handle:
                handle.write(HEAD)
            if self.fail_first and attempt == 1:
                output.unlink(missing_ok=True)
                raise TranscodeError("fake ffmpeg failure")
            if self.block:
                self.release.wait(10)
            with output.open("ab") as handle:
                handle.write(TAIL)
        finally:
            self.finished.set()


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeFfmpeg:
    stand_in = FakeFfmpeg()
    monkeypatch.setattr(transcode, "run_transcode", stand_in)
    return stand_in


@pytest.fixture
def ffmpeg_runs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The plan key of every real ffmpeg run, in order."""
    runs: list[str] = []
    real = transcode.run_transcode

    def counting(ffmpeg: str, source: Path, plan: Any, output: Path, **kwargs: Any) -> None:
        runs.append(plan.key)
        real(ffmpeg, source, plan, output, **kwargs)

    monkeypatch.setattr(transcode, "run_transcode", counting)
    return runs


class Live:
    """One request made by calling the ASGI app directly, inside the test client's loop."""

    def __init__(self) -> None:
        self.status = 0
        self.headers: dict[str, str] = {}
        self.chunks: list[bytes] = []
        self.first_byte = asyncio.Event()
        self.task: asyncio.Future[None] | None = None

    async def finish(self) -> bytes:
        assert self.task is not None
        await asyncio.wait_for(self.task, 20)
        return b"".join(self.chunks)


async def _open(app: Starlette, path: str, headers: dict[str, str]) -> Live:
    live = Live()
    never = asyncio.Event()  # the client never disconnects in these tests
    name, _, query = path.partition("?")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": name,
        "raw_path": name.encode(),
        "query_string": query.encode(),
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
    }

    async def receive() -> dict[str, Any]:
        await never.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            live.status = int(message["status"])
            live.headers = {
                key.decode().lower(): value.decode() for key, value in message.get("headers", [])
            }
        elif message["type"] == "http.response.body":
            body = bytes(message.get("body", b""))
            if body:
                live.chunks.append(body)
                live.first_byte.set()

    live.task = asyncio.ensure_future(app(cast(Any, scope), receive, send))
    return live


def _in_client_loop(env: Env, scenario: Callable[[], Awaitable[Any]]) -> Any:
    """Run `scenario` in the event loop of the test client, where the app's services live."""
    portal = env.client.portal
    assert portal is not None
    return portal.call(scenario)


def test_an_uncached_level_answers_at_once_and_streams_while_ffmpeg_runs(
    env: Env, tmp_path: Path, fake: FakeFfmpeg
) -> None:
    item = env.upload("rock/take.wav", audio(tmp_path, "take.wav", "wav"))
    path = stream_path(item, LOSSLESS)

    async def scenario() -> tuple[Live, bool]:
        live = await _open(env.app, path, env.headers)
        await asyncio.wait_for(live.first_byte.wait(), 10)
        still_running = not fake.finished.is_set()
        fake.release.set()
        await live.finish()
        return live, still_running

    live, still_running = _in_client_loop(env, scenario)
    assert still_running, "the first bytes came only after ffmpeg had finished"
    assert live.status == 200
    assert "content-length" not in live.headers
    assert live.headers["accept-ranges"] == "none"
    assert live.headers["content-type"] == "audio/flac"
    assert b"".join(live.chunks) == FULL
    assert fake.calls == 1


def test_two_requests_share_one_ffmpeg_run_and_a_range_gets_the_whole_stream(
    env: Env, tmp_path: Path, fake: FakeFfmpeg
) -> None:
    item = env.upload("rock/take.wav", audio(tmp_path, "take.wav", "wav"))
    path = stream_path(item, LOSSLESS)

    async def scenario() -> tuple[Live, Live, Live]:
        first = await _open(env.app, path, env.headers)
        second = await _open(env.app, path, env.headers)
        ranged = await _open(env.app, path, {**env.headers, "Range": "bytes=0-9"})
        for live in (first, second, ranged):
            await asyncio.wait_for(live.first_byte.wait(), 10)
        fake.release.set()
        for live in (first, second, ranged):
            await live.finish()
        return first, second, ranged

    first, second, ranged = _in_client_loop(env, scenario)
    assert fake.calls == 1, "concurrent requests must share one transcode"
    assert first.status == second.status == 200
    assert ranged.status == 200 and "content-range" not in ranged.headers
    assert b"".join(first.chunks) == b"".join(second.chunks) == FULL
    assert b"".join(ranged.chunks) == FULL


def test_after_the_transcode_the_cached_file_is_served_with_range(
    env: Env, tmp_path: Path, ffmpeg_runs: list[str]
) -> None:
    item = env.upload("rock/take.wav", audio(tmp_path, "take.wav", "wav"))
    first = env.client.get(stream_path(item, LOSSLESS), headers=env.headers)
    assert first.status_code == 200
    assert "content-length" not in first.headers
    assert ffmpeg_runs == ["lossless-flac"]

    second = env.client.get(
        stream_path(item, LOSSLESS), headers={**env.headers, "Range": "bytes=10-19"}
    )
    assert second.status_code == 206
    assert second.headers["accept-ranges"] == "bytes"
    assert second.content == first.content[10:20]
    assert ffmpeg_runs == ["lossless-flac"], "the cached file must not be transcoded again"


def test_a_failed_transcode_ends_the_stream_and_the_next_request_retries(
    env: Env, tmp_path: Path, fake: FakeFfmpeg
) -> None:
    item = env.upload("rock/take.wav", audio(tmp_path, "take.wav", "wav"))
    fake.fail_first = True
    fake.block = False

    failed = env.client.get(stream_path(item, LOSSLESS), headers=env.headers)
    assert failed.status_code == 200  # the stream simply ends; no error after the headers
    assert fake.calls == 1

    retried = env.client.get(stream_path(item, LOSSLESS), headers=env.headers)
    assert retried.status_code == 200
    assert retried.content == FULL
    assert fake.calls == 2
