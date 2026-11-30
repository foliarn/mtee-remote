"""What the Sync page reads and calls (plan 143, E2b): a ``QObject`` over the sync engine.

The page is the plugin's tab ``remote.sync``: the status of the sync, the folders that sync (Edit
and Stop syncing), what syncs (the playlists and the likes), the changes waiting and the conflicts.
The rows of the changes and the conflicts are the models of ``activity.RemoteActivity``, read here
without a second query. Stop syncing removes a folder link in a job. QML names are camel case, as
Qt requires (``# noqa: N802``). Graphical thread only, except the job.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from mtee.plugins.api import PluginContext

from ..activity import (
    CHANGES_ID,
    CONFLICTS_ID,
    SYNC_OFF_ID,
    UP_TO_DATE_ID,
    RemoteActivity,
)
from ..conflicts import ConflictFeature
from ..direction import BOTH, sync_direction
from ..engine import CONNECTED, MANUAL, SyncEngine, last_sync, sync_mode
from ..first_match import sync_is_set_up
from ..push import failed_count
from ..store import FolderMapping, RemoteStore
from ..tasks import submit
from .sync_setup_backend import SETUP_DIALOG_ID, server_root_names

UNNAMED_SERVER = "a server folder"
BOTH_TEXT = "Both ways"
SERVER_ONLY_TEXT = "Server → this computer"
# The rows of the changes list that say a state, not a change. The folder suggestion stays: it is
# the one call to set sync up that the page shows while sync is off.
NOT_CHANGES = (SYNC_OFF_ID, UP_TO_DATE_ID)


def ago_text(value: str, now: datetime) -> str:
    """'5 min ago' for a stored UTC time; empty when the time cannot be read."""
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return ""
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    seconds = max(0.0, (now - when).total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    days = int(seconds // 86400)
    if days < 30:
        return "1 day ago" if days == 1 else f"{days} days ago"
    return f"on {when:%Y-%m-%d}"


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
        return "Sync is off"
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


def _server_text(root_names: dict[str, str], mapping: FolderMapping) -> str:
    name = root_names.get(mapping.server_root_id, UNNAMED_SERVER)
    return f"{name}/{mapping.server_subpath}" if mapping.server_subpath else name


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
    ) -> None:
        super().__init__()
        self._context = context
        self._connection = connection
        self._engine = engine
        self._activity = activity
        self._conflicts = conflicts
        self._store = RemoteStore(context)
        engine.changed.connect(self.changed.emit)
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
        """Sync now: connected, set up, and nothing running."""
        return self._is_connected() and self._set_up() and not self._is_busy()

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

    # -- folders, playlists and likes ------------------------------------------------------
    @Property(list, notify=changed)
    def folderRows(self) -> list[dict[str, Any]]:  # noqa: N802
        """One row per folder that syncs: this folder, its server folder, the direction."""
        names = server_root_names(self._context)
        direction = BOTH_TEXT if sync_direction(self._context) == BOTH else SERVER_ONLY_TEXT
        return [
            {
                "path": mapping.local_root_path,
                "name": Path(mapping.local_root_path).name,
                "localText": str(mapping.local_folder),
                "serverText": _server_text(names, mapping),
                "direction": direction,
            }
            for mapping in self._store.mappings()
        ]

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
        """Set up sync, add a folder or edit one: the setup dialog, pre-filled with the links."""
        self._context.open_dialog(SETUP_DIALOG_ID, "")

    @Slot()
    def syncNow(self) -> None:  # noqa: N802
        """Send what changed and get the server's changes: the same as the window's Sync button."""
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
        """Remove the link of a folder; its files stay here and on the server (asked first)."""
        store = self._store
        submit(
            self._context,
            "Stopping the sync of a folder",
            lambda _job: store.remove_mapping(path),
            self._on_stopped,
            visible=False,
        )

    def _on_stopped(self, _result: None, error: BaseException | None) -> None:
        if error is not None:
            self._context.notify(str(error) or type(error).__name__)
        # The window, the settings and this page read the links again (the engine's change).
        self._engine.changed.emit()
