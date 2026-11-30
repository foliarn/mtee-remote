"""The HTTP client against a real MTEE Remote server (plan 126.1).

The server is started once for the session by ``conftest.py``. The wrong-password checks are
kept few: the server counts failed sign-ins and refuses after five of them.
"""

from __future__ import annotations

import socket
from collections.abc import Callable
from pathlib import Path

import pytest
from tests.plugins.remote.conftest import RemoteServer, free_port
from tests.plugins.remote.helpers import new_root, signed_in, upload_file

from mtee.plugins.remote.client import (  # pyright: ignore[reportMissingImports]
    ApiError,
    NetworkError,
    RemoteClient,
    normalize_base_url,
)


def _login(server: RemoteServer, device_name: str) -> tuple[str, str]:
    return RemoteClient(server.url).login(server.username, server.password, device_name)


def test_health_answers_with_the_version(remote_server: RemoteServer) -> None:
    health = RemoteClient(remote_server.url).health()
    assert health["status"] == "ok"
    assert health["version"]


def test_a_login_gives_a_token_that_reads_the_devices(remote_server: RemoteServer) -> None:
    device_id, token = _login(remote_server, "Test: login")
    devices = RemoteClient(remote_server.url, token).devices()
    own = [device for device in devices if device["device_id"] == device_id]
    assert len(own) == 1
    assert own[0]["name"] == "Test: login"
    assert own[0]["current"] is True
    RemoteClient(remote_server.url, token).logout()


def test_a_wrong_password_is_refused_with_the_server_code(
    remote_server: RemoteServer, make_user: Callable[[], tuple[str, str]]
) -> None:
    username, _ = make_user()  # its own account: the server locks a user after failed sign-ins
    with pytest.raises(ApiError) as caught:
        RemoteClient(remote_server.url).login(username, "not the password", "Test: wrong")
    assert caught.value.status == 401
    assert caught.value.code == "unauthorized"
    assert "not the password" not in caught.value.message


def test_a_device_can_revoke_another_device(remote_server: RemoteServer) -> None:
    first_id, first_token = _login(remote_server, "Test: first")
    second_id, second_token = _login(remote_server, "Test: second")
    RemoteClient(remote_server.url, first_token).revoke_device(second_id)

    remaining = [
        device["device_id"] for device in RemoteClient(remote_server.url, first_token).devices()
    ]
    assert first_id in remaining
    assert second_id not in remaining
    with pytest.raises(ApiError) as caught:
        RemoteClient(remote_server.url, second_token).devices()
    assert caught.value.status == 401
    RemoteClient(remote_server.url, first_token).logout()


def test_a_logout_makes_the_token_refused(remote_server: RemoteServer) -> None:
    _, token = _login(remote_server, "Test: logout")
    RemoteClient(remote_server.url, token).logout()
    with pytest.raises(ApiError) as caught:
        RemoteClient(remote_server.url, token).devices()
    assert caught.value.status == 401


def test_the_roots_and_the_library_status_are_read(remote_server: RemoteServer) -> None:
    _, token = _login(remote_server, "Test: reads")
    client = RemoteClient(remote_server.url, token)
    assert isinstance(client.roots(), list)
    assert isinstance(client.library_status(), dict)
    client.logout()


@pytest.mark.parametrize(
    "address",
    [
        "music.example.net",
        "ftp://music.example.net",
        "http://music.example.net",
        "http://203.0.113.10:8080",
        "http://127.0.0.1",
        "https://",
        "https://user:secret@music.example.net",
        "https://music.example.net/?token=1",
    ],
)
def test_a_bad_address_is_refused(address: str) -> None:
    with pytest.raises(ValueError):
        RemoteClient(address)


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("https://music.example.net/", "https://music.example.net"),
        ("  https://music.example.net  ", "https://music.example.net"),
        ("http://127.0.0.1:8080/", "http://127.0.0.1:8080"),
        ("http://localhost:9000", "http://localhost:9000"),
    ],
)
def test_a_good_address_is_kept_without_its_trailing_slash(address: str, expected: str) -> None:
    assert RemoteClient(address).base_url == expected


def test_a_closed_port_is_a_readable_network_error() -> None:
    client = RemoteClient(f"http://127.0.0.1:{free_port()}", timeout=5)
    with pytest.raises(NetworkError) as caught:
        client.health()
    assert NetworkError.readable is True
    assert "cannot be reached" in str(caught.value)


def test_plain_http_is_accepted_for_a_home_network_address_only() -> None:

    assert normalize_base_url("http://192.168.1.29:8080/") == "http://192.168.1.29:8080"
    assert normalize_base_url("http://10.0.0.6:8080") == "http://10.0.0.6:8080"
    for refused in ("http://8.8.8.8:8080", "http://music.lan:8080", "http://192.168.1.29"):
        with pytest.raises(ValueError):
            normalize_base_url(refused)


def _counting_connections(client: RemoteClient, monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Record each new connection the client opens."""
    opened: list[object] = []
    real = client._connection

    def counting(timeout: float) -> object:
        connection = real(timeout)
        opened.append(connection)
        return connection

    monkeypatch.setattr(client, "_connection", counting)
    return opened


def test_the_reads_of_a_client_share_one_connection(
    remote_server: RemoteServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, token = _login(remote_server, "Test: keep-alive")
    client = RemoteClient(remote_server.url, token)
    opened = _counting_connections(client, monkeypatch)

    for _ in range(5):
        client.devices()
    assert len(opened) == 1, "one TCP (and TLS) handshake for five reads"

    client.logout()  # a POST: a connection of its own, never kept for another request
    assert len(opened) == 2


def test_a_kept_connection_the_server_closed_is_replaced_once(
    remote_server: RemoteServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, token = _login(remote_server, "Test: stale")
    client = RemoteClient(remote_server.url, token)
    opened = _counting_connections(client, monkeypatch)
    client.devices()
    (idle,) = client._idle.values()
    # As a server that closed an idle connection after its keep-alive delay.
    assert idle.sock is not None
    idle.sock.shutdown(socket.SHUT_RDWR)

    devices = client.devices()

    assert devices
    assert len(opened) == 2
    client.logout()


def test_abort_also_closes_the_kept_connections(remote_server: RemoteServer) -> None:
    _, token = _login(remote_server, "Test: abort")
    client = RemoteClient(remote_server.url, token)
    client.devices()
    (idle,) = client._idle.values()

    client.abort()

    assert idle.sock is None
    assert client._idle == {}
    assert client.devices(), "a later call opens a new connection"
    client.logout()


def test_items_page_returns_the_items_the_cursor_and_the_journal_seq(
    remote_server: RemoteServer,
    make_user: Callable[[], tuple[str, str]],
    tmp_path: Path,
) -> None:
    username, password = make_user()
    source = tmp_path / "a.mp3"
    source.write_bytes(b"not really audio")
    with signed_in(remote_server, username, password) as client:
        root_id = new_root(client)
        upload_file(client, root_id, "a.mp3", source)
        page = client.items_page(limit=1000)
        assert [item["relative_path"] for item in page.items] == ["a.mp3"]
        assert page.next is None
        assert isinstance(page.seq, int) and page.seq > 0

        items, next_cursor = client.items(limit=1000)
        assert [item["relative_path"] for item in items] == ["a.mp3"]
        assert next_cursor is None


def test_likes_are_read_and_merged_through_the_client(
    remote_server: RemoteServer,
    make_user: Callable[[], tuple[str, str]],
    tmp_path: Path,
) -> None:
    username, password = make_user()
    source = tmp_path / "liked.mp3"
    source.write_bytes(b"not really audio")
    with signed_in(remote_server, username, password) as client:
        root_id = new_root(client)
        upload_file(client, root_id, "liked.mp3", source)
        (item,) = client.items_page(limit=1000).items
        item_id = item["item_id"]
        assert client.likes() == {"revision": 0, "likes": []}

        liked = client.put_likes(base_revision=0, add=[item_id])
        assert liked["revision"] == 1
        assert [like["item_id"] for like in liked["likes"]] == [item_id]

        # The base revision 0 is stale: the removal still applies, nothing is refused.
        merged = client.put_likes(base_revision=0, remove=[item_id])
        assert merged["revision"] == 2
        assert merged["likes"] == []
        assert client.likes() == merged
