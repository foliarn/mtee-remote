"""The Remote activity (plan 126.9): the rows of its four sections, and what its actions call.

The engine is a stand-in that records the calls the pane makes (the real engine runs passes and
jobs, and is tested with the sync). The conflicts are the real feature, over the real tables; the
library and the files are the fakes of the remote tests.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

import mtee.plugins.remote.activity as activity_module  # pyright: ignore[reportMissingImports]
import pytest
from mtee.plugins.remote.activity import (  # pyright: ignore[reportMissingImports]  # pyright: ignore[reportMissingImports]
    BACKUPS_ID,
    CHANGES_ID,
    CONFLICTS_ID,
    LOG_ID,
    MORE_CHANGES_ID,
    SHOWN_CHANGES,
    SUGGEST_ID,
    SYNC_OFF_ROW,
    SYNC_PAGE_KIND,
    RemoteActivity,
)
from mtee.plugins.remote.conflicts import (  # pyright: ignore[reportMissingImports]  # pyright: ignore[reportMissingImports]
    LIST_REF,
    LIST_TAB_KIND,
    MORE_ID,
    SHOWN,
    TAB_KIND,
    ConflictFeature,
)
from mtee.plugins.remote.engine import (  # pyright: ignore[reportMissingImports]
    MANUAL,
    set_sync_mode,
)
from mtee.plugins.remote.first_match import (  # pyright: ignore[reportMissingImports]
    DONE_SETTING,
)
from mtee.plugins.remote.push import retry_failed  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    CONFLICT_OPEN,
    RemoteStore,
    enqueue,
    insert_conflict,
    write_log,
)
from PySide6.QtCore import QObject, Signal
from tests.plugins.remote.helpers import FakeLibrary, make_context, track
from tests.plugins.remote.test_suggest import TRACKS, add_server_rows, library_of

from mtee.plugins.api import (
    PaneAction,
    PluginActivity,
    PluginContext,
    SidebarSection,
    TabRequest,
)


class FakeEngine(QObject):
    """The sync engine as the pane sees it: its three commands and its ``changed`` signal."""

    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []
        # The state the foot reads: a pass that sends, and the uploads that wait.
        self.busy = False
        self.pending = 0

    def request_pass(self) -> None:
        self.calls.append("pass")

    def fetch_now(self) -> None:
        self.calls.append("fetch")

    def apply_pending(self) -> None:
        self.calls.append("apply")

    def retry_failed(self) -> None:
        self.calls.append("retry")


UP_TO_DATE_ROW = {
    "id": "up_to_date",
    "name": "Everything is up to date",
    "icon": "check",
    "tone": "secondary",
}


class FakeLink:
    """The connection as the pane sees it; offline, so no backup list is read."""

    state = "offline"
    state_text = "The server cannot be reached."

    def client(self) -> None:
        return None

    def refresh_status(self) -> None:
        return None


@dataclass
class Harness:
    context: PluginContext
    store: RemoteStore
    engine: FakeEngine
    conflicts: ConflictFeature
    view: RemoteActivity
    contributions: list[Any]

    def rows(self, section_id: str) -> list[dict[str, Any]]:
        self.view.refresh()
        return self.view.model(section_id).rows()


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    music = tmp_path / "music"
    library = FakeLibrary(
        [music],
        [track("t1", music / "a.flac"), track("t2", music / "b.flac")],
    )
    context = make_context(tmp_path, library)
    store = RemoteStore(context)
    engine = FakeEngine()
    conflicts = ConflictFeature(context, store, FakeLink(), lambda: "Studio", lambda: None)
    view = RemoteActivity(context, store, engine, conflicts, FakeLink())
    return Harness(context, store, engine, conflicts, view, list(view.contributions()))


def _set_up_sync(harness: Harness) -> None:
    """Mark the first match as done: sync is set up (the Sync tab's first match has run)."""
    harness.context.settings.set(DONE_SETTING, "true")


def _section(contributions: list[Any], section_id: str) -> SidebarSection:
    for item in contributions:
        if isinstance(item, SidebarSection) and item.section_id == section_id:
            return item
    raise AssertionError(f"no section {section_id}")


def _action(contributions: list[Any], action_id: str) -> PaneAction:
    for item in contributions:
        if isinstance(item, PluginActivity):
            actions: tuple[PaneAction, ...] = item.actions
        elif isinstance(item, SidebarSection):
            actions = item.actions
        else:
            continue
        for action in actions:
            if action.action_id == action_id:
                return action
    raise AssertionError(f"no action {action_id}")


def test_the_window_is_one_activity_with_a_cog_and_sync_and_no_sections(harness: Harness) -> None:
    activity = [item for item in harness.contributions if isinstance(item, PluginActivity)]
    assert len(activity) == 1
    assert activity[0].activity_id == "remote"
    assert activity[0].title == "Remote"
    assert activity[0].icon == "cloud"
    assert [action.action_id for action in activity[0].actions] == ["settings", "sync"]
    assert activity[0].foot is harness.view.foot
    # The folder tree is a section of this window, from explorer; the four lists are not sections.
    assert [item for item in harness.contributions if isinstance(item, SidebarSection)] == []
    for section_id in (CHANGES_ID, CONFLICTS_ID, BACKUPS_ID, LOG_ID):
        assert harness.view.model(section_id) is not None


def test_an_empty_plugin_says_sync_is_off_until_it_is_set_up(harness: Harness) -> None:
    assert harness.rows(CHANGES_ID) == [SYNC_OFF_ROW]
    assert harness.rows(CONFLICTS_ID) == []
    assert harness.rows(BACKUPS_ID) == []
    assert harness.rows(LOG_ID) == []


def test_with_sync_set_up_an_empty_plugin_says_everything_is_up_to_date(harness: Harness) -> None:
    _set_up_sync(harness)
    assert harness.rows(CHANGES_ID) == [UP_TO_DATE_ROW]


def test_the_sync_off_row_shows_only_when_nothing_is_queued(harness: Harness) -> None:
    with harness.store.transaction() as conn:
        enqueue(conn, kind="upload", track_id="t1", item_id=None)

    # Sync off with a queued change: the queue is listed, not the sync-off sentence.
    rows = harness.rows(CHANGES_ID)
    assert [row["name"] for row in rows] == ["Upload a"]
    assert SYNC_OFF_ROW not in rows


def test_queue_rows_name_each_operation_and_a_blocked_one_is_a_warning(harness: Harness) -> None:
    with harness.store.transaction() as conn:
        enqueue(conn, kind="upload", track_id="t1", item_id=None)
        enqueue(conn, kind="move", track_id="t2", item_id=None)
    with harness.store.transaction() as conn:
        conn.execute("UPDATE remote_queue SET state = 'blocked' WHERE track_id = 't2'")

    rows = harness.rows(CHANGES_ID)
    # A blocked or failed operation is listed first, so a capped list never hides it.
    assert [row["name"] for row in rows] == ["Move b", "Upload a"]
    assert rows[0]["tone"] == "warning"
    assert rows[0]["count"] == "blocked"
    assert "tone" not in rows[1]


def test_a_done_queue_entry_is_not_listed(harness: Harness) -> None:
    _set_up_sync(harness)
    with harness.store.transaction() as conn:
        enqueue(conn, kind="upload", track_id="t1", item_id=None)
    with harness.store.transaction() as conn:
        conn.execute("UPDATE remote_queue SET state = 'done'")

    assert harness.rows(CHANGES_ID) == [UP_TO_DATE_ROW]


def test_a_conflict_row_names_the_track_and_its_reason_and_opens_its_tab(harness: Harness) -> None:
    with harness.store.transaction() as conn:
        insert_conflict(
            conn,
            track_id="t1",
            item_id="item-1",
            local={"kind": "both_changed", "relative_path": "House/a.flac"},
            server={"kind": "both_changed", "item_id": "item-1"},
            state=CONFLICT_OPEN,
        )
    harness.conflicts.refresh()

    rows = harness.rows(CONFLICTS_ID)
    assert len(rows) == 1
    conflict_id = rows[0]["id"]
    assert rows[0]["name"].startswith("a: ")
    assert rows[0]["tone"] == "warning"

    assert harness.conflicts.run_waiting(conflict_id) == TabRequest(TAB_KIND, conflict_id)
    assert harness.conflicts.run_waiting("no-such-conflict") is None


def test_the_backups_list_the_ten_newest_with_date_and_kind(harness: Harness) -> None:
    raw = [
        {
            "backup_id": f"b{index:02d}",
            "created_at_utc": f"2026-11-{index + 1:02d}T03:00:00Z",
            "kind": "automatic" if index % 2 == 0 else "manual",
            "size_bytes": 90 * 1024 * 1024,
            "device_id": "",
        }
        for index in range(12)
    ]
    harness.view.set_backups(raw)

    rows = harness.rows(BACKUPS_ID)
    assert [row["id"] for row in rows] == [f"b{index:02d}" for index in range(10)]
    assert "Automatic" in rows[0]["name"]
    assert "Manual" in rows[1]["name"]
    assert rows[0]["count"] == "90 MB"
    assert harness.view.model(BACKUPS_ID).rows() == rows


def test_the_log_is_newest_first_and_a_warning_has_the_warning_tone(harness: Harness) -> None:
    with harness.store.transaction() as conn:
        write_log(conn, "Fetched 5 changes")
        write_log(conn, "Server unreachable", "warning")

    rows = harness.rows(LOG_ID)
    assert [row["name"] for row in rows] == ["Server unreachable", "Fetched 5 changes"]
    assert rows[0]["tone"] == "warning"
    assert "tone" not in rows[1]
    assert rows[0]["count"].count(":") == 1


def test_the_log_shows_the_last_hundred_lines(harness: Harness) -> None:
    with harness.store.transaction() as conn:
        for index in range(105):
            write_log(conn, f"line {index}")

    rows = harness.rows(LOG_ID)
    assert len(rows) == 100
    assert rows[0]["name"] == "line 104"
    assert rows[-1]["name"] == "line 5"


def _sync_view(harness: Harness, state: str, opened: list[str]) -> RemoteActivity:
    """The window of the test with a connection in ``state`` and a recorder of the tabs opened."""
    link = FakeLink()
    link.state = state
    context = replace(harness.context, open_tab=lambda kind, ref="": opened.append(kind))
    return RemoteActivity(context, harness.store, harness.engine, harness.conflicts, link)


def test_sync_opens_the_sync_page_then_passes_and_fetches_when_connected_and_set_up(
    harness: Harness,
) -> None:
    _set_up_sync(harness)
    opened: list[str] = []
    view = _sync_view(harness, "connected", opened)

    _action(view.contributions(), "sync").run()

    assert opened == [SYNC_PAGE_KIND]
    assert harness.engine.calls == ["fetch"], "one call: fetch_now sends and gets"


def test_sync_only_opens_the_sync_page_when_not_connected(harness: Harness) -> None:
    _set_up_sync(harness)
    opened: list[str] = []
    view = _sync_view(harness, "offline", opened)

    _action(view.contributions(), "sync").run()

    assert opened == [SYNC_PAGE_KIND]
    assert harness.engine.calls == [], "the page says Offline; nothing is sent"


def test_sync_only_opens_the_sync_page_when_sync_is_not_set_up(harness: Harness) -> None:
    opened: list[str] = []
    view = _sync_view(harness, "connected", opened)

    _action(view.contributions(), "sync").run()

    assert opened == [SYNC_PAGE_KIND], "the page offers Set up sync; no setup dialog opens here"
    assert harness.engine.calls == []


def test_the_sync_action_is_labelled_sync_and_the_cog_is_a_settings_action(
    harness: Harness,
) -> None:
    sync = _action(harness.contributions, "sync")
    assert sync.label == "Sync"
    assert sync.tip == "Sync"
    settings = _action(harness.contributions, "settings")
    assert settings.icon == "settings"
    assert settings.tip == "Settings"
    assert settings.label == ""


def test_the_cog_opens_the_connection_page(harness: Harness) -> None:
    pages: list[str] = []
    context = replace(harness.context, open_plugin_page=pages.append)
    view = RemoteActivity(context, harness.store, harness.engine, harness.conflicts, FakeLink())

    _action(view.contributions(), "settings").run()

    assert pages == ["connection"]


def test_the_counts_are_the_operations_to_send_and_the_open_conflicts(harness: Harness) -> None:
    activity = next(item for item in harness.contributions if isinstance(item, PluginActivity))
    assert activity.badge is not None
    assert activity.badge() == 0

    with harness.store.transaction() as conn:
        enqueue(conn, kind="upload", track_id="t1", item_id=None)
        enqueue(conn, kind="move", track_id="t2", item_id=None)
        enqueue(conn, kind="upload", track_id="t1", item_id=None)
    with harness.store.transaction() as conn:
        conn.execute("UPDATE remote_queue SET state = 'blocked' WHERE track_id = 't2'")
        conn.execute("UPDATE remote_queue SET state = 'done' WHERE kind = 'upload' AND rowid = 3")
        insert_conflict(
            conn,
            track_id="t1",
            item_id="item-1",
            local={"kind": "both_changed", "relative_path": "House/a.flac"},
            server={"kind": "both_changed", "item_id": "item-1"},
            state=CONFLICT_OPEN,
        )

    # Pending (one) and blocked (one) are listed for Changes; the done one is not.
    assert [row["name"] for row in harness.rows(CHANGES_ID)] == ["Move b", "Upload a"]
    # The badge is the open conflicts plus the blocked operations.
    assert activity.badge() == 2


def test_refresh_asks_the_core_again_only_when_a_count_or_the_mode_changed(
    harness: Harness,
) -> None:
    calls: list[int] = []
    context = replace(harness.context, refresh_ui=lambda: calls.append(1))
    view = RemoteActivity(context, harness.store, harness.engine, harness.conflicts, FakeLink())

    view.refresh()
    assert calls == [1]
    view.refresh()
    assert calls == [1]

    with harness.store.transaction() as conn:
        enqueue(conn, kind="upload", track_id="t1", item_id=None)
    view.refresh()
    assert calls == [1, 1]

    # A pending operation that becomes blocked keeps the queue count but moves the badge.
    with harness.store.transaction() as conn:
        conn.execute("UPDATE remote_queue SET state = 'blocked'")
    view.refresh()
    assert calls == [1, 1, 1]

    set_sync_mode(context, MANUAL)
    view.refresh()
    assert calls == [1, 1, 1, 1]


def _window(harness: Harness, state: str) -> RemoteActivity:
    """A window whose connection is in ``state``; the other parts are the harness's."""
    link = FakeLink()
    link.state = state
    view = RemoteActivity(harness.context, harness.store, harness.engine, harness.conflicts, link)
    view.refresh()
    return view


def test_connected_and_idle_the_foot_is_empty(harness: Harness) -> None:
    _set_up_sync(harness)
    view = _window(harness, "connected")
    assert view.foot.rows() == []


def test_with_sync_off_and_connected_the_foot_is_empty_too(harness: Harness) -> None:
    # Sync set-up is the Sync page's business: the foot says nothing while the link is up.
    view = _window(harness, "connected")
    assert view.foot.rows() == []


@pytest.mark.parametrize(
    ("state", "text", "tone"),
    [
        ("offline", "Offline", "warning"),
        ("error", "Offline", "warning"),
    ],
)
def test_the_foot_says_offline_in_the_warning_tone(
    harness: Harness, state: str, text: str, tone: str
) -> None:
    _set_up_sync(harness)
    view = _window(harness, state)
    assert view.foot.rows() == [{"text": text, "tone": tone}]


def test_the_foot_says_not_connected_and_nothing_else(harness: Harness) -> None:
    view = _window(harness, "disconnected")
    assert view.foot.rows() == [{"text": "Not connected", "tone": "muted"}]


def test_the_foot_says_how_many_conflicts_wait_in_the_warning_tone(harness: Harness) -> None:
    _set_up_sync(harness)
    view = _window(harness, "connected")
    with harness.store.transaction() as conn:
        insert_conflict(
            conn,
            track_id="t1",
            item_id="item-1",
            local={"kind": "both_changed", "relative_path": "House/a.flac"},
            server={"kind": "both_changed", "item_id": "item-1"},
            state=CONFLICT_OPEN,
        )
    view.refresh()
    assert view.foot.rows() == [{"text": "1 conflict", "tone": "warning"}]

    with harness.store.transaction() as conn:
        insert_conflict(
            conn,
            track_id="t2",
            item_id="item-2",
            local={"kind": "both_changed", "relative_path": "House/b.flac"},
            server={"kind": "both_changed", "item_id": "item-2"},
            state=CONFLICT_OPEN,
        )
    view.refresh()
    assert view.foot.rows() == [{"text": "2 conflicts", "tone": "warning"}]


class FakeFirstMatch:
    """The first-match controller as the foot reads it: whether its match runs."""

    def __init__(self) -> None:
        self.running = False


def test_the_foot_says_first_sync_while_the_match_runs_and_not_after(harness: Harness) -> None:
    match = FakeFirstMatch()
    link = FakeLink()
    link.state = "connected"
    view = RemoteActivity(
        harness.context,
        harness.store,
        harness.engine,
        harness.conflicts,
        link,
        first_match=cast(Any, match),
    )
    view.refresh()
    assert view.foot.rows() == []

    match.running = True
    view.refresh()
    assert view.foot.rows() == [{"text": "First sync · comparing", "tone": "muted"}]

    match.running = False
    view.refresh()
    assert view.foot.rows() == []


def test_the_foot_says_syncing_with_the_uploads_left_while_the_engine_sends(
    harness: Harness,
) -> None:
    _set_up_sync(harness)
    with harness.store.transaction() as conn:
        enqueue(conn, kind="upload", track_id="t1", item_id=None)
        enqueue(conn, kind="upload", track_id="t2", item_id=None)
    view = _window(harness, "connected")
    view.refresh()
    assert view.foot.rows() == []

    harness.engine.busy = True
    harness.engine.pending = 2
    view.refresh()
    assert view.foot.rows() == [{"text": "Syncing · 2 left", "tone": "secondary"}]

    harness.engine.busy = False
    view.refresh()
    assert view.foot.rows() == []


def test_the_foot_gives_one_line_and_offline_comes_first(harness: Harness) -> None:
    _set_up_sync(harness)
    harness.engine.busy = True
    harness.engine.pending = 3
    view = _window(harness, "offline")
    view.refresh()
    assert view.foot.rows() == [{"text": "Offline", "tone": "warning"}]


def _many_conflicts(
    harness: Harness,
    count: int,
    *,
    extra_local: dict[str, Any] | None = None,
    state: str = CONFLICT_OPEN,
) -> None:
    with harness.store.transaction() as conn:
        for index in range(count):
            insert_conflict(
                conn,
                track_id=f"x{index:04d}",
                item_id=f"item-{index:04d}",
                local={
                    "kind": "tags_differ",
                    "relative_path": f"A/{index:04d}.flac",
                    **(extra_local or {}),
                },
                server={"kind": "tags_differ", "item_id": f"item-{index:04d}"},
                state=state,
            )


def test_the_count_reads_only_the_conflicts_that_wait(harness: Harness) -> None:
    _many_conflicts(harness, 3)
    _many_conflicts(harness, 2, state="decide_later")
    _many_conflicts(
        harness, 4, state="decide_later", extra_local={"dismissed_at_utc": "2026-11-01"}
    )
    _many_conflicts(harness, 5, state="resolved")
    harness.conflicts.refresh()
    # The SQL count agrees with Conflict.visible: open and decide-later not dismissed.
    assert harness.conflicts.open_count() == 5
    assert len(harness.conflicts.list_rows()) == 5


def test_the_bell_and_the_window_show_fifty_conflicts_then_a_row_for_the_rest(
    harness: Harness,
) -> None:
    _many_conflicts(harness, SHOWN + 7)
    harness.conflicts.refresh()

    waiting = harness.conflicts.model.rows()
    assert len(waiting) == SHOWN + 1
    assert waiting[-1] == {
        "id": MORE_ID,
        "title": "7 more conflicts",
        "subtitle": "Open the list of every conflict",
        "action": "Show all",
    }
    assert harness.conflicts.run_waiting(MORE_ID) == TabRequest(LIST_TAB_KIND, LIST_REF)
    harness.conflicts.dismiss_waiting(MORE_ID)  # a summary row: nothing is dismissed
    assert harness.conflicts.open_count() == SHOWN + 7

    rows = harness.rows(CONFLICTS_ID)
    assert len(rows) == SHOWN + 1
    assert rows[-1] == {"id": MORE_ID, "name": "7 more conflicts…", "icon": "list"}
    assert harness.conflicts.run_waiting(MORE_ID) == TabRequest(LIST_TAB_KIND, LIST_REF)
    assert len(harness.conflicts.list_rows()) == SHOWN + 7


def test_the_changes_show_the_problems_first_and_count_the_rest(harness: Harness) -> None:
    with harness.store.transaction() as conn:
        for index in range(SHOWN_CHANGES + 10):
            enqueue(conn, kind="upload", track_id=f"t{index}", item_id=None)
        conn.execute(
            "UPDATE remote_queue SET state = 'failed' WHERE track_id = ?",
            (f"t{SHOWN_CHANGES + 5}",),
        )

    rows = harness.rows(CHANGES_ID)
    assert len(rows) == SHOWN_CHANGES + 1
    assert rows[0]["tone"] == "warning", "a failed operation is listed first"
    assert rows[-1] == {"id": MORE_CHANGES_ID, "name": "10 more changes"}


def test_retry_failed_queues_the_failed_operations_again(harness: Harness) -> None:
    with harness.store.transaction() as conn:
        enqueue(conn, kind="upload", track_id="t1", item_id=None)
        enqueue(conn, kind="upload", track_id="t2", item_id=None)
        conn.execute(
            "UPDATE remote_queue SET state = 'failed', attempts = 2, last_error = 'Quota full.'"
            " WHERE track_id = 't1'"
        )

    assert retry_failed(harness.store) == 1

    rows = {
        row["track_id"]: dict(row)
        for row in harness.store.connection().execute(
            "SELECT track_id, state, attempts, last_error FROM remote_queue"
        )
    }
    assert rows["t1"] == {"track_id": "t1", "state": "pending", "attempts": 2, "last_error": None}
    assert rows["t2"]["state"] == "pending"
    log = harness.store.connection().execute("SELECT text FROM remote_log").fetchall()
    assert [row["text"] for row in log] == ["1 failed operations are queued again."]
    assert retry_failed(harness.store) == 0


def test_a_strong_folder_suggestion_is_the_row_before_sync_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(activity_module, "submit", _run_inline)
    context = library_of(tmp_path, TRACKS)
    store = RemoteStore(context)
    add_server_rows(store, "root-1", [f"music/{relative}" for relative in TRACKS])
    view = RemoteActivity(context, store, FakeEngine(), _conflicts_of(context, store), FakeLink())

    view.refresh()

    rows = view.model(CHANGES_ID).rows()
    assert rows == [
        {
            "id": SUGGEST_ID,
            "name": "Music looks like the server's music · Set up sync",
        },
        SYNC_OFF_ROW,
    ]


def test_a_weak_folder_suggestion_adds_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(activity_module, "submit", _run_inline)
    thirty = [f"Rock/A/{number}.flac" for number in range(30)]
    context = library_of(tmp_path, thirty)
    store = RemoteStore(context)
    # Ten of the thirty tracks are on the server: enough votes, but a third of the sample.
    add_server_rows(store, "root-1", [f"music/{relative}" for relative in thirty[:10]])
    view = RemoteActivity(context, store, FakeEngine(), _conflicts_of(context, store), FakeLink())

    view.refresh()

    assert view.model(CHANGES_ID).rows() == [SYNC_OFF_ROW]


def _run_inline(context: object, label: str, work: Any, done: Any, **_: Any) -> None:
    """Run a job at once and call back at once."""
    done(work(None), None)


def _conflicts_of(context: PluginContext, store: RemoteStore) -> ConflictFeature:
    return ConflictFeature(context, store, FakeLink(), lambda: "Studio", lambda: None)
