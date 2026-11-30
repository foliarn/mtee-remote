"""The account of MTEE Remote in the Profile, and the avatar that travels (plan 143 G).

The avatar tests run the real server with two devices of one account (see ``records_helpers.py``).
Each device has a plugin context over its own database; its profile is a fake that keeps the
picture in memory, so no Qt image is read. The plugin has no Profile section any more (plan 144).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from mtee.plugins.remote import create  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.account import (  # pyright: ignore[reportMissingImports]
    AVATAR_SETTING,
    AvatarSync,
    content_type_of,
    state_word,
    sync_avatar,
)
from mtee.plugins.remote.client import RemoteClient  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.fetch import fetch_once  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.first_match import DONE_SETTING  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.store import RemoteStore  # pyright: ignore[reportMissingImports]
from tests.plugins.remote.conftest import RemoteServer
from tests.plugins.remote.devices import MakeUser
from tests.plugins.remote.helpers import FakeLibrary, fake_job, signed_in
from tests.plugins.remote.records_helpers import (
    SyncDevice,
    make_sync_context,
    new_device_id,
)

from mtee.plugins.api import PluginContext, ProfileSection

PNG_A = b"\x89PNG\r\n\x1a\n" + b"picture-of-a"
PNG_B = b"\x89PNG\r\n\x1a\n" + b"picture-of-b"
GIF = b"GIF89a" + b"not-kept-by-the-server"


class FakeProfile:
    """The profile of one device: the avatar in memory, and every change of it recorded."""

    def __init__(self) -> None:
        self.picture: bytes | None = None
        self.stored: list[str] = []
        self.listeners: list[Callable[[], None]] = []

    def display_name(self) -> str:
        return ""

    def avatar(self) -> bytes | None:
        return self.picture

    def set_avatar(self, data: bytes, extension: str) -> None:
        if extension not in {"png", "jpg", "jpeg", "webp"}:
            raise ValueError("Choose a PNG, JPEG or WebP image.")
        self.picture = bytes(data)
        self.stored.append(extension)

    def subscribe(self, callback: Callable[[], None]) -> Callable[[], None]:
        self.listeners.append(callback)
        return lambda: None


@dataclasses.dataclass
class Device:
    sync: SyncDevice
    profile: FakeProfile
    context: PluginContext


@dataclasses.dataclass
class Pair:
    a: Device
    b: Device


@pytest.fixture
def pair(tmp_path: Path, remote_server: RemoteServer, make_user: MakeUser) -> Iterator[Pair]:
    """Two computers of one account on the real server; each is set up (the first match is done)."""
    username, password = make_user()
    with (
        signed_in(remote_server, username, password) as client_a,
        signed_in(remote_server, username, password) as client_b,
    ):
        devices = []
        for name, client in (("a", client_a), ("b", client_b)):
            folder = tmp_path / name
            local = folder / "Music"
            local.mkdir(parents=True)
            library = FakeLibrary([local], [])
            context, stub = make_sync_context(folder, library, new_device_id())
            profile = FakeProfile()
            context = dataclasses.replace(context, profile=profile)
            context.settings.set(DONE_SETTING, "true")
            sync = SyncDevice(
                context=context,
                stub=stub,
                store=RemoteStore(context),
                library=library,
                local=local,
                client=client,
                root_id="",
                core_device_id=context.play_log.device_id,
            )
            devices.append(Device(sync=sync, profile=profile, context=context))
        yield Pair(a=devices[0], b=devices[1])


def _client(device: Device) -> RemoteClient:
    return device.sync.client


def _fetch(device: Device) -> None:
    fetch_once(device.context, device.sync.store, _client(device), fake_job())


def _avatar_paths(spy: MagicMock) -> list[str]:
    """The (method, path) of every request on the avatar route, oldest first."""
    found = []
    for call in spy.call_args_list:
        method, path = call.args[1], call.args[2]
        if "/records/avatar" in path:
            found.append(f"{method} {path}")
    return found


# -- the Profile page is gone; the avatar still travels -----------------------------------------


def test_the_profile_page_has_no_mtee_remote_section(tmp_path: Path) -> None:
    """Plan 144 W1f: the Profile block is removed; the avatar sync below is not."""
    context, _ = make_sync_context(tmp_path, FakeLibrary([], []), new_device_id())
    service = create(context)
    try:
        assert [item for item in service.contributions() if isinstance(item, ProfileSection)] == []
    finally:
        service.unload()


def test_the_state_is_one_short_word() -> None:
    assert state_word("connected") == "Connected"
    assert state_word("offline") == "Offline"
    assert state_word("connecting") == "Connecting"
    assert state_word("disconnected") == "Not connected"
    assert state_word("error") == "Not connected"


# -- the avatar, between two devices -------------------------------------------------------------


def test_an_avatar_reaches_the_other_device_after_both_syncs(pair: Pair) -> None:
    pair.a.profile.picture = PNG_A

    # Device A's pass sends the picture.
    assert sync_avatar(pair.a.context, _client(pair.a), check_server=False) is True
    # Device B's sync: a fetch reads the journal entry and stores the picture; its pass then has
    # nothing to send.
    _fetch(pair.b)
    assert pair.b.profile.picture == PNG_A
    assert pair.b.profile.stored == ["png"]
    assert sync_avatar(pair.b.context, _client(pair.b), check_server=False) is False


def test_a_change_made_on_the_second_device_comes_back_to_the_first(pair: Pair) -> None:
    pair.a.profile.picture = PNG_A
    sync_avatar(pair.a.context, _client(pair.a), check_server=False)
    _fetch(pair.b)

    pair.b.profile.picture = PNG_B
    assert sync_avatar(pair.b.context, _client(pair.b), check_server=False) is True
    _fetch(pair.a)

    assert pair.a.profile.picture == PNG_B
    assert pair.a.profile.stored == ["png"]


def test_an_unchanged_avatar_makes_no_request(pair: Pair) -> None:
    pair.a.profile.picture = PNG_A
    sync_avatar(pair.a.context, _client(pair.a), check_server=False)
    _fetch(pair.b)
    sync_avatar(pair.b.context, _client(pair.b), check_server=False)

    original = RemoteClient.request
    with patch.object(
        RemoteClient,
        "request",
        autospec=True,
        side_effect=lambda self, *args, **kwargs: original(self, *args, **kwargs),
    ) as spy:
        # A pass of either device, and a fetch whose journal has no avatar entry: no request.
        assert sync_avatar(pair.a.context, _client(pair.a), check_server=False) is False
        assert sync_avatar(pair.b.context, _client(pair.b), check_server=False) is False
        assert _avatar_paths(spy) == []


def test_a_pulled_picture_is_not_pulled_again(pair: Pair) -> None:
    pair.a.profile.picture = PNG_A
    sync_avatar(pair.a.context, _client(pair.a), check_server=False)
    _fetch(pair.b)
    _fetch(pair.b)  # the journal entry is read again on the next fetch; the picture is kept

    assert pair.b.profile.stored == ["png"]
    assert sync_avatar(pair.b.context, _client(pair.b), check_server=True) is False


def test_a_device_that_is_not_set_up_pulls_nothing(pair: Pair) -> None:
    pair.a.profile.picture = PNG_A
    sync_avatar(pair.a.context, _client(pair.a), check_server=False)
    pair.b.context.settings.delete(DONE_SETTING)

    _fetch(pair.b)

    assert pair.b.profile.picture is None
    assert pair.b.context.settings.get(AVATAR_SETTING, "") == ""


def test_a_pass_is_not_started_when_the_sync_is_not_set_up(pair: Pair) -> None:
    connection = MagicMock()
    connection.state = "connected"
    connection.client.return_value = _client(pair.a)
    pair.a.context.settings.delete(DONE_SETTING)
    avatar = AvatarSync(pair.a.context, connection)
    pair.a.profile.picture = PNG_A

    # Patched in the globals of the module AvatarSync comes from: the conftest drops the plugin
    # modules from sys.modules before each test, so a patch by module name misses them.
    submit = MagicMock()
    with patch.dict(AvatarSync.request.__globals__, {"submit": submit}):
        avatar.request()

    submit.assert_not_called()


def test_a_pass_is_started_once_while_one_runs(pair: Pair) -> None:
    connection = MagicMock()
    connection.state = "connected"
    connection.client.return_value = _client(pair.a)
    avatar = AvatarSync(pair.a.context, connection)

    # Patched in the globals of the module AvatarSync comes from: the conftest drops the plugin
    # modules from sys.modules before each test, so a patch by module name misses them.
    submit = MagicMock()
    with patch.dict(AvatarSync.request.__globals__, {"submit": submit}):
        avatar.request()
        avatar.request()

    submit.assert_called_once()


def test_a_picture_the_server_does_not_keep_is_not_sent(pair: Pair) -> None:
    pair.a.profile.picture = GIF

    assert content_type_of(GIF) is None
    assert sync_avatar(pair.a.context, _client(pair.a), check_server=False) is False
    _fetch(pair.b)
    assert pair.b.profile.picture is None
