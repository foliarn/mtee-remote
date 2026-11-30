"""The Remote activity: the tool window of the left dock (plan 143, E2a).

The window has a header and a body. The header has the cog (the plugin's Connection page) and
**Sync**: it opens the Sync page (its own tab), and when this computer is connected and sync is set
up, it also runs one pass of the engine that sends and a fetch of the changes of the other devices.
The body is the server folder tree (``explorer.ServerFolders``, a section of this activity).

The foot is one line, and only when something needs it: Not connected, Offline, the first match
running, the conflicts that wait, or a send in progress with the uploads left.
Connected and idle, the foot is empty. The window badge is the open conflicts plus the blocked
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
from .engine import CONNECTED, MANUAL, SyncEngine, SyncLink, sync_mode
from .first_match import FirstMatchController, sync_is_set_up
from .push import BLOCKED, PENDING, failed_count
from .store import RemoteStore
from .suggest import Suggestion, strong, suggest_mappings
from .tasks import submit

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
# The row that suggests a watched folder for the server's music (plan 141, idea 2).
SUGGEST_ID = "suggest"
SETTINGS_ACTION_ID = "settings"
SETTINGS_PAGE = "connection"
SYNC_ACTION_ID = "sync"
SYNC_LABEL = "Sync"
NOT_CONNECTED_TEXT = "Not connected"
WARNING_STATES = ("offline", "error")
FIRST_SYNC_TEXT = "First sync · comparing"
SYNCING_TEXT = "Syncing · {count:,} left"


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
        first_match: FirstMatchController | None = None,
    ) -> None:
        self._context = context
        self._store = store
        self._engine = engine
        self._conflicts = conflicts
        self._link = link
        self._first_match = first_match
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
        self._shown: tuple[int, int, int, bool, bool] | None = None
        # The folder suggestions, read in a job while sync is off; keyed by the server's song count.
        self._suggestions: list[Suggestion] = []
        self._suggest_key: int | None = None
        self._suggesting = False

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
        self._read_suggestions_if_due()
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
        )
        if state != self._shown:
            self._shown = state
            self._context.refresh_ui()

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

    def _open_settings(self) -> None:
        """The cog: the plugin's Connection page."""
        self._context.open_plugin_page(SETTINGS_PAGE)

    def _on_sync(self) -> None:
        """The Sync button: open the Sync page, then sync when this computer can.

        The page says what is missing (Offline, Not connected, Set up sync), so nothing is announced
        here. Connected and set up, ``fetch_now`` sends what changed (a quick pass) and brings the
        server's changes.
        """
        self._context.open_tab(SYNC_PAGE_KIND, "")
        if self._link.state != CONNECTED or not sync_is_set_up(self._context):
            return
        self._engine.fetch_now()

    def _server_count(self) -> int:
        row = self._store.connection().execute("SELECT COUNT(*) AS n FROM remote_server_items")
        return int(row.fetchone()["n"])

    def _read_suggestions_if_due(self) -> None:
        """Read the folder suggestions in a job while sync is off, once the server's songs changed.

        ``refresh`` runs on the graphical thread, so the scan of the watched folders never runs
        there: the job reads, and its callback refreshes the rows.
        """
        if sync_is_set_up(self._context):
            self._suggestions = []
            return
        key = self._server_count()
        if self._suggesting or key == self._suggest_key:
            return
        self._suggesting = True
        self._suggest_key = key
        context = self._context
        store = self._store
        submit(
            context,
            "Looking for the server's folders",
            lambda _job: suggest_mappings(context, store),
            self._on_suggested,
            visible=False,
        )

    def _on_suggested(self, result: list[Suggestion] | None, error: BaseException | None) -> None:
        self._suggesting = False
        if error is not None or result is None:
            return
        self._suggestions = result
        self.refresh()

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
                # A strong suggestion comes first: one row, before the sync-off sentence.
                waiting: list[dict[str, Any]] = []
                for suggestion in strong(self._suggestions)[:1]:
                    waiting.append(
                        {
                            "id": SUGGEST_ID,
                            "name": f"{suggestion.local_name} looks like the server's music"
                            " · Set up sync",
                        }
                    )
                waiting.append(dict(SYNC_OFF_ROW))
                return waiting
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
        """The one line the window says when something needs it; no line when idle and connected.

        The first that applies wins: Not connected, Offline (or an error), the conflicts that wait,
        the first match running, then a send in progress with the uploads left. The line stays
        short: the dock is 220 px wide at least.
        """
        state = self._link.state
        if state == "disconnected":
            return [{"text": NOT_CONNECTED_TEXT, "tone": "muted"}]
        if state in WARNING_STATES:
            return [{"text": OFFLINE_TEXT, "tone": "warning"}]
        conflicts = self._conflicts.open_count()
        if conflicts:
            return [{"text": conflicts_text(conflicts), "tone": "warning"}]
        if self._first_match is not None and self._first_match.running:
            return [{"text": FIRST_SYNC_TEXT, "tone": "muted"}]
        # The engine is sending the queue now: the uploads that wait are counted here.
        waiting = self._engine.pending
        if self._engine.busy and waiting > 0:
            return [{"text": SYNCING_TEXT.format(count=waiting), "tone": "secondary"}]
        return []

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
