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

import mtee.plugins.remote.ui.sync_page_backend as page_module  # pyright: ignore[reportMissingImports]
import pytest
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
from mtee.plugins.remote.direction import (  # pyright: ignore[reportMissingImports]
    DIRECTION_KEY,
    DOWNLOAD_ONLY,
)
from mtee.plugins.remote.engine import (  # pyright: ignore[reportMissingImports]
    LAST_SYNC_KEY,
    MANUAL,
    SyncEngine,
    last_sync,
    set_sync_mode,
)
from mtee.plugins.remote.first_match import DONE_SETTING  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.folders import describe  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    CONFLICT_OPEN,
    FolderMapping,
    RemoteStore,
    enqueue,
    insert_conflict,
)
from mtee.plugins.remote.ui.sync_page_backend import (  # pyright: ignore[reportMissingImports]
    SyncPageBackend,
    ago_text,
    counts_text,
    status_text,
)
from mtee.plugins.remote.ui.sync_setup_backend import (  # pyright: ignore[reportMissingImports]
    SETUP_DIALOG_ID,
)
from PySide6.QtCore import QObject, Signal
from tests.plugins.remote.helpers import FakeLibrary, make_context, track
from tests.plugins.remote.test_activity import FakeEngine

from mtee.plugins.api import PluginContext, TabRequest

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
def page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Page:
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
    backend = SyncPageBackend(context, link, engine, activity, conflicts)

    def run_inline(_context: object, _label: str, work: Any, done: Any, **_: Any) -> None:
        done(work(None), None)

    monkeypatch.setattr(page_module, "submit", run_inline)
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
        == "Sync is off"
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
    assert page.backend.statusText == "Sync is off"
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
def test_each_mapping_is_a_folder_row_with_its_server_folder_and_direction(page: Page) -> None:
    page.context.settings.set_json(ROOTS_KEY, {"roots": {"root-1": "Music"}})
    page.store.save_mapping(FolderMapping(str(page.music), "root-1", "Incoming", "baile"))

    (row,) = page.backend.folderRows
    assert row == {
        "path": str(page.music),
        "name": "music",
        "localText": str(page.music / "baile"),
        "serverText": "Music/Incoming",
        "direction": "Both ways",
    }
    page.context.settings.set(DIRECTION_KEY, DOWNLOAD_ONLY)
    assert page.backend.folderRows[0]["direction"] == "Server → this computer"


def test_the_server_text_of_a_root_without_a_name_is_still_named(page: Page) -> None:
    page.store.save_mapping(FolderMapping(str(page.music), "root-9", "", ""))
    (row,) = page.backend.folderRows
    assert row["serverText"] == "a server folder"
    assert describe(page.store.mappings()[0], {}) == "a server folder"


def test_stop_syncing_removes_the_link_and_tells_the_views(page: Page) -> None:
    page.store.save_mapping(FolderMapping(str(page.music), "root-1", "", ""))
    told: list[str] = []
    page.engine.changed.connect(lambda: told.append("engine"))
    page.backend.changed.connect(lambda: told.append("page"))

    page.backend.stopSyncing(str(page.music))

    assert page.store.mappings() == []
    assert page.backend.folderRows == []
    assert sorted(told) == ["engine", "page"]
    assert page.notices == []


def test_edit_and_add_open_the_setup_dialog(page: Page) -> None:
    page.backend.openSetup()
    assert page.dialogs == [SETUP_DIALOG_ID]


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
def test_sync_now_passes_and_fetches_only_when_connected_and_set_up(page: Page) -> None:
    page.backend.syncNow()
    assert page.engine.calls == [], "not set up: nothing runs"

    _set_up(page)
    page.link.state = "offline"
    page.backend.syncNow()
    assert page.engine.calls == [], "offline: nothing runs"

    page.link.state = "connected"
    page.backend.syncNow()
    assert page.engine.calls == ["fetch"], "one call: fetch_now sends and gets"


def test_the_sync_page_is_the_remote_sync_tab_kind() -> None:
    assert SYNC_PAGE_KIND == "remote.sync"
    assert CHANGES_ID == "changes" and CONFLICTS_ID == "conflicts"
