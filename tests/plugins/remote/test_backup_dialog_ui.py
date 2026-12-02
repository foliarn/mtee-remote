"""The backup dialog (plan 145, screens 3 and 3b): rows, the button label, the tidy notice, Later.

The QML file is loaded on its own with a stand-in backend (``qml_helpers``); the real backend is
tested in ``test_backup_backend``. ``W3_PICTURES`` (a folder) makes the test save pictures of
the dialog for the comparison with the mock-up.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from PySide6.QtQuick import QQuickItem
from tests.helpers.ui_plugin import click
from tests.plugins.remote.qml_helpers import FakeBackup, load


def _folder(name: str, path: str, **extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "path": path,
        "name": name,
        "localText": path,
        "serverText": f"music/{name}",
        "ticked": False,
        "legacy": False,
        "isNew": False,
        "previewReady": True,
        "songs": 140,
        "summary": "140 to send · 12 GB",
        "movesText": "",
    }
    row.update(extra)
    return row


def _backup() -> FakeBackup:
    backup = FakeBackup()
    backup.rows = [
        _folder(
            "foliarn",
            "C:/Users/flori/Desktop/foliarn",
            songs=2950,
            summary="2,924 already on the server · 26 to send",
        ),
        _folder("mixs", "C:/Users/flori/Music/mixs"),
        _folder("Recording", "C:/Users/flori/Music/rekordbox/Recording", songs=38),
        _folder("done", "C:/Users/flori/Music/done", ticked=True),
    ]
    return backup


def _boxes(loaded: Any) -> list[Any]:
    """The boxes from top to bottom (the rows are drawn again after each tick)."""
    return sorted(loaded.find("backupFolderBox"), key=lambda box: box.y() + box.parentItem().y())


def _click_box(loaded: Any, index: int) -> None:
    click(loaded.window, _boxes(loaded)[index])


def _text(loaded: Any, name: str) -> str:
    return str(loaded.need(name).property("text"))


def _save(loaded: Any, name: str) -> None:
    folder = os.environ.get("W3_PICTURES")
    if folder:
        loaded.grab(Path(folder) / name)


def test_the_dialog_lists_the_folders_not_backed_up_all_unticked(qapp: object) -> None:
    backup = _backup()
    loaded = load("backup.qml", backup, 700, 760)
    try:
        assert len(loaded.find("backupFolder")) == 3, "the folder already backed up is not offered"
        assert all(not box.property("checked") for box in loaded.find("backupFolderBox"))
        assert not loaded.need("backupStart").property("enabledAction")
        assert _text(loaded, "backupStart") == "Back up"
        assert ("refresh",) in backup.calls
        assert loaded.find("backupTidyNotice")[0].isVisible() is False
        _save(loaded, "w3-dialog-empty.png")
    finally:
        loaded.close()


def test_ticking_a_folder_updates_the_button_and_start_backs_up_and_closes(qapp: object) -> None:
    backup = _backup()
    loaded = load("backup.qml", backup, 700, 760)
    try:
        _click_box(loaded, 0)
        _click_box(loaded, 1)

        assert backup.selected == {"C:/Users/flori/Desktop/foliarn", "C:/Users/flori/Music/mixs"}
        assert [box.property("checked") for box in _boxes(loaded)] == [True, True, False]
        assert _text(loaded, "backupStart") == "Back up 2 folders (12 GB)"
        assert loaded.need("backupStart").property("enabledAction") is True
        _save(loaded, "w3-dialog-two.png")

        click(loaded.window, loaded.need("backupStart"))

        assert ("start",) in backup.calls
        assert loaded.dialog.closed == 1
    finally:
        loaded.close()


def test_later_tells_the_backend_and_closes_without_backing_up(qapp: object) -> None:
    backup = _backup()
    loaded = load("backup.qml", backup, 700, 760)
    try:
        click(loaded.window, loaded.need("backupLater"))

        assert ("later",) in backup.calls
        assert ("start",) not in backup.calls
        assert loaded.dialog.closed == 1
    finally:
        loaded.close()


def test_the_tidy_notice_and_the_moves_line_show_for_the_offered_folder(qapp: object) -> None:
    backup = _backup()
    backup.rows[0]["movesText"] = (
        "2,924 songs at the root of music move into this collection when you back it up. "
        "Nothing is uploaded twice."
    )
    backup.offer = {
        "available": True,
        "name": "foliarn",
        "title": "Your server's songs match foliarn.",
        "text": "They will be moved to music/foliarn (no re-upload).",
    }
    loaded = load("backup.qml", backup, 700, 800)
    try:
        notice = loaded.need("backupTidyNotice")
        assert notice.isVisible() is True
        texts = [
            str(item.property("text"))
            for item in _descendants(notice)
            if isinstance(item.property("text"), str)
        ]
        assert "Your server's songs match foliarn." in texts
        assert "They will be moved to music/foliarn (no re-upload)." in texts
        assert any(
            "move into this collection" in str(item.property("text"))
            for item in _descendants(loaded.item)
        )
        _save(loaded, "w3-dialog-tidy.png")
    finally:
        loaded.close()


def test_the_comparison_shows_its_progress_while_a_folder_is_not_ready(qapp: object) -> None:
    backup = _backup()
    backup.rows = [_folder("mixs", "C:/Music/mixs", previewReady=False, summary="", songs=0)]
    backup.working = True
    backup.progress = 0.42
    loaded = load("backup.qml", backup, 700, 600)
    try:
        assert _text(loaded, "backupFolderSummary") == "Comparing with the server… 42 %"
    finally:
        loaded.close()


def test_the_dialog_fits_the_window_and_keeps_its_buttons_in_reach(qapp: object) -> None:
    backup = FakeBackup()
    backup.rows = [_folder(f"folder {i}", f"C:/Music/folder {i}") for i in range(30)]
    loaded = load("backup.qml", backup, 700, 560)
    try:
        start = loaded.need("backupStart")
        bottom = start.mapToScene(start.boundingRect().bottomLeft()).y()
        assert bottom <= 560 - 32
        scroll = loaded.need("backupScroll")
        assert scroll.property("contentHeight") > scroll.height()
    finally:
        loaded.close()


def _descendants(root: QQuickItem) -> list[QQuickItem]:
    found: list[QQuickItem] = []
    pending = [root]
    while pending:
        item = pending.pop()
        found.append(item)
        pending.extend(item.childItems())
    return found
