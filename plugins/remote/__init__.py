"""The remote plugin: the connection to MTEE Remote (plans 126.1 to 126.4, and 145).

The factory builds the connection, its plugin page with four tabs, the Sync page, the Remote
window and the backup backend, and checks a saved connection in a job. Streaming works as soon as
the person connects: the server's songs are listed from the connection. Backup is off until the
person ticks library folders (``folders``): each goes to its own collection under ``music``, and the
push runs from the computer to the server; the fetch (on Sync now, or the Auto pull loop) brings the
changes of the other devices in. Server-only tracks are track sources, played streamed or from the
cache, and downloaded on request (``remote_only``). The delete choices and the track menu actions
(Free up space, Download to this PC) are in ``offload`` (plans 126.5, 141 and 145).
Nothing else runs until the plugin is switched on and MTEE restarts.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path

from mtee.plugins.api import (
    CapabilityUnavailableError,
    Contribution,
    LibraryScanned,
    PluginContext,
    PluginDialog,
    PluginService,
    SettingsPage,
    StartupTask,
    StatusItem,
    TabKind,
    TrackAvailability,
    TrackSource,
    WaitingItems,
)

from .account import AvatarSync, watch_profile
from .activity import SYNC_PAGE_KIND, RemoteActivity
from .availability import AvailabilityAnswers, availability_column, availability_status
from .catalog import CatalogReader
from .cloud_status import SendingProgress
from .conflicts import LIST_TAB_KIND, TAB_KIND, ConflictFeature
from .connection import ConnectionManager
from .covers import CoverStore
from .engine import CONNECTED, SyncEngine
from .explorer import ServerFolders
from .offload import OffloadService
from .records import watch_likes
from .sources import ServerTracks
from .store import RemoteStore
from .ui.backup_backend import BACKUP_DIALOG_ID, BackupBackend
from .ui.conflict_backend import ConflictBackend
from .ui.conflict_list_backend import ConflictListBackend
from .ui.settings_backend import SettingsBackend
from .ui.sync_page_backend import SyncPageBackend

STATUS_ID = "cloud"
STATUS_ICON = "cloud"
HERE = Path(__file__).parent
BACKUP_QML = HERE / "ui" / "backup.qml"
CONFLICT_QML = HERE / "ui" / "conflict.qml"
CONFLICT_LIST_QML = HERE / "ui" / "conflict_list.qml"
SYNC_PAGE_QML = HERE / "ui" / "sync_page.qml"


class RemoteService:
    """What the factory returns: the contributions, and the release of the connection."""

    def __init__(self, context: PluginContext) -> None:
        # The answers of the availability are reused until the plugin says they changed: every
        # part of the plugin gets the context whose availability_changed forgets them first.
        self._answers = AvailabilityAnswers()
        context = dataclasses.replace(
            context, availability_changed=self._answers.wrap(context.availability_changed)
        )
        self._context = context
        self._connection = ConnectionManager(context)
        self._engine = SyncEngine(context, self._connection)
        self._backend = SettingsBackend(context, self._connection, self._engine)
        self._connection.stateChanged.connect(self._engine.on_state)
        store = RemoteStore(context)
        # The covers on disk and their downloads in progress, shared by the rows and the prefetch.
        covers = CoverStore(context.data_dir)
        # The server's catalog (plan 140): read at each connection, forgotten at a sign-out.
        self._catalog = CatalogReader(context, store, self._connection, covers)
        self._connection.stateChanged.connect(self._catalog.on_state)
        self._connection.signedOut.connect(self._catalog.forget)
        self._server_tracks = ServerTracks(context, store, self._connection, covers)
        offload = OffloadService(context, store, self._connection)
        # The backup by library folder (plan 145): the dialog offered after connecting and the Sync
        # page's folders, tidy and server-only songs. The dialog is declared with this backend.
        self._backup = BackupBackend(
            context, self._connection, self._engine, offload.start_download
        )
        # The conflicts (plan 126.6): the bell group, their tab, and the status item's count.
        self._conflicts = ConflictFeature(
            context,
            store,
            self._connection,
            lambda: self._connection.device_name,
            self._connection.refresh_status,
        )
        self._connection.set_open_conflicts(self._conflicts.open_count)
        # A setting that travels, changed by the person or another plugin, is sent on the next pass.
        self._unsubscribe_settings = _watch_synced_settings(context, self._engine)
        # Liked tracks sync like playlists: a like change asks for a pass (plan 143, likes).
        self._unsubscribe_likes = watch_likes(context, self._engine.request_pass)
        # The avatar travels (plan 143 G): checked after each pass, and a change of the profile asks
        # for a pass. The fetch checks the server's avatar (see fetch.py).
        self._avatar = AvatarSync(context, self._connection)
        self._engine.changed.connect(self._avatar.request)
        self._unsubscribe_profile = watch_profile(context, self._engine.request_pass)
        self._conflict_backend = ConflictBackend(self._conflicts)
        self._conflict_list_backend = ConflictListBackend(context, self._conflicts)
        self._engine.changed.connect(self._conflicts.refresh)
        # The Remote window and its folder tree (plan 143): read again after each pass, fetch
        # and resolution. A conflict change is read on the next turn, once the conflicts have rows.
        self._activity = RemoteActivity(
            context,
            store,
            self._engine,
            self._conflicts,
            self._connection,
        )
        self._folders = ServerFolders(context, store)
        # The Sync page (plan 143, E2b): its status, folders, changes and conflicts, read from the
        # activity's models and the engine. Created after the activity: it follows the same signals.
        self._sync_page = SyncPageBackend(
            context, self._connection, self._engine, self._activity, self._conflicts, self._backup
        )
        self._engine.changed.connect(self._activity.refresh)
        self._engine.changed.connect(self._folders.refresh)
        self._catalog.add_listener(self._folders.refresh)
        self._catalog.add_listener(self._activity.refresh)
        self._conflicts.changed.connect(
            lambda _conflict_id: context.run_on_gui(self._activity.refresh)
        )
        self._connection.stateChanged.connect(lambda _state: self._activity.refresh())
        self._contributions: list[Contribution] = [
            SettingsPage(
                "connection",
                "Connection",
                HERE / "ui" / "settings_connection.qml",
                backend=self._backend,
            ),
            SettingsPage(
                "playback", "Playback", HERE / "ui" / "settings_playback.qml", backend=self._backend
            ),
            SettingsPage("sync", "Sync", HERE / "ui" / "settings_sync.qml", backend=self._backend),
            SettingsPage(
                "backups", "Backups", HERE / "ui" / "settings_backups.qml", backend=self._backend
            ),
            PluginDialog(BACKUP_DIALOG_ID, BACKUP_QML, backend=self._backup, width=540),
            StatusItem(STATUS_ID, icon=STATUS_ICON),
            LibraryScanned(self._on_library_scanned),
            # The housekeeping of the tables at start; the engine repeats it once a day.
            StartupTask(
                "maintenance", lambda _job: context.run_on_gui(self._engine.maintain_if_due)
            ),
            TrackSource(
                open=self._server_tracks.open,
                cover=self._server_tracks.cover,
                open_seekable=self._server_tracks.open_seekable,
                write_tags=self._server_tracks.write_tags,
                rename=self._server_tracks.rename,
            ),
            TrackAvailability(status=availability_status(context, store, self._answers)),
            availability_column(context, store, self._answers),
            offload.delete_choices(),
            *offload.track_actions(),
            WaitingItems(
                "conflicts",
                "Remote conflicts",
                self._conflicts.model,
                run=self._conflicts.run_waiting,
                dismiss=self._conflicts.dismiss_waiting,
            ),
            TabKind(
                TAB_KIND,
                title_fn=self._conflicts.tab_title,
                content=CONFLICT_QML,
                backend=self._conflict_backend,
                icon="alert",
            ),
            # Every conflict that waits: the bell and the Remote window open it past the 50th.
            TabKind(
                LIST_TAB_KIND,
                title_fn=lambda _ref: "Remote conflicts",
                content=CONFLICT_LIST_QML,
                backend=self._conflict_list_backend,
                icon="alert",
            ),
            TabKind(
                SYNC_PAGE_KIND,
                title_fn=lambda _ref: "Sync",
                content=SYNC_PAGE_QML,
                backend=self._sync_page,
                icon="repeat",
            ),
            *self._activity.contributions(),
            *self._folders.contributions(),
        ]
        # The cloud icon of the title bar follows the sends; the backup is offered once per run,
        # right after the person connects without any folder ticked (plan 145).
        self._connection.set_sending(SendingProgress(self._engine).current)
        self._offered = False
        self._engine.sending_changed.connect(self._connection.refresh_status)
        self._engine.sending_changed.connect(self._activity.refresh_foot)
        self._connection.stateChanged.connect(self._on_state)
        self._conflicts.refresh()
        self._activity.refresh()
        self._folders.refresh()
        self._connection.start()

    def _on_state(self, state: str) -> None:
        """Connected: the backup is offered once per run when it never was."""
        if state == CONNECTED and not self._offered and self._backup.shouldOffer:
            self._offered = True
            self._context.open_dialog(BACKUP_DIALOG_ID, "")

    def _on_library_scanned(self, root: Path) -> None:
        self._engine.on_library_scanned(root)
        self._conflicts.refresh()

    def contributions(self) -> list[Contribution]:
        return list(self._contributions)

    def unload(self) -> None:
        if self._unsubscribe_settings is not None:
            self._unsubscribe_settings()
        if self._unsubscribe_likes is not None:
            self._unsubscribe_likes()
        if self._unsubscribe_profile is not None:
            self._unsubscribe_profile()
        self._avatar.shutdown()
        self._engine.shutdown()
        self._catalog.shutdown()
        self._connection.shutdown()


def _watch_synced_settings(context: PluginContext, engine: SyncEngine) -> Callable[[], None] | None:
    """Ask for a pass when a synced setting changes (plan 126.7); None when the core has none."""
    try:
        return context.synced_settings.subscribe(lambda keys: engine.request_pass())
    except CapabilityUnavailableError:
        return None


def create(context: PluginContext) -> PluginService:
    return RemoteService(context)
