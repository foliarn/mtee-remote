"""The tabs of the Remote plugin's page in the real window, started with ``--plugin-dir plugins``.

The page has four tabs after About: Connection (Server, This computer), Playback, Sync (the settings
that travel; the folders are on the Sync page) and Backups. There is no Activity tab (plan 144 W1f:
the log is seen in the server's admin TUI). Each tab is checked in the window; the device rows are
checked on their own.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from mtee.plugins.remote import create  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.direction import (  # pyright: ignore[reportMissingImports]
    BOTH,
    DOWNLOAD_ONLY,
    sync_direction,
)
from mtee.plugins.remote.first_match import DONE_SETTING  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.ui import (  # pyright: ignore[reportMissingImports]
    settings_backend,
)
from mtee.plugins.remote.ui.settings_backend import (  # pyright: ignore[reportMissingImports]
    device_rows,
    last_seen_text,
)
from PySide6.QtCore import QObject
from tests.helpers.ui_plugin import (
    click,
    find_item,
    find_items,
    need_item,
    plugin_ui_of,
    settle,
    start_app,
    visible_texts,
    window_of,
    workspace_of,
)
from tests.plugins.remote.conftest import PLUGIN_DIR
from tests.plugins.remote.helpers import FakeLibrary, press
from tests.plugins.remote.records_helpers import make_sync_context, new_device_id

from mtee.app import _shutdown
from mtee.plugins.api import SettingsPage, StatusItem  # pyright: ignore[reportMissingImports]

PLUGIN_ID = "remote"


def _open_tab(runtime: Any, window: Any, key: str) -> None:
    """Open the page of the Remote plugin in Plugins, then its tab ``key`` (plan 138.5)."""
    cast(Any, workspace_of(runtime)).pluginsView.openDetail(PLUGIN_ID)
    settle(runtime)
    click(window, need_item(window, f"settingsTab_plugin:remote.{key}"))
    settle(runtime)


def test_connection_tab_shows_the_server_and_this_computer_groups(
    qapp: object, tmp_path: Path
) -> None:
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window = window_of(runtime)
        _open_tab(runtime, window, "connection")

        texts = visible_texts(window)
        for expected in (
            "Server",
            "Server address",
            "User name",
            "Password",
            "Connection",
            "Not connected.",
            "This computer",
            "Device name",
            "Connect",
        ):
            assert expected in texts, expected
        for group in ("remoteGroupServer", "remoteGroupComputer"):
            assert find_item(window, group) is not None, group
        assert find_item(window, "remoteServer") is not None
        assert find_item(window, "remoteConnection") is not None
        assert need_item(window, "action_remoteConnection").isVisible()
        # The Sync, Playback and Backups groups are on their own tabs.
        assert "Sync mode" not in texts
        assert find_item(window, "remoteGroupSync") is None
        for not_yet in ("Folders", "Backups", "Quality on this computer"):
            assert not_yet not in texts, not_yet
    finally:
        _shutdown(runtime)


def test_sync_tab_has_the_pull_settings_the_idle_delay_in_minutes_and_the_travel_switches(
    qapp: object, tmp_path: Path
) -> None:
    """Plan 126.4: Auto pull, Download new server tracks, Fetch, and the idle delay in minutes."""
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window = window_of(runtime)
        _open_tab(runtime, window, "sync")

        texts = visible_texts(window)
        assert "Sync mode" in texts
        assert find_item(window, "remoteGroupSync") is not None
        for expected in (
            "Auto pull",
            "Download new server tracks",
            "File idle delay (minutes)",
        ):
            assert expected in texts, expected
        assert "File idle delay (seconds)" not in texts
        assert need_item(window, "remoteAutoPull").property("checked") is False
        assert need_item(window, "remoteDownloadNew").property("checked") is False
        assert need_item(window, "remoteIdleDelay").property("value") == 2
        # The folder editor, Compare and Fetch are not on this tab any more (plan 143, E2b): the
        # Sync page has the folders, Sync now and the changes waiting.
        for retired in ("remoteFolders", "remoteGroupFolders", "remoteCompare", "remoteFetch"):
            assert find_item(window, retired) is None, retired
        for retired_text in ("Folders", "Compare with the server", "Changes from the server"):
            assert retired_text not in texts, retired_text
        # Settings that travel (plan 126.7): one switch per synced setting, drawn in this tab.
        assert find_item(window, "remoteGroupTravel") is not None
        assert "Settings that travel" in texts
        assert "Display name" in texts
        assert "Loudness normalization" in texts
    finally:
        _shutdown(runtime)


def test_the_four_tabs_come_in_order_and_share_one_backend(qapp: object, tmp_path: Path) -> None:
    """The page is Connection, Playback, Sync, Backups after About, one backend."""
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window = window_of(runtime)
        cast(Any, workspace_of(runtime)).pluginsView.openDetail(PLUGIN_ID)
        settle(runtime)

        keys = ("connection", "playback", "sync", "backups")
        tabs = [need_item(window, f"settingsTab_plugin:remote.{key}") for key in keys]
        xs = [tab.mapToScene(tab.position()).x() for tab in tabs]
        assert xs == sorted(xs)

        pages = plugin_ui_of(workspace_of(runtime)).settingsPagesFor(PLUGIN_ID)
        assert [(page["key"], page["label"]) for page in pages] == [
            (f"plugin:remote.{key}", label)
            for key, label in zip(keys, ("Connection", "Playback", "Sync", "Backups"), strict=True)
        ]
        backends = [
            plugin_ui_of(workspace_of(runtime)).settingsPageBackend(page["key"]) for page in pages
        ]
        assert backends[0] is not None
        assert all(backend is backends[0] for backend in backends)
    finally:
        _shutdown(runtime)


def test_the_sync_note_shows_until_the_first_match_is_done(qapp: object, tmp_path: Path) -> None:
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window = window_of(runtime)
        _open_tab(runtime, window, "sync")
        assert need_item(window, "remoteSyncOff").isVisible() is True
        assert any(text.startswith("Sync is off.") for text in visible_texts(window))

        backend = need_item(window, "remoteSettingsSync").property("backend")
        backend._context.settings.set(DONE_SETTING, "true")
        backend.changed.emit()
        settle(runtime)
        assert need_item(window, "remoteSyncOff").isVisible() is False
    finally:
        _shutdown(runtime)


def test_the_sync_tab_offers_the_setup_then_the_send_switch_once_set_up(
    qapp: object, tmp_path: Path
) -> None:
    """Plan 141: Set up sync while sync is off; then Send this computer's changes, both ways."""
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window = window_of(runtime)
        _open_tab(runtime, window, "sync")
        assert need_item(window, "remoteSetupSync").isVisible() is True
        assert need_item(window, "remoteSendChanges").isVisible() is False

        backend = need_item(window, "remoteSettingsSync").property("backend")
        backend._context.settings.set(DONE_SETTING, "true")
        backend.changed.emit()
        settle(runtime)
        assert need_item(window, "remoteSetupSync").isVisible() is False
        send = need_item(window, "remoteSendChanges")
        assert send.isVisible() is True
        assert send.property("checked") is True

        backend.setSendChanges(False)
        settle(runtime)
        assert sync_direction(backend._context) == DOWNLOAD_ONLY
        assert need_item(window, "remoteSendChanges").property("checked") is False
        backend.setSendChanges(True)
        assert sync_direction(backend._context) == BOTH
    finally:
        _shutdown(runtime)


def test_device_rows_name_this_computer_and_the_others() -> None:
    now = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)
    raw = [
        {
            "device_id": "d1",
            "name": "Studio laptop",
            "kind": "desktop",
            "last_seen_utc": "2026-11-03T11:59:00Z",
            "current": True,
        },
        {
            "device_id": "d2",
            "name": "Desk PC",
            "kind": "desktop",
            "last_seen_utc": "2026-11-01T12:00:00Z",
            "current": False,
        },
        {
            "device_id": "d3",
            "name": "Phone",
            "kind": "phone",
            "last_seen_utc": "2026-10-01T12:00:00Z",
            "current": False,
        },
    ]
    rows = device_rows(raw, now)
    assert rows[0] == {
        "deviceId": "d1",
        "name": "Studio laptop",
        "kind": "desktop",
        "kindText": "Windows",
        "lastSeen": "connected now",
        "current": True,
    }
    assert rows[1]["lastSeen"] == "last seen 2 days ago"
    assert rows[1]["current"] is False
    assert rows[2]["kindText"] == "Phone"
    assert rows[2]["lastSeen"] == "last seen on 2026-10-01"


def test_last_seen_text_reads_each_age() -> None:
    now = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)
    assert last_seen_text("2026-11-03T11:59:30Z", now) == "last seen just now"
    assert last_seen_text("2026-11-03T11:30:00Z", now) == "last seen 30 min ago"
    assert last_seen_text("2026-11-03T09:00:00Z", now) == "last seen 3 h ago"
    assert last_seen_text("2026-11-02T12:00:00Z", now) == "last seen 1 day ago"
    assert last_seen_text("not a time", now) == "last seen at an unknown time"


def test_the_plugin_page_has_no_activity_tab(qapp: object, tmp_path: Path) -> None:
    """Plan 144 W1f: the Activity tab is removed; the log stays in the database."""
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window = window_of(runtime)
        cast(Any, workspace_of(runtime)).pluginsView.openDetail(PLUGIN_ID)
        settle(runtime)
        assert find_item(window, "settingsTab_plugin:remote.activity") is None
        assert find_item(window, "remoteSettingsActivity") is None
        assert "Activity" not in visible_texts(window)
    finally:
        _shutdown(runtime)


def test_the_plugin_contributes_no_header_status_item_and_no_activity_page(tmp_path: Path) -> None:
    """Plan 144 W1f: the header cloud icon is gone; the conflicts stay in the bell and the badge."""
    context, _ = make_sync_context(tmp_path, FakeLibrary([], []), new_device_id())
    service = create(context)
    try:
        contributions = service.contributions()
        assert [item for item in contributions if isinstance(item, StatusItem)] == []
        pages = [item.page_id for item in contributions if isinstance(item, SettingsPage)]
        assert pages == ["connection", "playback", "sync", "backups"]
    finally:
        service.unload()


def _run_inline(
    context: object, label: str, work: Callable[[object], Any], done: Callable[..., None], **_: Any
) -> None:
    """Run a job at once and call back at once: the write is then done when the call returns."""
    done(work(None), None)


class _ConnectedLink:
    """Stands in for the connection of the page: connected, two devices, and a recording client."""

    def __init__(self) -> None:
        self.state = "connected"
        self.state_text = "Connected to music.example.net."
        self.signed_in = True
        self.busy = False
        self.server_url = "https://music.example.net"
        self.user_name = "ana"
        self.device_name = "Studio laptop"
        self.devices = [
            {"device_id": "d1", "name": "Studio laptop", "kind": "desktop", "current": True},
            {"device_id": "d2", "name": "Desk PC", "kind": "desktop", "current": False},
        ]
        self.revoked: list[str] = []
        self.deleted: list[str] = []
        self._client = MagicMock()
        self._client.delete_backup.side_effect = self.deleted.append
        self._client.backups.return_value = []
        self._client.backup_settings.return_value = {"daily": 30, "weekly": 12}

    def client(self) -> Any:
        return self._client

    def revoke(self, device_id: str) -> None:
        self.revoked.append(device_id)


def _answer(window: Any, runtime: Any, key: str) -> None:
    """Press the button ``key`` of the page's ConfirmDialog."""
    (button,) = [item for item in find_items(window, f"confirmButton_{key}") if item.isVisible()]
    press(button)
    settle(runtime)


def test_revoke_and_delete_backup_ask_first_in_a_confirm_dialog(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Revoke and Delete open the ConfirmDialog of Mtee; only its danger button acts."""
    monkeypatch.setattr(settings_backend, "submit", _run_inline)
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window = window_of(runtime)
        _open_tab(runtime, window, "connection")
        backend = need_item(window, "remoteSettingsConnection").property("backend")
        link = _ConnectedLink()
        backend._connection = link
        backend.changed.emit()
        settle(runtime)

        tags = [item for item in find_items(window, "remoteDeviceCurrent") if item.isVisible()]
        assert [tag.property("text") for tag in tags] == ["This computer"], "one TagChip"
        # The ConfirmDialog is a Popup: a QObject child of the tab, drawn on the overlay.
        page = need_item(window, "remoteSettingsConnection")
        dialog = page.findChild(QObject, "remoteConfirm")
        assert dialog is not None
        assert dialog.property("visible") is False

        (revoke,) = [item for item in find_items(window, "remoteRevoke") if item.isVisible()]
        press(revoke)
        settle(runtime)
        assert dialog.property("visible") is True
        assert dialog.property("title") == "Revoke Desk PC?"
        _answer(window, runtime, "cancel")
        assert link.revoked == []
        press(revoke)
        settle(runtime)
        _answer(window, runtime, "confirm")
        assert link.revoked == ["d2"]

        # The backups are on their own tab; its own ConfirmDialog asks before a delete.
        _open_tab(runtime, window, "backups")
        backend._backup_rows = [
            {
                "backupId": "b1",
                "when": "3 Nov 2026",
                "kind": "Manual",
                "device": "Desk PC",
                "size": "2 MB",
            }
        ]
        backend.changed.emit()
        settle(runtime)
        page = need_item(window, "remoteSettingsBackups")
        dialog = page.findChild(QObject, "remoteConfirm")
        assert dialog is not None
        assert dialog.property("visible") is False

        press(need_item(window, "remoteDeleteBackup"))
        settle(runtime)
        assert dialog.property("title") == "Delete this backup?"
        assert "3 Nov 2026 · Manual" in str(dialog.property("text"))
        _answer(window, runtime, "cancel")
        assert link.deleted == []
        press(need_item(window, "remoteDeleteBackup"))
        settle(runtime)
        _answer(window, runtime, "confirm")
        assert link.deleted == ["b1"]
    finally:
        _shutdown(runtime)
