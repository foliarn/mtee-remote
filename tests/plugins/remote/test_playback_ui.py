"""The Playback tab of the plugin page, in the real window (plans 127.5 and 127.6).

The group shows the quality of a server track on this computer (Original by default), the cache
size in GB and the Clear cache button with the size of the cache. It is drawn with or without a
connection, since the cache is on this computer.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from mtee.plugins.remote.cache import open_cache  # pyright: ignore[reportMissingImports]
from tests.helpers.ui_plugin import (
    click,
    find_item,
    need_item,
    plugin_ui_of,
    settle,
    start_app,
    visible_texts,
    window_of,
    workspace_of,
)
from tests.plugins.remote.conftest import PLUGIN_DIR
from tests.plugins.remote.helpers import press

from mtee.app import _shutdown

PLAYBACK = "plugin:remote.playback"


def test_playback_group_has_the_quality_levels_the_cache_size_and_clear_cache(
    qapp: object, tmp_path: Path
) -> None:
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        workspace = workspace_of(runtime)
        window = window_of(runtime)
        # The Playback tab of the plugin's page (plan 138.5).
        cast(Any, workspace).pluginsView.openDetail("remote")
        settle(runtime)
        click(window, need_item(window, "settingsTab_plugin:remote.playback"))
        settle(runtime)

        texts = visible_texts(window)
        for expected in ("Playback", "Quality on this computer", "Cache size (GB)", "Clear cache"):
            assert expected in texts, expected
        assert find_item(window, "remoteGroupPlayback") is not None
        for level in ("Original", "Lossless", "320 kbps", "128 kbps"):
            assert level in texts, level
        assert need_item(window, "remoteLevelOriginal").property("checked") is True
        assert need_item(window, "remoteLevelLossless").property("checked") is False
        assert need_item(window, "remoteCacheSize").property("value") == 10
        assert find_item(window, "remoteClearCache") is not None
    finally:
        _shutdown(runtime)


def _open_playback(runtime: Any, window: Any) -> None:
    cast(Any, workspace_of(runtime)).pluginsView.openDetail("remote")
    settle(runtime)
    click(window, need_item(window, "settingsTab_plugin:remote.playback"))
    settle(runtime)


def test_the_cache_size_and_its_limit_show_when_the_tab_opens_and_after_clear_cache(
    qapp: object, tmp_path: Path
) -> None:
    """Plan 144 W1f: the size is read when the backend arrives, not when the empty page is made."""
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window = window_of(runtime)
        backend = plugin_ui_of(workspace_of(runtime)).settingsPageBackend(PLAYBACK)
        folder = open_cache(backend._context).folder
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "item-copy.flac").write_bytes(b"x" * 2048)

        _open_playback(runtime, window)
        assert "Using 2.0 KB of 10 GB" in visible_texts(window)

        press(need_item(window, "action_remoteClearCache"))
        settle(runtime)
        assert "Using 0 B of 10 GB" in visible_texts(window)
        assert list(folder.iterdir()) == []
    finally:
        _shutdown(runtime)
