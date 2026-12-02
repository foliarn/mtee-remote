"""Load one QML file of the plugin on its own, with a stand-in backend (plan 145, W3).

The backup dialog and the Sync page are drawn from a backend; these tests give them a fake one
whose lists the test sets, so that every state (rows, tidy notice, narrow width, sending) is
reached without a server. The window is offscreen; ``grab`` saves a picture of it for the
comparison with the mock-up.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from tests.plugins.remote.conftest import PLUGIN_DIR

from mtee.assets import qml_dir
from mtee.models.icon_provider import ICON_PROVIDER_ID, IconProvider

UI_DIR = PLUGIN_DIR / "remote" / "ui"


class _Dialog(QObject):
    """The ``dialog`` the core hands to a plugin dialog: ``close()`` is all the file uses."""

    def __init__(self) -> None:
        super().__init__()
        self.closed = 0

    @Slot()
    def close(self) -> None:
        self.closed += 1


class FakeBackup(QObject):
    """The ``BackupBackend`` as the dialog and the Sync page read it; its calls are recorded."""

    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[dict[str, Any]] = []
        self.offer: dict[str, Any] = {}
        self.working = False
        self.progress = 0.0
        self.selected: set[str] = set()
        self.collections: list[dict[str, Any]] = []
        self.songs: dict[str, list[dict[str, Any]]] = {}
        self.calls: list[tuple[Any, ...]] = []

    @Property(list, notify=changed)
    def folders(self) -> list[dict[str, Any]]:
        return [{**row, "selected": row["path"] in self.selected} for row in self.rows]

    @Property(dict, notify=changed)
    def tidyOffer(self) -> dict[str, Any]:  # noqa: N802
        return self.offer

    @Property(bool, notify=changed)
    def analysing(self) -> bool:
        return self.working

    @Property(float, notify=changed)
    def analysisProgress(self) -> float:  # noqa: N802
        return self.progress

    @Property(str, notify=changed)
    def startLabel(self) -> str:  # noqa: N802
        count = len(self.selected)
        return f"Back up {count} folder{'' if count == 1 else 's'} (12 GB)" if count else "Back up"

    @Property(bool, notify=changed)
    def canStart(self) -> bool:  # noqa: N802
        return bool(self.selected)

    @Property(list, notify=changed)
    def remoteOnly(self) -> list[dict[str, Any]]:  # noqa: N802
        return self.collections

    @Property(int, notify=changed)
    def remoteOnlyCount(self) -> int:  # noqa: N802
        return sum(int(item["songs"]) for item in self.collections)

    @Property(str, notify=changed)
    def remoteOnlyText(self) -> str:  # noqa: N802
        return f"{self.remoteOnlyCount} songs"

    @Slot(str, bool)
    def setSelected(self, path: str, value: bool) -> None:  # noqa: N802
        self.calls.append(("setSelected", path, value))
        (self.selected.add if value else self.selected.discard)(path)
        self.changed.emit()

    @Slot(str, bool)
    def setTicked(self, path: str, value: bool) -> None:  # noqa: N802
        self.calls.append(("setTicked", path, value))

    @Slot()
    def later(self) -> None:
        self.calls.append(("later",))

    @Slot()
    def start(self) -> None:
        self.calls.append(("start",))

    @Slot()
    def refresh(self) -> None:
        self.calls.append(("refresh",))

    @Slot()
    def markFoldersSeen(self) -> None:  # noqa: N802
        self.calls.append(("markFoldersSeen",))

    @Slot(str, int, int, result=list)
    def remoteOnlySongs(self, collection: str, limit: int, offset: int) -> list[dict[str, Any]]:  # noqa: N802
        self.calls.append(("remoteOnlySongs", collection, limit, offset))
        return self.songs.get(collection, [])[offset : offset + limit]

    @Slot(str)
    def downloadSong(self, track_id: str) -> None:  # noqa: N802
        self.calls.append(("downloadSong", track_id))

    @Slot(str)
    def downloadCollection(self, name: str) -> None:  # noqa: N802
        self.calls.append(("downloadCollection", name))


class FakeSyncPage(QObject):
    """The ``SyncPageBackend`` as the Sync page reads it."""

    changed = Signal()

    def __init__(self, backup: FakeBackup) -> None:
        super().__init__()
        self._backup = backup
        self.folder_rows: list[dict[str, Any]] = []
        self.sending: list[dict[str, Any]] = []
        self.sending_label = ""
        self.last = "Last synced 2 min ago"
        self.playlists: list[dict[str, Any]] = []
        self.playlists_label = "0 playlists and likes · 0 songs"
        self.conflicts: list[dict[str, Any]] = []
        self.sync_ok = True
        self.calls: list[tuple[Any, ...]] = []

    @Property(QObject, constant=True)
    def backup(self) -> QObject:
        return self._backup

    @Property(list, notify=changed)
    def folderRows(self) -> list[dict[str, Any]]:  # noqa: N802
        return self.folder_rows

    @Property(list, notify=changed)
    def sendingRows(self) -> list[dict[str, Any]]:  # noqa: N802
        return self.sending

    @Property(str, notify=changed)
    def sendingText(self) -> str:  # noqa: N802
        return self.sending_label

    @Property(str, notify=changed)
    def lastSyncText(self) -> str:  # noqa: N802
        return self.last

    @Property(list, notify=changed)
    def playlistRows(self) -> list[dict[str, Any]]:  # noqa: N802
        return self.playlists

    @Property(str, notify=changed)
    def playlistsText(self) -> str:  # noqa: N802
        return self.playlists_label

    @Property(list, notify=changed)
    def changeRows(self) -> list[dict[str, Any]]:  # noqa: N802
        return []

    @Property(list, notify=changed)
    def conflictRows(self) -> list[dict[str, Any]]:  # noqa: N802
        return self.conflicts

    @Property(bool, notify=changed)
    def canSync(self) -> bool:  # noqa: N802
        return self.sync_ok

    @Property(bool, notify=changed)
    def showApply(self) -> bool:  # noqa: N802
        return False

    @Property(bool, notify=changed)
    def canRetry(self) -> bool:  # noqa: N802
        return False

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return False

    @Property(int, notify=changed)
    def pendingCount(self) -> int:  # noqa: N802
        return 0

    @Slot()
    def syncNow(self) -> None:  # noqa: N802
        self.calls.append(("syncNow",))

    @Slot()
    def markFoldersSeen(self) -> None:  # noqa: N802
        self.calls.append(("markFoldersSeen",))

    @Slot(str)
    def openConflict(self, row_id: str) -> None:  # noqa: N802
        self.calls.append(("openConflict", row_id))


@dataclass
class Loaded:
    """One QML file loaded in an offscreen window."""

    engine: QQmlEngine
    window: QQuickWindow
    item: QQuickItem
    component: QQmlComponent
    dialog: _Dialog = field(default_factory=_Dialog)

    def find(self, name: str) -> list[QQuickItem]:
        found: list[QQuickItem] = []
        pending: list[QQuickItem] = [self.item]
        while pending:
            item = pending.pop()
            if item.objectName() == name:
                found.append(item)
            pending.extend(item.childItems())
        return found

    def need(self, name: str) -> QQuickItem:
        found = self.find(name)
        assert found, f"no QML item named {name}"
        return found[0]

    def grab(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        QGuiApplication.processEvents()
        self.window.grabWindow().save(str(path))

    def resize(self, width: int, height: int) -> None:
        """Resize the window; a page fills it, a dialog keeps its own width."""
        self.window.resize(width, height)
        if self.item.objectName() != "backupDialog":
            self.item.setWidth(width)
            self.item.setHeight(height)
        QGuiApplication.processEvents()

    def close(self) -> None:
        # The page reports to its backend when it is destroyed: let go of the stand-in first.
        self.item.setProperty("backend", None)
        self.window.destroy()
        self.engine.deleteLater()


def load(qml: str, backend: QObject, width: int, height: int, **properties: Any) -> Loaded:
    """Create ``ui/<qml>`` in a ``width`` x ``height`` window and give it ``backend``."""
    engine = QQmlEngine()
    engine.addImportPath(str(qml_dir()))
    engine.addImageProvider(ICON_PROVIDER_ID, IconProvider())
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(UI_DIR / qml)))
    assert component.status() == QQmlComponent.Status.Ready, [
        error.toString() for error in component.errors()
    ]
    window = QQuickWindow()
    window.resize(width, height)
    window.setColor("#18181B")
    item = cast(QQuickItem, component.create())
    assert item is not None, [error.toString() for error in component.errors()]
    item.setParentItem(window.contentItem())
    item.setProperty("backend", backend)
    for key, value in properties.items():
        item.setProperty(key, value)
    window.show()
    loaded = Loaded(engine, window, item, component)
    if qml == "backup.qml":
        item.setProperty("dialog", loaded.dialog)
    else:
        item.setWidth(width)
        item.setHeight(height)
    QGuiApplication.processEvents()
    return loaded
