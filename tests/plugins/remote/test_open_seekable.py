"""``ServerTracks.open_seekable``: a transcode the server is still writing is waited for (plan W2b).

The server is the one of the conftest. A track is uploaded by a second device and fetched by the
computer under test, as in ``test_streaming``. The wait is shortened by monkeypatching the module
constants where a timeout is wanted.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from tests.plugins.remote.conftest import RemoteServer
from tests.plugins.remote.devices import (
    Computer,
    MakeUser,
    open_computer,
    source_files,
    wait_hashed,
)
from tests.plugins.remote.helpers import upload_file
from tests.plugins.remote.stream_helpers import StaticLink

import mtee.plugins.remote.sources as sources_module  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.sources import (  # pyright: ignore[reportMissingImports]
    PREPARING_TEXT,
    ServerTrackError,
    ServerTracks,
    set_stream_level,
)


@pytest.fixture(scope="module")
def sources(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    return source_files(tmp_path_factory.mktemp("open-seekable-sources"))


@pytest.fixture
def computer(
    tmp_path: Path, remote_server: RemoteServer, make_user: MakeUser
) -> Iterator[Computer]:
    with open_computer(tmp_path, remote_server, make_user) as device:
        yield device


def _item_id(device: Computer, relative: str, source: Path) -> str:
    upload_file(device.peer, device.root_id, relative, source)
    wait_hashed(device.client, device.root_id)
    device.fetch()
    row = (
        device.store.connection()
        .execute("SELECT item_id FROM remote_server_items WHERE relative_path = ?", (relative,))
        .fetchone()
    )
    assert row is not None, f"{relative} is not on this computer"
    return str(row["item_id"])


def _tracks(device: Computer) -> ServerTracks:
    link = StaticLink(device.client, "connected")
    return ServerTracks(device.context, device.store, cast(Any, link))


def test_a_transcode_is_waited_for_and_then_its_stream_url_is_returned(
    computer: Computer, sources: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    item_id = _item_id(computer, "Seek/wait.flac", sources["long"])
    set_stream_level(computer.context, "320")
    paths: list[str] = []
    real_request = computer.client.request

    def recording(method: str, path: str, *args: Any, **kwargs: Any) -> Any:
        paths.append(path)
        return real_request(method, path, *args, **kwargs)

    monkeypatch.setattr(computer.client, "request", recording)

    played = _tracks(computer).open_seekable(item_id)

    prepares = [path for path in paths if "/prepare" in path]
    assert prepares, "a transcode must be asked for with the prepare call"
    assert all(path == prepares[0] for path in prepares)
    assert prepares[0] == f"/api/v1/items/{item_id}/prepare?level=320&codecs=flac,opus"
    assert played.path is None
    assert played.url == (
        f"{computer.client.base_url}/api/v1/items/{item_id}/stream?level=320&codecs=flac,opus"
    )
    assert "Authorization" in played.headers


def test_a_transcode_that_never_becomes_ready_raises_the_readable_text(
    computer: Computer, sources: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    item_id = _item_id(computer, "Seek/never.flac", sources["long"])
    set_stream_level(computer.context, "320")
    monkeypatch.setattr(sources_module, "PREPARE_WAIT_S", 0.3)
    monkeypatch.setattr(sources_module, "PREPARE_POLL_S", 0.01)
    polls: list[str] = []
    real_request = computer.client.request

    def still_preparing(method: str, path: str, *args: Any, **kwargs: Any) -> Any:
        if "/prepare" in path:
            polls.append(path)
            return 202, {}, b'{"ready": false, "transcode": true}'
        return real_request(method, path, *args, **kwargs)

    monkeypatch.setattr(computer.client, "request", still_preparing)

    with pytest.raises(ServerTrackError) as raised:
        _tracks(computer).open_seekable(item_id)

    assert str(raised.value) == PREPARING_TEXT == "MTEE Remote is still preparing this track."
    assert len(polls) > 1, "the prepare call is polled until the time is over"


def test_the_original_is_seekable_as_a_stream_without_any_prepare_call(
    computer: Computer, sources: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    item_id = _item_id(computer, "Seek/original.flac", sources["long"])
    set_stream_level(computer.context, "original")
    paths: list[str] = []
    real_request = computer.client.request

    def recording(method: str, path: str, *args: Any, **kwargs: Any) -> Any:
        paths.append(path)
        return real_request(method, path, *args, **kwargs)

    monkeypatch.setattr(computer.client, "request", recording)

    played = _tracks(computer).open_seekable(item_id)

    assert not any("/prepare" in path for path in paths)
    assert played.path is not None or played.url is not None
