"""The Sync page in the real window (plan 143, E2b; left-aligned as the settings pages, plan 144).

The page is opened by the Sync button of the Remote window, as the person does. Nothing is
connected here, so the page shows "Sync is off" until it is set up in the test. Stop syncing asks
first in its ConfirmDialog; the link is removed by a real job, which ``settle`` waits for.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from mtee.plugins.remote.first_match import DONE_SETTING  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.store import FolderMapping  # pyright: ignore[reportMissingImports]
from PySide6.QtCore import QObject, QUrl
from PySide6.QtQml import QQmlComponent
from tests.helpers.ui_plugin import (
    click,
    find_item,
    find_items,
    need_item,
    settle,
    start_app,
    visible_texts,
    window_of,
    workspace_of,
)
from tests.plugins.remote.conftest import PLUGIN_DIR
from tests.plugins.remote.helpers import press

from mtee.app import _shutdown

UI_DIR = PLUGIN_DIR / "remote" / "ui"
ACTIVITY = "activity-remote.remote"


def _open_sync_page(runtime: Any, window: Any) -> None:
    """The Remote window, then its Sync button: the Sync page opens as a tab."""
    if find_item(window, "pluginPaneAction_sync") is None:
        click(window, need_item(window, ACTIVITY))
        settle(runtime)
    if find_item(window, "pluginPaneAction_sync") is None:
        # A restart may have kept the window open: the first click shows it, not the next.
        click(window, need_item(window, ACTIVITY))
        settle(runtime)
    click(window, need_item(window, "pluginPaneAction_sync"))
    settle(runtime)


def _confirm(window: Any) -> Any:
    """The page's ConfirmDialog: a popup object, searched in the window each time it is read."""
    dialog = window.findChild(QObject, "remoteSyncConfirm")
    assert dialog is not None
    return dialog


def _answer(window: Any, runtime: Any, key: str) -> None:
    """Press the button ``key`` of the page's ConfirmDialog."""
    (button,) = [item for item in find_items(window, f"confirmButton_{key}") if item.isVisible()]
    press(button)
    settle(runtime)


def test_the_sync_page_compiles_in_the_application(qapp: object, tmp_path: Path) -> None:
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window_of(runtime)
        errors: dict[str, list[str]] = {}
        names = ("sync_page.qml", "settings_sync.qml")
        for name in names:
            component = QQmlComponent(runtime.engine, QUrl.fromLocalFile(str(UI_DIR / name)))
            errors[name] = [error.toString() for error in component.errors()]
            component.deleteLater()
        assert errors == {name: [] for name in names}
    finally:
        _shutdown(runtime)


def test_the_sync_page_column_starts_at_the_left_margin_of_the_settings_pages(
    qapp: object, tmp_path: Path
) -> None:
    """The page is anchored left like a settings page: the same 24 px margin, not centred."""
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window = window_of(runtime)
        _open_sync_page(runtime, window)
        column = need_item(window, "remoteSyncColumn")
        assert column.property("x") == 24
        # A settings page of the plugin sits in a loader, the loader in the layout's column at the
        # same 24 px left margin.
        cast(Any, workspace_of(runtime)).pluginsView.openDetail("remote")
        settle(runtime)
        click(window, need_item(window, "settingsTab_plugin:remote.sync"))
        settle(runtime)
        settings_page = need_item(window, "remoteSettingsSync")
        assert settings_page.parentItem().parentItem().property("x") == 24
    finally:
        _shutdown(runtime)


def test_the_window_sync_button_opens_the_sync_page_which_says_sync_is_off(
    qapp: object, tmp_path: Path
) -> None:
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window = window_of(runtime)
        _open_sync_page(runtime, window)

        page = need_item(window, "remoteSyncPage")
        assert page.isVisible() is True
        assert need_item(window, "remoteSyncStatus").property("text") == "Sync is off"
        assert need_item(window, "remoteSyncSetUp").isVisible() is True
        assert find_item(window, "remoteSyncNow") is not None
        assert need_item(window, "remoteSyncNow").isVisible() is False
        assert "No folder syncs yet." in visible_texts(window)
        assert "Nothing waiting." in visible_texts(window)
        assert "No conflicts." in visible_texts(window)
    finally:
        _shutdown(runtime)


def test_once_set_up_the_page_offers_sync_now_and_the_folder_links_can_be_stopped(
    qapp: object, tmp_path: Path
) -> None:
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window = window_of(runtime)
        _open_sync_page(runtime, window)
        backend = need_item(window, "remoteSyncPage").property("backend")
        backend._context.settings.set(DONE_SETTING, "true")
        backend._store.save_mapping(FolderMapping("C:/Music/Test", "root-1", "Incoming", ""))
        backend.changed.emit()
        settle(runtime)

        assert need_item(window, "remoteSyncSetUp").isVisible() is False
        assert need_item(window, "remoteSyncNow").isVisible() is True
        assert need_item(window, "remoteSyncFolder").isVisible() is True
        assert "Both ways" in visible_texts(window)

        press(need_item(window, "remoteSyncStop"))
        settle(runtime)
        assert _confirm(window).property("title") == "Stop syncing Test?"
        assert (
            _confirm(window).property("text")
            == "Its files stay on this computer and on the server."
        )
        _answer(window, runtime, "cancel")
        assert backend._store.mappings() != []

        press(need_item(window, "remoteSyncStop"))
        settle(runtime)
        _answer(window, runtime, "confirm")
        assert backend._store.mappings() == []
        assert [item for item in find_items(window, "remoteSyncFolder") if item.isVisible()] == []
    finally:
        _shutdown(runtime)
