"""A Sync press against the real server (plan 144, W2d): the idle delay, the rescan, the fetch.

A Sync press is ``request_pass`` then ``fetch_now``. The press sends the files still for five
seconds, although the automatic passes wait for the idle delay; the fetch asks the server to rescan
the roots first, so a file added by hand on the server shows up; a manual fetch never long-polls.
"""

from __future__ import annotations

import dataclasses
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from mtee.plugins.remote.client import (  # pyright: ignore[reportMissingImports]
    ApiError,
    RemoteClient,
)
from mtee.plugins.remote.engine import (  # pyright: ignore[reportMissingImports]
    SyncEngine,
    set_idle_delay,
)
from mtee.plugins.remote.first_match import DONE_SETTING  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    FolderMapping,
    RemoteStore,
)
from pytestqt.qtbot import QtBot
from tests.plugins.remote.conftest import RemoteServer
from tests.plugins.remote.helpers import (
    FakeLibrary,
    copy_of,
    make_context,
    make_sine,
    new_root,
    signed_in,
    track,
)

from mtee.plugins.api import PluginContext  # pyright: ignore[reportMissingImports]

WAIT_MS = 120_000
IDLE_S = 120
STABLE_S = 10


class FakeLink:
    """The connection as the engine sees it: connected, with the client of a signed-in device."""

    def __init__(self, client: RemoteClient) -> None:
        self.state = "connected"
        self._client = client

    def client(self) -> RemoteClient | None:
        return self._client

    def refresh_status(self) -> None:
        return None


@dataclasses.dataclass
class Press:
    """One computer of a test: its folder, its engine, and the server's copy of its root."""

    context: PluginContext
    library: FakeLibrary
    store: RemoteStore
    local: Path
    client: RemoteClient
    root_id: str
    server_music: Path
    engine: SyncEngine
    source: Path

    def add_file(self, name: str, *, age_s: float) -> Path:
        """A file in the folder, last written ``age_s`` seconds ago, and in the library."""
        path = copy_of(self.source, self.local / name)
        stamp = time.time() - age_s
        os.utime(path, (stamp, stamp))
        self.library.add(track(name, path))
        return path

    def server_names(self) -> set[str]:
        """The names of the items the server has in this root."""
        return {
            str(item.get("relative_path")) for item in self.client.all_items(root_id=self.root_id)
        }

    def device_has_server_item(self, name: str) -> bool:
        """Whether this computer has the server's item of ``name`` (the fetch stored it)."""
        row = (
            self.store.connection()
            .execute(
                "SELECT COUNT(*) AS n FROM remote_server_items WHERE relative_path = ?", (name,)
            )
            .fetchone()
        )
        return int(row["n"]) == 1


@pytest.fixture(scope="module")
def source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("sync-press-sources")
    return make_sine(folder / "short.flac", 440, seconds=2)


@pytest.fixture
def press(
    qtbot: QtBot,
    tmp_path: Path,
    remote_server: RemoteServer,
    make_user: Callable[[], tuple[str, str]],
    source: Path,
) -> Iterator[Press]:
    username, password = make_user()
    with signed_in(remote_server, username, password) as client:
        root_id = new_root(client)
        local = tmp_path / "Music"
        local.mkdir()
        library = FakeLibrary([local], [])
        context = make_context(tmp_path, library)
        store = RemoteStore(context)
        store.save_mapping(FolderMapping(str(local), root_id, ""))
        context.settings.set(DONE_SETTING, "true")
        set_idle_delay(context, IDLE_S)
        engine = SyncEngine(context, FakeLink(client))
        server_music = remote_server.music_dir / username / "Music"
        yield Press(context, library, store, local, client, root_id, server_music, engine, source)
        engine.shutdown()


def _settle(qtbot: QtBot, engine: SyncEngine) -> None:
    qtbot.waitUntil(lambda: not engine.busy and not engine.fetching, timeout=WAIT_MS)


def _sync_press(qtbot: QtBot, press: Press) -> None:
    """What the Sync button does: a pass, then a fetch."""
    press.engine.request_pass()
    press.engine.fetch_now()
    _settle(qtbot, press.engine)


def test_a_sync_press_sends_a_stable_file_that_the_automatic_pass_waits_for(
    qtbot: QtBot, press: Press
) -> None:
    press.add_file("stable.flac", age_s=STABLE_S)

    press.engine.request_pass()
    _settle(qtbot, press.engine)
    assert press.server_names() == set(), "the automatic pass keeps the idle delay"

    _sync_press(qtbot, press)

    assert press.server_names() == {"stable.flac"}, "a Sync press ignores the idle delay"


def test_a_sync_press_still_waits_for_a_file_written_within_five_seconds(
    qtbot: QtBot, press: Press
) -> None:
    press.add_file("fresh.flac", age_s=1)

    _sync_press(qtbot, press)
    assert press.server_names() == set(), "a file written a second ago is still being saved"

    path = press.local / "fresh.flac"
    stamp = time.time() - STABLE_S
    os.utime(path, (stamp, stamp))
    _sync_press(qtbot, press)

    assert press.server_names() == {"fresh.flac"}


def test_a_sync_press_asks_the_server_to_rescan_then_fetches_a_file_added_by_hand(
    qtbot: QtBot, press: Press, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real_scan = RemoteClient.scan_roots
    real_changes = RemoteClient.changes

    def scan(self: RemoteClient) -> int:
        calls.append("scan")
        return real_scan(self)

    def changes(self: RemoteClient, since: int, limit: int = 500, wait: float = 0) -> Any:
        if not calls or calls[-1] != "fetch":
            calls.append("fetch")
        return real_changes(self, since, limit=limit, wait=wait)

    monkeypatch.setattr(RemoteClient, "scan_roots", scan)
    monkeypatch.setattr(RemoteClient, "changes", changes)

    # The file is written into the server's library folder by hand, not uploaded.
    copy_of(press.source, press.server_music / "by-hand.flac")

    press.engine.fetch_now()
    _settle(qtbot, press.engine)

    assert calls[:2] == ["scan", "fetch"], "the rescan comes before the fetch"
    assert press.device_has_server_item("by-hand.flac"), "the fetch brought the new server file"


def test_a_server_without_the_scan_route_is_fetched_anyway(
    qtbot: QtBot, press: Press, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched: list[bool] = []
    real_changes = RemoteClient.changes

    def no_route(self: RemoteClient) -> int:
        raise ApiError(404, "not_found", "Not found.")

    def changes(self: RemoteClient, since: int, limit: int = 500, wait: float = 0) -> Any:
        fetched.append(True)
        return real_changes(self, since, limit=limit, wait=wait)

    monkeypatch.setattr(RemoteClient, "scan_roots", no_route)
    monkeypatch.setattr(RemoteClient, "changes", changes)

    press.engine.fetch_now()
    _settle(qtbot, press.engine)

    assert fetched, "a 404 of the rescan does not stop the fetch"
    assert press.context.settings.get("last_sync_utc", ""), "the fetch counts as a sync"


def test_a_manual_fetch_is_a_single_request_and_never_long_polls(
    qtbot: QtBot, press: Press, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []
    real_changes = RemoteClient.changes

    def changes(self: RemoteClient, since: int, limit: int = 500, wait: float = 0) -> Any:
        waits.append(wait)
        return real_changes(self, since, limit=limit, wait=wait)

    monkeypatch.setattr(RemoteClient, "changes", changes)

    press.engine.fetch_now()
    _settle(qtbot, press.engine)

    assert waits, "the fetch asked the server for its changes"
    assert all(value == 0 for value in waits), "a manual fetch does not hold the request open"
