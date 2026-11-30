"""What the "Make available offline" folder question reads and calls (plan 141, S3).

A server-only track of a server folder with no mapping cannot be downloaded yet: the track menu
asks once where its copies go. ``ask`` keeps the selected track ids and the server roots that have
no mapping, and opens the dialog. ``confirm`` maps those roots to the chosen watched folder (a
refusal is shown and nothing is written), then starts the download of the kept ids. Sync stays off.
Graphical thread only.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import Property, QObject, Signal, Slot

from mtee.plugins.api import PluginContext

from ..offline import map_roots_to_folder
from ..store import RemoteStore

OFFLINE_DIALOG_ID = "offline_folder"
NO_FOLDER_SENTENCE = "Add a folder to your library first, then make the copies available offline."


class OfflineFolderBackend(QObject):
    """The backend of ``ui/offline_folder.qml``: the watched folders, the choice and Confirm."""

    changed = Signal()

    def __init__(
        self,
        context: PluginContext,
        store: RemoteStore,
        start_download: Callable[[list[str]], None],
    ) -> None:
        super().__init__()
        self._context = context
        self._store = store
        self._start_download = start_download
        self._track_ids: list[str] = []
        self._roots: list[str] = []
        self._folders: list[dict[str, str]] = []
        self._selected = 0
        self._error = ""

    def ask(self, track_ids: Sequence[str], root_ids: Sequence[str]) -> None:
        """Keep the selection and the unmapped server roots, and read the watched folders."""
        self._track_ids = list(track_ids)
        self._roots = list(root_ids)
        self._folders = [
            {"path": str(root.path), "name": Path(str(root.path)).name}
            for root in self._context.library.roots()
        ]
        self._selected = 0
        self._error = ""
        self.changed.emit()

    # -- properties ------------------------------------------------------------------------
    @Property(list, notify=changed)
    def folders(self) -> list[dict[str, str]]:
        return [dict(folder) for folder in self._folders]

    @Property(int, notify=changed)
    def selected(self) -> int:
        return self._selected

    @Property(str, notify=changed)
    def error(self) -> str:
        return self._error

    @Property(bool, notify=changed)
    def canConfirm(self) -> bool:  # noqa: N802
        return bool(self._folders)

    @Property(str, notify=changed)
    def noFolderText(self) -> str:  # noqa: N802
        return "" if self._folders else NO_FOLDER_SENTENCE

    # -- actions ---------------------------------------------------------------------------
    @Slot(int)
    def choose(self, index: int) -> None:
        if 0 <= index < len(self._folders):
            self._selected = index
            self.changed.emit()

    @Slot(result=bool)
    def confirm(self) -> bool:
        """Map the unmapped roots to the chosen folder and start the download. False when refused.

        The mapping is checked before anything is written; the download runs in the job of the
        track action, so the dialog closes once this returns True.
        """
        if not self._folders:
            self._error = NO_FOLDER_SENTENCE
            self.changed.emit()
            return False
        folder = self._folders[self._selected]["path"]
        try:
            map_roots_to_folder(self._store, self._roots, folder)
        except ValueError as error:
            self._error = str(error)
            self.changed.emit()
            return False
        track_ids = self._track_ids
        self._track_ids = []
        self._roots = []
        self._error = ""
        self._start_download(track_ids)
        return True
