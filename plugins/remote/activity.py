"""The Remote activity: the tool window of the left dock (plan 143, E2a).

The window has a header and a body. The header has the cog (the plugin's Connection page) and
**Sync**: it only opens the Sync page (its own tab); the page has Sync now, which runs one pass of
the engine that sends and a fetch of the changes of the other devices (plan 145).
The body is the server folder tree (``explorer.ServerFolders``, a section of this activity).

The foot says where the backup stands: Not connected, Offline, or "Connected · Backup is off" (with
the header's "Set up…" button, which opens the backup dialog); with backup on, "Backup on" and a
line with the songs being sent and the last sync. The conflicts that wait come first.
The window badge is the open conflicts plus the blocked
operations.

The row models of the Changes, Conflicts, Backups and Activity log lists stay here, rebuilt by
``RemoteActivity.refresh`` from the plugin's own tables: the Sync page reads them (``model``,
``log_rows``). They are no sections of the window any more.

The counts are read by the core on ``refresh_ui``; the plugin asks for a refresh only when one of
those values changed.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from mtee.plugins.api import (
    Contribution,
    PaneAction,
    PluginActivity,
    PluginContext,
    PluginRowsModel,
)

from .backups import backup_rows
from .conflicts import MORE_ID, ConflictFeature
from .connection import OFFLINE_TEXT, conflicts_text
from .engine import CONNECTED, MANUAL, SyncEngine, SyncLink, last_sync, sync_mode
from .first_match import sync_is_set_up
from .push import BLOCKED, PENDING, failed_count
from .store import RemoteStore
from .tasks import submit
from .ui.backup_backend import BACKUP_DIALOG_ID

ACTIVITY_ID = "remote"
ACTIVITY_TITLE = "Remote"
ACTIVITY_ICON = "cloud"
CHANGES_ID = "changes"
CONFLICTS_ID = "conflicts"
BACKUPS_ID = "backups"
LOG_ID = "log"
RECENT_BACKUPS = 10
LOG_LINES = 100
BACKUP_MAX_AGE = timedelta(minutes=10)
QUEUE_STATES = ("pending", "running", "blocked", "failed")
PROBLEM_STATES = ("blocked", "failed")
WARNING_LEVELS = ("warning", "error")
VERBS = {"upload": "Upload", "replace": "Replace", "move": "Move"}
UP_TO_DATE = "Everything is up to date"
SHOWN_CHANGES = 50
MORE_CHANGES_ID = "more_changes"
SYNC_OFF_ID = "sync-off"
UP_TO_DATE_ID = "up_to_date"
# The Sync page: a tab of the plugin, opened by the window's Sync button and the Sync page's own.
SYNC_PAGE_KIND = "remote.sync"
SYNC_OFF_ROW = {
    "id": SYNC_OFF_ID,
    "name": "Sync is off. Set it up on the Sync page.",
}
SETTINGS_ACTION_ID = "settings"
SETTINGS_PAGE = "connection"
SYNC_ACTION_ID = "sync"
SYNC_LABEL = "Sync"
NOT_CONNECTED_TEXT = "Not connected"
WARNING_STATES = ("offline", "error")
SET_UP_ACTION_ID = "set_up"
SET_UP_LABEL = "Set up…"
BACKUP_OFF_TEXT = "Connected · Backup is off"
BACKUP_ON_TEXT = "Backup on"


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


class ActivityLink(SyncLink, Protocol):
    """The connection as the pane reads it: the engine's link, and the sentence of its state."""

    @property
    def state_text(self) -> str: ...


class RemoteActivity:
    """The rows of the Remote activity (its models and foot) and the actions of its header."""

    def __init__(
        self,
        context: PluginContext,
        store: RemoteStore,
        engine: SyncEngine,
        conflicts: ConflictFeature,
        link: ActivityLink,
    ) -> None:
        self._context = context
        self._store = store
        self._engine = engine
        self._conflicts = conflicts
        self._link = link
        self._models: dict[str, PluginRowsModel] = {
            CHANGES_ID: PluginRowsModel(),
            CONFLICTS_ID: PluginRowsModel(),
            BACKUPS_ID: PluginRowsModel(),
            LOG_ID: PluginRowsModel(),
        }
        self._foot = PluginRowsModel()
        self._backups: list[dict[str, Any]] = []
        self._backups_read_at: datetime | None = None
        self._reading_backups = False
        # The values the core showed on its last refresh; a change asks for a new one.
        self._shown: tuple[int, int, int, bool, bool, bool] | None = None

    def contributions(self) -> Sequence[Contribution]:
        """The window: its header actions and foot. Its body is the folder section (explorer)."""
        return [
            PluginActivity(
                ACTIVITY_ID,
                ACTIVITY_TITLE,
                ACTIVITY_ICON,
                actions=(
                    PaneAction(SETTINGS_ACTION_ID, "Settings", "settings", self._open_settings),
                    PaneAction(
                        SET_UP_ACTION_ID,
                        "Choose the folders to back up",
                        "cloud",
                        self._open_backup,
                        label=SET_UP_LABEL,
                        visible=self._offers_set_up,
                    ),
                    PaneAction(
                        SYNC_ACTION_ID,
                        "Sync",
                        "repeat",
                        self._on_sync,
                        label=SYNC_LABEL,
                    ),
                ),
                foot=self._foot,
                badge=self._attention,
            ),
        ]

    def model(self, section_id: str) -> PluginRowsModel:
        return self._models[section_id]

    @property
    def foot(self) -> PluginRowsModel:
        return self._foot

    def refresh(self) -> None:
        """Read the row models again; a backup list older than ten minutes is read again too."""
        conn = self._store.connection()
        self._models[CHANGES_ID].replace(self._change_rows())
        self._models[CONFLICTS_ID].replace(self._conflict_rows())
        self._models[BACKUPS_ID].replace(self._backup_rows())
        self._models[LOG_ID].replace(log_rows(conn))
        self._foot.replace(self._foot_rows())
        self._read_backups_if_due()
        # A move from pending to blocked keeps the queue count and changes the badge: compare all.
        state = (
            self._queued(),
            self._conflicts.open_count(),
            self._blocked(),
            self._is_manual(),
            self._has_failed(),
            self._offers_set_up(),
        )
        if state != self._shown:
            self._shown = state
            self._context.refresh_ui()

    def refresh_foot(self) -> None:
        """Say the foot again (the sends moved); the lists and the counts are left alone."""
        self._foot.replace(self._foot_rows())

    # -- counts and buttons (read by the core on refresh_ui) --------------------------------
    def _queued(self) -> int:
        """The operations to send and the blocked ones: the Changes count and part of the badge."""
        row = (
            self._store.connection()
            .execute(
                "SELECT COUNT(*) AS n FROM remote_queue WHERE state IN (?, ?)",
                (PENDING, BLOCKED),
            )
            .fetchone()
        )
        return int(row["n"])

    def _attention(self) -> int:
        """The activity badge: the open conflicts and the blocked operations."""
        return self._conflicts.open_count() + self._blocked()

    def _blocked(self) -> int:
        row = (
            self._store.connection()
            .execute("SELECT COUNT(*) AS n FROM remote_queue WHERE state = ?", (BLOCKED,))
            .fetchone()
        )
        return int(row["n"])

    def _has_failed(self) -> bool:
        return failed_count(self._store) > 0

    def _is_manual(self) -> bool:
        return sync_mode(self._context) == MANUAL

    def _backup_on(self) -> bool:
        return bool(self._store.mappings())

    def _offers_set_up(self) -> bool:
        """The header's Set up… button: connected, and no library folder is backed up yet."""
        return self._link.state == CONNECTED and not self._backup_on()

    def _open_backup(self) -> None:
        """Set up…: the backup dialog, where the library folders are ticked."""
        self._context.open_dialog(BACKUP_DIALOG_ID, "")

    def _open_settings(self) -> None:
        """The cog: the plugin's Connection page."""
        self._context.open_plugin_page(SETTINGS_PAGE)

    def _on_sync(self) -> None:
        """The Sync button of the window: it only opens the Sync page (plan 145).

        The page has Sync now, which sends what changed and brings the server's changes.
        """
        self._context.open_tab(SYNC_PAGE_KIND, "")

    def set_backups(self, raw: Sequence[dict[str, Any]]) -> None:
        """Keep the server's backup list (newest first, as the server sends it) and show it."""
        self._backups = [dict(item) for item in raw]
        self._backups_read_at = datetime.now(UTC)
        self._models[BACKUPS_ID].replace(self._backup_rows())

    # -- rows ------------------------------------------------------------------------------
    def _change_rows(self) -> list[dict[str, Any]]:
        """The problems first, then the oldest operations: ``SHOWN_CHANGES`` rows at most.

        A first sync can queue thousands of uploads; each row is an item the core draws, and its
        title is read from the library on the graphical thread. The rest are counted in one row.
        """
        conn = self._store.connection()
        placeholders = ", ".join("?" for _ in QUEUE_STATES)
        found = conn.execute(
            "SELECT op_id, kind, track_id, state FROM remote_queue"
            f" WHERE state IN ({placeholders})"
            " ORDER BY state IN ('blocked', 'failed') DESC, rowid LIMIT ?",
            (*QUEUE_STATES, SHOWN_CHANGES),
        ).fetchall()
        if not found:
            if not sync_is_set_up(self._context):
                return [dict(SYNC_OFF_ROW)]
            return [{"id": UP_TO_DATE_ID, "name": UP_TO_DATE, "icon": "check", "tone": "secondary"}]
        total = int(
            conn.execute(
                f"SELECT COUNT(*) AS n FROM remote_queue WHERE state IN ({placeholders})",
                QUEUE_STATES,
            ).fetchone()["n"]
        )
        titles = self._titles([row["track_id"] for row in found if row["track_id"]])
        rows: list[dict[str, Any]] = []
        for row in found:
            verb = VERBS.get(str(row["kind"]), "Send")
            title = titles.get(str(row["track_id"])) or "a track"
            entry: dict[str, Any] = {"id": str(row["op_id"]), "name": f"{verb} {title}"}
            if row["state"] in PROBLEM_STATES:
                entry.update(tone="warning", icon="alert", count=str(row["state"]))
            rows.append(entry)
        if total > len(found):
            rows.append({"id": MORE_CHANGES_ID, "name": f"{total - len(found):,} more changes"})
        return rows

    def _foot_rows(self) -> list[dict[str, Any]]:
        """What the foot says (plan 145): the state of the connection and of the backup.

        Not connected and Offline stand alone. Connected, the conflicts that wait come first, then
        "Connected · Backup is off", or "Backup on" with the songs being sent and the last sync.
        The lines stay short: the dock is 220 px wide at least.
        """
        state = self._link.state
        if state == "disconnected":
            return [{"text": NOT_CONNECTED_TEXT, "tone": "muted"}]
        if state in WARNING_STATES:
            return [{"text": OFFLINE_TEXT, "tone": "warning"}]
        rows: list[dict[str, Any]] = []
        conflicts = self._conflicts.open_count()
        if conflicts:
            rows.append({"text": conflicts_text(conflicts), "tone": "warning"})
        if not self._backup_on():
            rows.append({"text": BACKUP_OFF_TEXT, "tone": "muted"})
            return rows
        rows.append({"text": BACKUP_ON_TEXT, "tone": "secondary"})
        rows.append({"text": self._backup_line(), "tone": "muted"})
        return rows

    def _backup_line(self) -> str:
        """'Sending 3 songs · last sync 2 min ago', or 'Up to date · last sync …'."""
        songs, _size = self._engine.sending_totals()
        lead = f"Sending {songs:,} song{'' if songs == 1 else 's'}" if songs else "Up to date"
        last = last_sync(self._context)
        ago = ago_text(last, datetime.now(UTC)) if last else ""
        return f"{lead} · last sync {ago}" if ago else lead

    def _titles(self, track_ids: Sequence[str]) -> dict[str, str]:
        ids = list(dict.fromkeys(track_ids))
        if not ids:
            return {}
        return {
            track.track_id: track.title
            for track in self._context.library.tracks(ids)
            if track.title
        }

    def _conflict_rows(self) -> list[dict[str, Any]]:
        """The open conflicts, read from the conflicts' own rows (title and reason)."""
        rows: list[dict[str, Any]] = []
        for row in self._conflicts.model.rows():
            if row["id"] == MORE_ID:
                # Opens the list of every conflict (the section's activate is run_waiting).
                rows.append({"id": MORE_ID, "name": f"{row['title']}…", "icon": "list"})
                continue
            rows.append(
                {
                    "id": row["id"],
                    "name": f"{row['title']}: {row['subtitle']}",
                    "icon": "alert",
                    "tone": "warning",
                }
            )
        return rows

    def _backup_rows(self) -> list[dict[str, Any]]:
        return [
            {"id": row["backupId"], "name": f"{row['when']} · {row['kind']}", "count": row["size"]}
            for row in backup_rows(self._backups[:RECENT_BACKUPS], {})
        ]

    # -- backups ---------------------------------------------------------------------------
    def _read_backups_if_due(self) -> None:
        """Read the server's backup list in a job, when connected and the last read is old."""
        if self._reading_backups or self._link.state != CONNECTED:
            return
        if (
            self._backups_read_at is not None
            and datetime.now(UTC) - self._backups_read_at < BACKUP_MAX_AGE
        ):
            return
        client = self._link.client()
        if client is None:
            return
        self._reading_backups = True
        submit(
            self._context,
            "Reading the backups",
            lambda _job: client.backups(),
            self._on_backups,
            visible=False,
        )

    def _on_backups(self, result: list[dict[str, Any]] | None, error: BaseException | None) -> None:
        self._reading_backups = False
        # A failed read also waits ten minutes: the server is not asked every minute.
        self._backups_read_at = datetime.now(UTC)
        if error is not None:
            self._context.log.warning("Reading the backups failed: %s", error)
            return
        self.set_backups(result or [])


def log_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The activity log, newest first, ``LOG_LINES`` at most; a warning or an error is a warning.

    The log is kept for the record; no screen of the desktop shows it.
    """
    found = conn.execute(
        "SELECT log_id, at_utc, level, text FROM remote_log ORDER BY log_id DESC LIMIT ?",
        (LOG_LINES,),
    ).fetchall()
    rows: list[dict[str, Any]] = []
    for row in found:
        entry: dict[str, Any] = {
            "id": str(row["log_id"]),
            "name": str(row["text"]),
            "count": _clock(str(row["at_utc"])),
        }
        if row["level"] in WARNING_LEVELS:
            entry.update(tone="warning", icon="alert")
        rows.append(entry)
    return rows


def _clock(text: str) -> str:
    """The local time of a stored UTC time, as ``HH:MM``; empty when it cannot be read."""
    try:
        return datetime.fromisoformat(text).astimezone().strftime("%H:%M")
    except ValueError:
        return ""
