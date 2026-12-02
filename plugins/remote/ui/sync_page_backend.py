"""What the Sync page reads and calls (plans 143 and 145): a ``QObject`` over the sync engine.

The page is the plugin's tab ``remote.sync``: the status and Sync now, the backed up folders
(``backup``, the ``BackupBackend`` of the dialog: tick and untick), the songs being sent, the songs
that are only on the server, the playlists and the likes, and the conflicts. The rows of the
changes and the conflicts are the models of ``activity.RemoteActivity``, read here without a second
query. QML names are camel case, as Qt requires (``# noqa: N802``). Graphical thread only.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from mtee.plugins.api import PluginContext

from ..activity import (
    CHANGES_ID,
    CONFLICTS_ID,
    SYNC_OFF_ID,
    UP_TO_DATE_ID,
    RemoteActivity,
    ago_text,
)
from ..conflicts import ConflictFeature
from ..engine import CONNECTED, MANUAL, SyncEngine, last_sync, sync_mode
from ..first_match import sync_is_set_up
from ..offload import format_size
from ..push import failed_count
from ..store import RemoteStore
from .backup_backend import BACKUP_DIALOG_ID, BackupBackend

SENDING_SHOWN = 50
# The rows of the changes list that say a state, not a change. The folder suggestion stays: it is
# the one call to set sync up that the page shows while sync is off.
NOT_CHANGES = (SYNC_OFF_ID, UP_TO_DATE_ID)


def status_text(
    *,
    set_up: bool,
    state: str,
    busy: bool,
    fetching: bool,
    pending: int,
    last: str,
    now: datetime,
) -> str:
    """The one line of the status: what the sync is doing, or when it last finished.

    The first that applies wins: Sync is off, Not connected, Offline, Syncing with the uploads left,
    Fetching, Connecting, then the time of the last sync (or that there was none).
    """
    if not set_up:
        return "Backup is off"
    if state == "disconnected":
        return "Not connected"
    if state in ("offline", "error"):
        return "Offline"
    if busy and pending > 0:
        return f"Syncing · {pending:,} left"
    if busy:
        return "Syncing…"
    if fetching:
        return "Fetching changes…"
    if state == "connecting":
        return "Connecting…"
    ago = ago_text(last, now) if last else ""
    return f"Last synced {ago}" if ago else "Not synced yet"


def counts_text(playlists: int, likes: int) -> str:
    """'N playlists synced · M likes synced', with the words in the singular for one."""
    return (
        f"{playlists:,} playlist{'' if playlists == 1 else 's'} synced · "
        f"{likes:,} like{'' if likes == 1 else 's'} synced"
    )


class SyncPageBackend(QObject):
    """The backend of ``ui/sync_page.qml``: the status, the folders, the counts and the lists."""

    changed = Signal()

    def __init__(
        self,
        context: PluginContext,
        connection: Any,
        engine: SyncEngine,
        activity: RemoteActivity,
        conflicts: ConflictFeature,
        backup: BackupBackend,
    ) -> None:
        super().__init__()
        self._backup = backup
        self._context = context
        self._connection = connection
        self._engine = engine
        self._activity = activity
        self._conflicts = conflicts
        self._store = RemoteStore(context)
        engine.changed.connect(self.changed.emit)
        engine.sending_changed.connect(self.changed.emit)
        backup.changed.connect(self.changed.emit)
        connection.changed.connect(self.changed.emit)
        connection.stateChanged.connect(lambda _state: self.changed.emit())
        # The activity's models are read again on the same signal; the page follows their rows.
        activity.model(CHANGES_ID).rowsChanged.connect(self.changed.emit)
        activity.model(CONFLICTS_ID).rowsChanged.connect(self.changed.emit)

    # -- status and buttons ---------------------------------------------------------------
    def _set_up(self) -> bool:
        return sync_is_set_up(self._context)

    def _is_connected(self) -> bool:
        return self._connection.state == CONNECTED

    def _is_busy(self) -> bool:
        """A pass or a fetch runs now: the buttons that start one are off."""
        return self._engine.busy or self._engine.fetching

    @Property(bool, notify=changed)
    def syncSetUp(self) -> bool:  # noqa: N802
        return self._set_up()

    @Property(bool, notify=changed)
    def connected(self) -> bool:
        return self._is_connected()

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return self._is_busy()

    @Property(bool, notify=changed)
    def canSync(self) -> bool:  # noqa: N802
        """Sync now: connected and nothing running (a fetch also works while backup is off)."""
        return self._is_connected() and not self._is_busy()

    @Property(str, notify=changed)
    def statusText(self) -> str:  # noqa: N802
        return status_text(
            set_up=self._set_up(),
            state=self._connection.state,
            busy=self._engine.busy,
            fetching=self._engine.fetching,
            pending=self._engine.pending,
            last=last_sync(self._context),
            now=datetime.now(UTC),
        )

    @Property(int, notify=changed)
    def pendingCount(self) -> int:  # noqa: N802
        return self._engine.pending

    @Property(bool, notify=changed)
    def showApply(self) -> bool:  # noqa: N802
        """Manual mode with changes waiting: the Apply button shows."""
        return sync_mode(self._context) == MANUAL and self._engine.pending > 0

    @Property(bool, notify=changed)
    def canRetry(self) -> bool:  # noqa: N802
        return failed_count(self._store) > 0

    # -- the folders ------------------------------------------------------------------------
    @Property(QObject, constant=True)
    def backup(self) -> QObject:
        """The backup backend: folder rows, tick and untick, tidy, the songs only on the server."""
        return self._backup

    @Property(bool, notify=changed)
    def backupOn(self) -> bool:  # noqa: N802
        return bool(self._store.mappings())

    @Property(list, notify=changed)
    def folderRows(self) -> list[dict[str, Any]]:  # noqa: N802
        """Every library folder, ticked or not (see ``BackupBackend.folders`` for the keys)."""
        return list(self._backup_rows())

    def _backup_rows(self) -> list[dict[str, Any]]:
        rows = self._backup.property("folders")
        return list(rows) if isinstance(rows, list) else []

    @Slot()
    def markFoldersSeen(self) -> None:  # noqa: N802
        """The page showed the folders: a new one is not new any more."""
        self._backup.markFoldersSeen()

    # -- the songs being sent ------------------------------------------------------------------
    @Property(list, notify=changed)
    def sendingRows(self) -> list[dict[str, Any]]:  # noqa: N802
        """The songs waiting to be sent, the one on its way first (at most 50).

        Each row: ``name``, ``size``, ``sizeText``, ``state`` (``sending`` or ``waiting``),
        ``progress`` (0 to 1), ``percent`` and ``detail`` ("58 MB · 62 %" or "61 MB · waiting").
        """
        rows: list[dict[str, Any]] = []
        for row in self._engine.sending_rows(SENDING_SHOWN):
            size_text = format_size(row["size"]) if row["size"] else ""
            if row["state"] == "sending":
                percent = round(row["progress"] * 100)
                detail = f"{size_text} · {percent} %" if size_text else f"{percent} %"
            else:
                percent = 0
                detail = f"{size_text} · waiting" if size_text else "waiting"
            rows.append({**row, "sizeText": size_text, "percent": percent, "detail": detail})
        return rows

    @Property(int, notify=changed)
    def sendingCount(self) -> int:  # noqa: N802
        """The songs waiting to be sent, the one on its way included."""
        return self._engine.sending_totals()[0]

    @Property(str, notify=changed)
    def sendingText(self) -> str:  # noqa: N802
        """'3 songs left · 168 MB', or empty when nothing waits."""
        count, size = self._engine.sending_totals()
        if not count:
            return ""
        noun = "song" if count == 1 else "songs"
        text = f"{count:,} {noun} left"
        return f"{text} · {format_size(size)}" if size else text

    @Property(str, notify=changed)
    def lastSyncText(self) -> str:  # noqa: N802
        """'Last synced 2 min ago', or 'Not synced yet'."""
        last = last_sync(self._context)
        ago = ago_text(last, datetime.now(UTC)) if last else ""
        return f"Last synced {ago}" if ago else "Not synced yet"

    # -- playlists and likes ----------------------------------------------------------------------
    @Property(list, notify=changed)
    def playlistRows(self) -> list[dict[str, Any]]:  # noqa: N802
        """The playlists that sync, then the likes: ``name``, ``songs``, ``songsText``, ``kind``."""
        return self._playlist_rows()

    def _playlist_rows(self) -> list[dict[str, Any]]:
        synced = {
            str(row["local_playlist_id"])
            for row in self._store.connection().execute(
                "SELECT local_playlist_id FROM remote_playlists"
            )
        }
        rows: list[dict[str, Any]] = [
            {
                "name": info.name,
                "songs": info.entry_count,
                "songsText": _songs(info.entry_count),
                "kind": "playlist",
            }
            for info in self._context.playlists.list()
            if info.playlist_id in synced
        ]
        likes = self._store.connection().execute("SELECT COUNT(*) AS n FROM remote_likes_synced")
        liked = int(likes.fetchone()["n"])
        if liked or rows:
            rows.append(
                {"name": "Likes", "songs": liked, "songsText": _songs(liked), "kind": "likes"}
            )
        return rows

    @Property(str, notify=changed)
    def playlistsText(self) -> str:  # noqa: N802
        """'10 playlists and likes · 496 songs' for the fold's header."""
        rows = self._playlist_rows()
        playlists = sum(1 for row in rows if row["kind"] == "playlist")
        songs = sum(int(row["songs"]) for row in rows)
        noun = "playlist" if playlists == 1 else "playlists"
        return f"{playlists:,} {noun} and likes · {_songs(songs)}"

    @Property(str, notify=changed)
    def countsText(self) -> str:  # noqa: N802
        conn = self._store.connection()
        playlists = conn.execute("SELECT COUNT(*) AS n FROM remote_playlists").fetchone()
        likes = conn.execute("SELECT COUNT(*) AS n FROM remote_likes_synced").fetchone()
        return counts_text(int(playlists["n"]), int(likes["n"]))

    # -- changes and conflicts -------------------------------------------------------------
    @Property(list, notify=changed)
    def changeRows(self) -> list[dict[str, Any]]:  # noqa: N802
        """The queue rows of the activity (the problems first), without the state rows."""
        return [
            row for row in self._activity.model(CHANGES_ID).rows() if row["id"] not in NOT_CHANGES
        ]

    @Property(list, notify=changed)
    def conflictRows(self) -> list[dict[str, Any]]:  # noqa: N802
        """The open conflicts, the last row says how many more there are (Show all)."""
        return list(self._activity.model(CONFLICTS_ID).rows())

    # -- actions -------------------------------------------------------------------------
    @Slot()
    def openSetup(self) -> None:  # noqa: N802
        """Open the backup dialog: tick the library folders to back up."""
        self._context.open_dialog(BACKUP_DIALOG_ID, "")

    @Slot()
    def syncNow(self) -> None:  # noqa: N802
        """Send what changed and get the server changes: a quick pass, then a fetch."""
        if not self.canSync:
            return
        self._engine.fetch_now()

    @Slot()
    def applyPending(self) -> None:  # noqa: N802
        self._engine.apply_pending()

    @Slot()
    def retryFailed(self) -> None:  # noqa: N802
        self._engine.retry_failed()

    @Slot(str)
    def openConflict(self, row_id: str) -> None:  # noqa: N802
        """Open a conflict's tab, or the list of every conflict for the Show all row."""
        request = self._conflicts.run_waiting(row_id)
        if request is not None:
            self._context.open_tab(request.kind, request.ref)

    @Slot(str)
    def stopSyncing(self, path: str) -> None:  # noqa: N802
        """Untick a folder: only its mapping goes; its files and the server's copies stay."""
        self._backup.setTicked(path, False)


def _songs(count: int) -> str:
    return f"{count:,} song" if count == 1 else f"{count:,} songs"
