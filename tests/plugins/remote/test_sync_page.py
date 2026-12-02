"""The Sync page of MTEE Remote (plan 143, E2b): its status, folders, counts, changes and conflicts.

The engine is the stand-in of the activity tests (the real engine runs passes, and is tested with
the sync). The links, the conflicts and the plugin's tables are the real ones over a temporary
database; the library is the fake of the remote tests. Jobs run inline where the page writes.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QObject, Signal
from tests.plugins.remote.helpers import FakeLibrary, make_context, track
from tests.plugins.remote.test_activity import FakeEngine

from mtee.plugins.api import PluginContext, TabRequest
from mtee.plugins.remote.activity import (  # pyright: ignore[reportMissingImports]
    CHANGES_ID,
    CONFLICTS_ID,
    SYNC_PAGE_KIND,
    RemoteActivity,
)
from mtee.plugins.remote.catalog import ROOTS_KEY  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.conflicts import (  # pyright: ignore[reportMissingImports]
    MORE_ID,
    TAB_KIND,
    ConflictFeature,
)
from mtee.plugins.remote.engine import (  # pyright: ignore[reportMissingImports]
    LAST_SYNC_KEY,
    MANUAL,
    SyncEngine,
    last_sync,
    set_sync_mode,
)
from mtee.plugins.remote.first_match import DONE_SETTING  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    CONFLICT_OPEN,
    FolderMapping,
    RemoteStore,
    enqueue,
    insert_conflict,
)
from mtee.plugins.remote.ui.backup_backend import (  # pyright: ignore[reportMissingImports]
    BACKUP_DIALOG_ID,
    BackupBackend,
)
from mtee.plugins.remote.ui.sync_page_backend import (  # pyright: ignore[reportMissingImports]
    SyncPageBackend,
    ago_text,
    counts_text,
    status_text,
)

NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)


class PageLink(QObject):
    """The connection as the page and the activity read it: a state, and its two signals."""

    changed = Signal()
    stateChanged = Signal(str)  # noqa: N815

    def __init__(self) -> None:
        super().__init__()
        self.state = "connected"
        self.state_text = "Connected."

    def client(self) -> None:
        return None

    def refresh_status(self) -> None:
        return None


@dataclass
class Page:
    context: PluginContext
    store: RemoteStore
    engine: FakeEngine
    link: PageLink
    conflicts: ConflictFeature
    activity: RemoteActivity
    backend: SyncPageBackend
    tabs: list[tuple[str, str]]
    dialogs: list[str]
    notices: list[str]
    music: Path


@pytest.fixture
def page(tmp_path: Path) -> Page:
    music = tmp_path / "music"
    (music / "baile").mkdir(parents=True)
    library = FakeLibrary(
        [music],
        [track("t1", music / "a.flac"), track("t2", music / "b.flac")],
    )
    tabs: list[tuple[str, str]] = []
    dialogs: list[str] = []
    notices: list[str] = []
    context = dataclasses.replace(
        make_context(tmp_path, library),
        open_tab=lambda kind, ref="": tabs.append((kind, ref)),
        open_dialog=lambda dialog, ref="": dialogs.append(dialog),
        notify=notices.append,
    )
    store = RemoteStore(context)
    engine = FakeEngine()
    engine.fetching = False  # pyright: ignore[reportAttributeAccessIssue]
    link = PageLink()
    conflicts = ConflictFeature(context, store, link, lambda: "Studio", lambda: None)
    activity = RemoteActivity(context, store, engine, conflicts, link)
    backup = BackupBackend(context, link, engine, lambda ids: None)
    backend = SyncPageBackend(context, link, engine, activity, conflicts, backup)

    return Page(
        context, store, engine, link, conflicts, activity, backend, tabs, dialogs, notices, music
    )


def _set_up(page: Page) -> None:
    page.context.settings.set(DONE_SETTING, "true")


# -- the status line ----------------------------------------------------------------------
def test_the_status_says_sync_is_off_until_it_is_set_up() -> None:
    assert (
        status_text(
            set_up=False, state="connected", busy=False, fetching=False, pending=0, last="", now=NOW
        )
        == "Backup is off"
    )


@pytest.mark.parametrize(
    ("kwargs", "text"),
    [
        ({"state": "disconnected"}, "Not connected"),
        ({"state": "offline"}, "Offline"),
        ({"state": "error"}, "Offline"),
        ({"state": "connecting"}, "Connecting…"),
        ({"busy": True, "pending": 3}, "Syncing · 3 left"),
        ({"busy": True, "pending": 0}, "Syncing…"),
        ({"fetching": True}, "Fetching changes…"),
        ({}, "Not synced yet"),
    ],
)
def test_the_status_names_the_state_of_a_set_up_sync(kwargs: dict[str, Any], text: str) -> None:
    values: dict[str, Any] = {
        "set_up": True,
        "state": "connected",
        "busy": False,
        "fetching": False,
        "pending": 0,
        "last": "",
        "now": NOW,
    }
    values.update(kwargs)
    assert status_text(**values) == text


def test_the_status_says_when_the_last_sync_finished() -> None:
    five = (NOW - timedelta(minutes=5)).isoformat()
    assert (
        status_text(
            set_up=True,
            state="connected",
            busy=False,
            fetching=False,
            pending=0,
            last=five,
            now=NOW,
        )
        == "Last synced 5 min ago"
    )


def test_ago_text_reads_each_age() -> None:
    assert ago_text((NOW - timedelta(seconds=30)).isoformat(), NOW) == "just now"
    assert ago_text((NOW - timedelta(minutes=5)).isoformat(), NOW) == "5 min ago"
    assert ago_text((NOW - timedelta(hours=3)).isoformat(), NOW) == "3 h ago"
    assert ago_text((NOW - timedelta(days=1)).isoformat(), NOW) == "1 day ago"
    assert ago_text((NOW - timedelta(days=4)).isoformat(), NOW) == "4 days ago"
    assert ago_text((NOW - timedelta(days=90)).isoformat(), NOW) == "on 2026-08-14"
    assert ago_text("not a time", NOW) == ""


def test_the_page_reads_the_status_of_the_settings_and_the_engine(page: Page) -> None:
    assert page.backend.statusText == "Backup is off"
    _set_up(page)
    page.context.settings.set(LAST_SYNC_KEY, datetime.now(UTC).isoformat())
    assert page.backend.statusText == "Last synced just now"
    assert page.backend.canSync is True
    page.link.state = "offline"
    assert page.backend.statusText == "Offline"
    assert page.backend.canSync is False


def test_a_finished_fetch_stores_the_time_of_the_last_sync(page: Page, qapp: object) -> None:
    engine = SyncEngine(page.context, page.link)
    try:
        assert last_sync(page.context) == ""
        engine._on_fetched(None, RuntimeError("the server is down"))
        assert last_sync(page.context) == "", "a fetch that failed is not a sync"
        engine._on_fetched(None, None)
        stored = datetime.fromisoformat(last_sync(page.context))
        assert datetime.now(UTC) - stored < timedelta(minutes=1)
    finally:
        engine.shutdown()


# -- folders -----------------------------------------------------------------------------
def test_every_library_folder_is_a_row_ticked_or_not(page: Page) -> None:
    page.context.settings.set_json(ROOTS_KEY, {"roots": {"root-1": "music"}})
    page.store.save_mapping(FolderMapping(str(page.music), "root-1", "music", ""))

    (row,) = page.backend.folderRows
    assert row["path"] == str(page.music)
    assert (row["collection"], row["serverPath"], row["ticked"]) == ("music", "music/music", True)
    assert row["status"] == "Up to date"
    assert page.backend.backupOn is True


def test_a_folder_that_is_not_ticked_says_so(page: Page) -> None:
    (row,) = page.backend.folderRows
    assert (row["ticked"], row["status"], row["isNew"]) == (False, "Not backed up", False)
    assert page.backend.backupOn is False


def test_stop_syncing_unticks_the_folder_and_tells_the_views(page: Page) -> None:
    page.store.save_mapping(FolderMapping(str(page.music), "root-1", "music", ""))
    told: list[str] = []
    page.engine.changed.connect(lambda: told.append("engine"))
    page.backend.changed.connect(lambda: told.append("page"))

    page.backend.stopSyncing(str(page.music))

    assert page.store.mappings() == []
    assert page.backend.folderRows[0]["ticked"] is False
    assert "engine" in told
    assert "page" in told
    assert page.notices == []


def test_set_up_opens_the_backup_dialog(page: Page) -> None:
    page.backend.openSetup()
    assert page.dialogs == [BACKUP_DIALOG_ID]


def test_the_sending_rows_say_which_song_is_on_its_way(page: Page) -> None:
    page.engine.sending = [
        {
            "opId": "a",
            "name": "MPH - Barrington.flac",
            "size": 58_000_000,
            "state": "sending",
            "progress": 0.62,
        },
        {
            "opId": "b",
            "name": "voltage - Trippin.flac",
            "size": 49_000_000,
            "state": "waiting",
            "progress": 0.0,
        },
    ]

    first, second = page.backend.sendingRows

    assert (first["percent"], first["detail"]) == (62, "55 MB · 62 %")
    assert second["detail"] == "47 MB · waiting"
    assert page.backend.sendingCount == 2
    assert page.backend.sendingText == "2 songs left · 102 MB"


def test_the_last_sync_text_reads_the_stored_time(page: Page) -> None:
    assert page.backend.lastSyncText == "Not synced yet"
    page.context.settings.set(LAST_SYNC_KEY, datetime.now(UTC).isoformat())
    assert page.backend.lastSyncText == "Last synced just now"


# -- what syncs ----------------------------------------------------------------------------
def test_the_counts_come_from_the_playlist_and_like_tables(page: Page) -> None:
    assert page.backend.countsText == "0 playlists synced · 0 likes synced"
    with page.store.transaction() as conn:
        for index in range(2):
            conn.execute(
                "INSERT INTO remote_playlists (local_playlist_id, server_playlist_id,"
                " synced_local_revision, synced_server_revision, synced_at_utc)"
                " VALUES (?, ?, 1, 1, '2026-11-12T10:00:00+00:00')",
                (f"local-{index}", f"server-{index}"),
            )
        conn.execute("INSERT INTO remote_likes_synced (item_id) VALUES ('i1')")
    assert page.backend.countsText == "2 playlists synced · 1 like synced"


def test_counts_text_uses_the_singular_for_one() -> None:
    assert counts_text(1, 1) == "1 playlist synced · 1 like synced"
    assert counts_text(3, 0) == "3 playlists synced · 0 likes synced"


# -- changes and conflicts -------------------------------------------------------------
def test_sync_off_shows_no_changes_but_the_queued_ones_do(page: Page) -> None:
    page.activity.refresh()
    assert page.backend.changeRows == []

    with page.store.transaction() as conn:
        enqueue(conn, kind="upload", track_id="t1", item_id=None)
        enqueue(conn, kind="move", track_id="t2", item_id=None)
        conn.execute("UPDATE remote_queue SET state = 'failed' WHERE track_id = 't2'")
    page.activity.refresh()

    rows = page.backend.changeRows
    assert len(rows) == 2
    failed = [row for row in rows if row.get("count") == "failed"]
    assert len(failed) == 1 and failed[0]["tone"] == "warning"
    assert page.backend.canRetry is True
    page.backend.retryFailed()
    assert page.engine.calls == ["retry"]


def test_the_changes_of_manual_mode_show_apply_with_the_count(page: Page) -> None:
    set_sync_mode(page.context, MANUAL)
    assert page.backend.showApply is False
    page.engine.pending = 2
    assert page.backend.showApply is True
    page.backend.applyPending()
    assert page.engine.calls == ["apply"]


def test_a_conflict_row_opens_its_own_tab(page: Page) -> None:
    with page.store.transaction() as conn:
        insert_conflict(
            conn,
            track_id="t1",
            item_id="item-1",
            local={"kind": "both_changed", "relative_path": "House/a.flac"},
            server={"kind": "both_changed", "item_id": "item-1"},
            state=CONFLICT_OPEN,
        )
    page.conflicts.refresh()
    page.activity.refresh()

    (row,) = page.backend.conflictRows
    assert row["name"].startswith("a: ")
    page.backend.openConflict(row["id"])
    assert page.tabs == [(TAB_KIND, row["id"])]
    assert page.conflicts.run_waiting(row["id"]) == TabRequest(TAB_KIND, row["id"])


def test_show_all_opens_the_list_of_every_conflict(page: Page) -> None:
    rows = [{"id": MORE_ID, "title": "51 more conflicts", "subtitle": "", "action": "Show all"}]
    page.conflicts.model.replace(rows)
    page.activity.refresh()
    page.backend.openConflict(MORE_ID)
    assert page.tabs == [("remote.conflicts", "all")]


# -- the actions -----------------------------------------------------------------------
def test_sync_now_passes_and_fetches_only_when_connected(page: Page) -> None:
    page.link.state = "offline"
    page.backend.syncNow()
    assert page.engine.calls == [], "offline: nothing runs"

    page.link.state = "connected"
    page.backend.syncNow()
    assert page.engine.calls == ["fetch"], "one call: fetch_now sends and gets"


def test_the_sync_page_is_the_remote_sync_tab_kind() -> None:
    assert SYNC_PAGE_KIND == "remote.sync"
    assert CHANGES_ID == "changes" and CONFLICTS_ID == "conflicts"
