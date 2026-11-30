"""The Remote window in the real window (plan 143, E2a): its header, its foot and its folder tree.

Started with ``--plugin-dir plugins`` and the remote plugin switched on, as Settings > Plugins
would leave it. Nothing is connected, so the window shows its empty states.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtQuick import QQuickItem
from tests.helpers.ui_plugin import (
    click,
    find_item,
    need_item,
    settle,
    start_app,
    visible_texts,
    window_of,
)
from tests.plugins.remote.conftest import PLUGIN_DIR

from mtee.app import _shutdown

ACTIVITY = "activity-remote.remote"
RETIRED_SECTIONS = ("changes", "conflicts", "backups", "log")


def _drawn(item: QQuickItem | None) -> bool:
    """Whether an item and every parent of it is visible, as the eye sees it."""
    current = item
    while current is not None:
        if not current.isVisible():
            return False
        current = current.parentItem()
    return item is not None


def test_the_remote_window_has_its_cog_and_sync_and_a_foot_line(
    qapp: object, tmp_path: Path
) -> None:
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window = window_of(runtime)
        settle(runtime)
        click(window, need_item(window, ACTIVITY))
        settle(runtime)

        texts = visible_texts(window)
        assert find_item(window, "pluginPaneAction_settings") is not None
        assert find_item(window, "pluginPaneAction_sync") is not None
        # The folder tree is the body of the window: its one section (titled Library, not drawn).
        assert find_item(window, "pluginSection_remote.server") is not None
        # One section and no title drawn for it: the folder tree is the body of the window.
        assert "LIBRARY" not in texts
        # The retired sections are not drawn any more.
        for section in RETIRED_SECTIONS:
            assert not _drawn(find_item(window, f"pluginSection_remote.{section}")), section
        # Not connected: the foot says so, and nothing else.
        assert "Not connected" in texts
        assert "Connect: Plugins > MTEE Remote." not in texts
    finally:
        _shutdown(runtime)


def test_the_library_folders_are_drawn_in_the_remote_window(qapp: object, tmp_path: Path) -> None:
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window = window_of(runtime)
        settle(runtime)
        click(window, need_item(window, ACTIVITY))
        settle(runtime)

        assert _drawn(find_item(window, "pluginSection_remote.server"))
        assert "LIBRARY" not in visible_texts(window)
    finally:
        _shutdown(runtime)
