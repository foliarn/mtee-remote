"""The Sync page (plans 143 to 145): in the real window, and on its own with a stand-in backend.

The real window is opened by the Remote window's Sync button, as the person does; nothing is
connected there, so the page shows the empty state of each section. The sections, the folder
boxes, the narrow width and the folds are checked on the QML file alone (``qml_helpers``).
``W3_PICTURES`` (a folder) makes these tests save pictures of the page for the mock-up comparison.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QUrl
from PySide6.QtQml import QQmlComponent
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
from tests.plugins.remote.qml_helpers import FakeBackup, FakeSyncPage, Loaded, load

from mtee.app import _shutdown

UI_DIR = PLUGIN_DIR / "remote" / "ui"
ACTIVITY = "activity-remote.remote"
TALL = 3400
DOT = "\u00b7"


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


def test_the_pages_compile_in_the_application(qapp: object, tmp_path: Path) -> None:
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window_of(runtime)
        errors: dict[str, list[str]] = {}
        names = ("sync_page.qml", "backup.qml", "settings_sync.qml")
        for name in names:
            component = QQmlComponent(runtime.engine, QUrl.fromLocalFile(str(UI_DIR / name)))
            errors[name] = [error.toString() for error in component.errors()]
            component.deleteLater()
        assert errors == {name: [] for name in names}
    finally:
        _shutdown(runtime)


def test_the_window_sync_button_opens_the_sync_page_without_syncing(
    qapp: object, tmp_path: Path
) -> None:
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window = window_of(runtime)
        _open_sync_page(runtime, window)

        assert need_item(window, "remoteSyncPage").isVisible() is True
        assert need_item(window, "remoteSyncStatus").property("text") == "Not synced yet"
        assert need_item(window, "remoteSyncNow").property("enabledAction") is False
        shown = visible_texts(window)
        assert "Nothing waiting." in shown
        assert "No conflicts." in shown
        assert "Backed up folders" in shown
        assert "Only on the server" in shown
    finally:
        _shutdown(runtime)


def _folder(name: str, path: str, **extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "path": path,
        "name": name,
        "localText": path,
        "serverText": f"music/{name}",
        "ticked": True,
        "isNew": False,
        "sending": False,
        "status": "Up to date",
    }
    row.update(extra)
    return row


def _page() -> tuple[FakeSyncPage, FakeBackup]:
    backup = FakeBackup()
    page = FakeSyncPage(backup)
    page.folder_rows = [
        _folder("foliarn", "C:/Users/flori/Desktop/foliarn"),
        _folder("mixs", "C:/Users/flori/Music/mixs", sending=True, status=f"Sending {DOT} 3 left"),
        _folder(
            "Recording",
            "C:/Users/flori/Music/rekordbox/Recording",
            ticked=False,
            isNew=True,
            status="Not backed up",
        ),
    ]
    page.sending_label = f"3 songs left {DOT} 168 MB"
    page.sending = [
        {
            "name": "MPH - Barrington.flac",
            "state": "sending",
            "progress": 0.62,
            "detail": f"58 MB {DOT} 62 %",
        },
        {
            "name": "SKIYE - Die Twice Tonight.flac",
            "state": "waiting",
            "progress": 0,
            "detail": f"61 MB {DOT} waiting",
        },
        {
            "name": "voltage - Trippin.flac",
            "state": "waiting",
            "progress": 0,
            "detail": f"49 MB {DOT} waiting",
        },
    ]
    backup.collections = [
        {
            "name": "vinyles",
            "label": "vinyles",
            "songs": 120,
            "songsText": "120 songs",
            "note": "The folder vinyles will be created on this computer and added to your "
            "library when you download.",
        },
        {
            "name": "foliarn",
            "label": "foliarn",
            "songs": 3,
            "songsText": "3 songs",
            "note": "Already in your library as entries, only the files are missing.",
        },
    ]
    backup.songs = {
        "vinyles": [
            {"trackId": f"v{i}", "name": f"Artist - Song number {i}.flac"} for i in range(120)
        ],
        "foliarn": [{"trackId": f"f{i}", "name": f"Loefah - Mud {i}.flac"} for i in range(3)],
    }
    page.playlists = [
        {"name": "Warm up", "songs": 38, "songsText": "38 songs", "kind": "playlist"},
        {"name": "Likes", "songs": 16, "songsText": "16 songs", "kind": "likes"},
    ]
    page.playlists_label = f"1 playlist and likes {DOT} 54 songs"
    return page, backup


def _save(loaded: Loaded, name: str) -> None:
    folder = os.environ.get("W3_PICTURES")
    if folder:
        loaded.grab(Path(folder) / name)


def _texts(loaded: Loaded) -> list[str]:
    return [str(text) for text in _visible(loaded, "text")]


def _visible(loaded: Loaded, prop: str) -> list[Any]:
    found: list[Any] = []
    for item in _descendants(loaded.item):
        value = item.property(prop)
        if isinstance(value, str) and item.isVisible():
            found.append(value)
    return found


def _descendants(root: Any) -> list[Any]:
    found: list[Any] = []
    pending = [root]
    while pending:
        item = pending.pop()
        found.append(item)
        pending.extend(item.childItems())
    return found


def _y(item: Any) -> float:
    return item.mapToScene(QPointF(0, 0)).y()


def _folder_boxes(loaded: Loaded) -> list[Any]:
    return sorted(loaded.find("remoteSyncFolderBox"), key=_y)


def test_the_header_has_the_title_and_sync_now_on_one_row_and_the_last_sync_below(
    qapp: object,
) -> None:
    page, _ = _page()
    loaded = load("sync_page.qml", page, 1000, 960)
    try:
        title = loaded.need("remoteSyncTitleRow")
        button = loaded.need("remoteSyncNow")
        status = loaded.need("remoteSyncStatus")
        assert _y(title) <= _y(button) < _y(title) + title.height()
        column = loaded.need("remoteSyncColumn")
        right = column.mapToScene(QPointF(column.width(), 0)).x()
        assert abs(button.mapToScene(QPointF(button.width(), 0)).x() - right) <= 1
        assert status.property("text") == "Last synced 2 min ago"
        assert _y(status) >= _y(title) + title.height()
        assert button.property("enabledAction") is True

        click(loaded.window, button)
        assert ("syncNow",) in page.calls

        page.sync_ok = False
        page.changed.emit()
        assert button.property("enabledAction") is False
        _save(loaded, "w3-sync-page.png")
    finally:
        loaded.close()


def test_the_column_is_centred_and_720_wide_at_most(qapp: object) -> None:
    page, _ = _page()
    loaded = load("sync_page.qml", page, 1400, 900)
    try:
        column = loaded.need("remoteSyncColumn")
        assert column.width() == 720
        assert abs(column.x() - (1400 - 720) / 2) <= 1
    finally:
        loaded.close()


def test_nothing_overflows_the_column_at_any_width(qapp: object) -> None:
    page, backup = _page()
    # Long names everywhere: a path, a song, a server-only song, a conflict.
    page.folder_rows[0]["localText"] = "C:/Users/flori/" + "A very long folder name/" * 6
    page.sending[0]["name"] = "A very long file name that goes on " * 4 + ".flac"
    backup.songs["foliarn"][0]["name"] = "An extremely long song name " * 6 + ".flac"
    page.conflicts = [
        {"id": "c1", "name": "A conflict with a very long title " * 4, "icon": "alert"}
    ]
    loaded = load("sync_page.qml", page, 1000, TALL)
    try:
        for width in (1000, 640, 480, 360):
            loaded.resize(width, 900)
            column = loaded.need("remoteSyncColumn")
            left = column.mapToScene(QPointF(0, 0)).x()
            right = left + column.width()
            assert column.width() == min(720, width - 48)
            assert left >= 24 - 1
            for item in _descendants(column):
                if not item.isVisible() or item is column:
                    continue
                edge = item.mapToScene(QPointF(item.width(), 0)).x()
                name = item.objectName() or str(item)
                assert edge <= right + 1, f"{name} at {width}: {edge} > {right}"
        _save(loaded, "w3-sync-page-narrow.png")
    finally:
        loaded.close()


def test_the_folder_rows_tick_untick_and_show_the_new_chip_and_status(qapp: object) -> None:
    page, backup = _page()
    loaded = load("sync_page.qml", page, 1000, TALL)
    try:
        assert len(loaded.find("remoteSyncFolder")) == 3
        assert [box.property("checked") for box in _folder_boxes(loaded)] == [True, True, False]
        (chip,) = [item for item in loaded.find("remoteSyncNew") if item.isVisible()]
        assert chip.property("text") == "New"
        texts = _texts(loaded)
        assert f"Sending {DOT} 3 left" in texts
        assert "Not backed up" in texts
        assert "Up to date" in texts

        click(loaded.window, _folder_boxes(loaded)[2])
        click(loaded.window, _folder_boxes(loaded)[0])

        assert ("setTicked", "C:/Users/flori/Music/rekordbox/Recording", True) in backup.calls
        assert ("setTicked", "C:/Users/flori/Desktop/foliarn", False) in backup.calls
    finally:
        loaded.close()


def test_leaving_the_page_marks_the_folders_as_seen(qapp: object) -> None:
    page, _ = _page()
    loaded = load("sync_page.qml", page, 1000, TALL)
    try:
        assert ("markFoldersSeen",) not in page.calls
        loaded.item.setVisible(False)
        assert ("markFoldersSeen",) in page.calls
    finally:
        loaded.close()


def test_the_sending_section_shows_its_count_rows_and_progress(qapp: object) -> None:
    page, _ = _page()
    loaded = load("sync_page.qml", page, 1000, TALL)
    try:
        texts = _texts(loaded)
        assert f"3 songs left {DOT} 168 MB" in texts
        assert "MPH - Barrington.flac" in texts
        assert f"61 MB {DOT} waiting" in texts
        (progress,) = [item for item in loaded.find("remoteSyncProgress") if item.isVisible()]
        assert progress.property("progress") == 0.62
        assert loaded.need("remoteSyncNothing").isVisible() is False

        page.sending = []
        page.sending_label = ""
        page.changed.emit()
        assert "Nothing waiting." in _texts(loaded)
    finally:
        loaded.close()


def test_the_server_only_collections_fold_load_lazily_and_download(qapp: object) -> None:
    page, backup = _page()
    loaded = load("sync_page.qml", page, 1000, TALL)
    try:
        assert "123 songs" in _texts(loaded)
        assert len(loaded.find("remoteSyncCollection")) == 2
        # The first 10 songs of the long collection are read, not the 120.
        assert ("remoteOnlySongs", "vinyles", 10, 0) in backup.calls
        songs = [item for item in loaded.find("remoteSyncSong") if item.isVisible()]
        assert len(songs) == 13
        assert "Show 110 more" in _texts(loaded)
        assert "Download all" in _texts(loaded)

        first = sorted(loaded.find("remoteSyncSongDownload"), key=_y)[0]
        click(loaded.window, first)
        assert ("downloadSong", "v0") in backup.calls

        click(loaded.window, sorted(loaded.find("remoteSyncDownloadAll"), key=_y)[0])
        assert ("downloadCollection", "vinyles") in backup.calls

        click(loaded.window, sorted(loaded.find("remoteSyncCollectionHeader"), key=_y)[0])
        songs = [item for item in loaded.find("remoteSyncSong") if item.isVisible()]
        assert len(songs) == 3, "the first collection is folded, the second one stays open"
    finally:
        loaded.close()


def test_the_playlists_and_likes_fold_lists_names_and_counts(qapp: object) -> None:
    page, _ = _page()
    loaded = load("sync_page.qml", page, 1000, TALL)
    try:
        assert "1 playlist and likes" in _texts(loaded)
        assert "54 songs" in _texts(loaded)
        assert "Warm up" not in _texts(loaded)
        click(loaded.window, loaded.need("remoteSyncPlaylistsHeader"))
        names = _texts(loaded)
        assert "Warm up" in names and "Likes" in names and "16 songs" in names
    finally:
        loaded.close()


def test_conflicts_say_none_or_open_on_click(qapp: object) -> None:
    page, _ = _page()
    loaded = load("sync_page.qml", page, 1000, TALL)
    try:
        assert "No conflicts." in _texts(loaded)
        page.conflicts = [{"id": "c1", "name": "mixs/a.flac: tags differ", "icon": "alert"}]
        page.changed.emit()
        assert "No conflicts." not in _texts(loaded)
        click(loaded.window, loaded.need("remoteSyncConflict"))
        assert ("openConflict", "c1") in page.calls
    finally:
        loaded.close()
