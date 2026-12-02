"""The backup dialog and the Sync page's folders (plan 145): ticking, the comparison, the tidy.

The connection and the server are stand-ins (``FakeClient`` answers the items of a collection and
the moves); the library, the plugin's tables and the match are the real ones. Jobs run inline.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QObject, Signal
from tests.plugins.remote.backup_helpers import ROOT_ID, Backup, FakeClient, make_backup
from tests.plugins.remote.helpers import fake_job
from tests.plugins.remote.test_activity import FakeEngine

from mtee.plugins.remote.first_match import DONE_SETTING  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.folders import mark_seen  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    FolderMapping,
)
from mtee.plugins.remote.ui.backup_backend import (  # pyright: ignore[reportMissingImports]
    BackupBackend,
)

FOLIARN = ["d&b/a.flac", "d&b/b.flac", "house/c.flac"]


class Link(QObject):
    """The connection as the backend reads it: a state, a client, and its signals."""

    changed = Signal()
    stateChanged = Signal(str)  # noqa: N815

    def __init__(self, client: FakeClient | None) -> None:
        super().__init__()
        self.state = "connected"
        self._client = client

    def client(self) -> FakeClient | None:
        return self._client


@dataclass
class Setup:
    backup: Backup
    backend: BackupBackend
    engine: FakeEngine
    link: Link
    client: FakeClient
    notices: list[str]
    downloads: list[list[str]]


def run_inline(_context: object, _label: str, work: Any, done: Any, **_: Any) -> None:
    """Run a job at once and call back at once."""
    try:
        result = work(fake_job())
    except BaseException as error:  # the job reports its error to the callback
        done(None, error)
        return
    done(result, None)


def make_setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    folders: dict[str, list[str]],
    server: list[str] | None = None,
) -> Setup:
    backup = make_backup(tmp_path, folders)
    notices: list[str] = []
    backup.context = dataclasses.replace(backup.context, notify=notices.append)
    items = [
        backup.add_server_item(f"item-{index}", path) for index, path in enumerate(server or [])
    ]
    client = FakeClient(items)
    link = Link(client)
    engine = FakeEngine()
    downloads: list[list[str]] = []
    backend = BackupBackend(backup.context, link, engine, downloads.append)  # type: ignore[arg-type]
    monkeypatch.setitem(BackupBackend._back_up.__globals__, "submit", run_inline)
    return Setup(backup, backend, engine, link, client, notices, downloads)


def folder_row(setup: Setup, name: str) -> dict[str, Any]:
    (row,) = [row for row in setup.backend.folders if row["name"] == name]
    return row


def test_the_dialog_is_offered_once_after_connecting_until_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: object
) -> None:
    setup = make_setup(tmp_path, monkeypatch, {"foliarn": FOLIARN})
    assert setup.backend.shouldOffer is True
    assert setup.backend.backupOn is False

    setup.backend.later()

    assert setup.backend.shouldOffer is False
    assert setup.backup.store.mappings() == []


def test_the_dialog_is_not_offered_when_not_connected_or_already_set_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: object
) -> None:
    setup = make_setup(tmp_path, monkeypatch, {"foliarn": FOLIARN})
    setup.link.state = "offline"
    assert setup.backend.shouldOffer is False

    setup.link.state = "connected"
    setup.backup.context.settings.set(DONE_SETTING, "true")
    assert setup.backend.shouldOffer is False


def test_the_comparison_fills_the_rows_for_an_empty_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: object
) -> None:
    setup = make_setup(tmp_path, monkeypatch, {"foliarn": FOLIARN, "mixs": ["m1.flac"]})

    setup.backend.refresh()

    row = folder_row(setup, "foliarn")
    assert (row["previewReady"], row["songs"], row["toSend"], row["already"]) == (True, 3, 3, 0)
    assert row["summary"] == f"3 to send · {row['bytesText']}"
    assert row["serverPath"] == "music/foliarn"
    assert setup.backend.analysing is False


def test_the_comparison_says_what_the_server_has_already(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: object
) -> None:
    setup = make_setup(tmp_path, monkeypatch, {"foliarn": FOLIARN})
    for index, path in enumerate(FOLIARN[:2]):
        setup.backup.add_server_item(f"c{index}", f"foliarn/{path}", setup.backup.contents[path])

    setup.backend.refresh()

    row = folder_row(setup, "foliarn")
    assert (row["already"], row["toSend"]) == (2, 1)
    assert row["summary"] == "2 already on the server · 1 to send"


def test_the_dialog_selection_updates_the_label_and_the_start_button(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: object
) -> None:
    setup = make_setup(tmp_path, monkeypatch, {"foliarn": FOLIARN, "mixs": ["m1.flac"]})
    setup.backend.refresh()
    assert (setup.backend.startLabel, setup.backend.canStart) == ("Back up", False)

    setup.backend.setSelected(str(setup.backup.folders["mixs"]), True)
    setup.backend.setSelected(str(setup.backup.folders["foliarn"]), True)

    size = sum(len(f"foliarn:{path}") for path in FOLIARN) + len("mixs:m1.flac")
    assert setup.backend.selectedCount == 2
    assert setup.backend.startLabel == f"Back up 2 folders ({size} B)"
    assert setup.backend.canStart is True
    assert folder_row(setup, "mixs")["selected"] is True

    setup.backend.setSelected(str(setup.backup.folders["mixs"]), False)
    assert setup.backend.startLabel.startswith("Back up 1 folder (")


def test_start_backs_up_the_selected_folders_into_their_collections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: object
) -> None:
    setup = make_setup(tmp_path, monkeypatch, {"foliarn": FOLIARN, "mixs": ["m1.flac"]})
    setup.backend.refresh()
    setup.backend.setSelected(str(setup.backup.folders["foliarn"]), True)

    setup.backend.start()

    store = setup.backup.store
    assert store.mappings() == [
        FolderMapping(str(setup.backup.folders["foliarn"]), ROOT_ID, "foliarn", "")
    ]
    queued = store.connection().execute("SELECT COUNT(*) AS n FROM remote_queue").fetchone()["n"]
    assert queued == 3, "the songs the server lacks are queued to upload"
    assert setup.backup.context.settings.get(DONE_SETTING, "") == "true"
    assert setup.backend.backupOn is True
    assert setup.backend.shouldOffer is False
    assert setup.backend.selectedCount == 0
    assert "pass" in setup.engine.calls, "the engine is asked for a pass"
    assert folder_row(setup, "mixs")["ticked"] is False
    assert folder_row(setup, "foliarn")["ticked"] is True


def test_what_the_server_has_already_is_linked_not_queued(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: object
) -> None:
    setup = make_setup(tmp_path, monkeypatch, {"foliarn": FOLIARN})
    for index, path in enumerate(FOLIARN[:2]):
        item = setup.backup.add_server_item(
            f"c{index}", f"foliarn/{path}", setup.backup.contents[path]
        )
        setup.client.items[f"c{index}"] = item

    setup.backend.setTicked(str(setup.backup.folders["foliarn"]), True)

    conn = setup.backup.store.connection()
    assert conn.execute("SELECT COUNT(*) AS n FROM remote_links").fetchone()["n"] == 2
    assert conn.execute("SELECT COUNT(*) AS n FROM remote_queue").fetchone()["n"] == 1


def test_unticking_removes_only_the_mapping_and_tells_the_views(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: object
) -> None:
    setup = make_setup(tmp_path, monkeypatch, {"foliarn": FOLIARN})
    path = str(setup.backup.folders["foliarn"])
    setup.backend.setTicked(path, True)
    told: list[str] = []
    setup.engine.changed.connect(lambda: told.append("engine"))
    count = "SELECT COUNT(*) AS n FROM remote_queue"
    queued = setup.backup.store.connection().execute(count).fetchone()["n"]

    setup.backend.setTicked(path, False)

    assert setup.backup.store.mappings() == []
    assert told == ["engine"]
    after = setup.backup.store.connection().execute(count).fetchone()["n"]
    assert after == queued, "nothing is deleted when a folder is unticked"
    assert setup.backend.backupOn is False


def test_ticking_without_a_connection_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: object
) -> None:
    setup = make_setup(tmp_path, monkeypatch, {"foliarn": FOLIARN})
    setup.link._client = None

    setup.backend.setTicked(str(setup.backup.folders["foliarn"]), True)

    assert setup.notices == ["Connect to the server first."]
    assert setup.backup.store.mappings() == []


def test_the_tidy_is_offered_and_done_with_the_backup_of_its_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: object
) -> None:
    setup = make_setup(tmp_path, monkeypatch, {"foliarn": FOLIARN}, server=FOLIARN)
    setup.backend.refresh()

    offer = setup.backend.tidyOffer
    assert offer["available"] is True
    assert (offer["name"], offer["matched"], offer["moves"]) == ("foliarn", 3, 3)
    assert offer["title"] == "Your server's songs match foliarn."
    assert offer["text"] == "They will be moved to music/foliarn (no re-upload)."
    row = folder_row(setup, "foliarn")
    assert row["moves"] == 3
    assert row["summary"] == "3 already on the server · 0 to send"
    assert "3 songs at the root of music move into this collection" in row["movesText"]

    setup.backend.setTicked(str(setup.backup.folders["foliarn"]), True)

    paths = sorted(item["relative_path"] for item in setup.client.items.values())
    assert paths == sorted(f"foliarn/{path}" for path in FOLIARN)
    assert setup.backup.store.mappings() == [
        FolderMapping(str(setup.backup.folders["foliarn"]), ROOT_ID, "foliarn", "")
    ]
    assert setup.backend.tidyOffer == {}, "the offer is read again once the tidy is done"


def test_run_tidy_moves_the_songs_of_a_folder_that_is_ticked_the_old_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: object
) -> None:
    setup = make_setup(tmp_path, monkeypatch, {"foliarn": FOLIARN}, server=FOLIARN)
    path = str(setup.backup.folders["foliarn"])
    setup.backup.store.save_mapping(FolderMapping(path, ROOT_ID, "", ""))
    setup.backend.refresh()
    assert folder_row(setup, "foliarn")["legacy"] is True

    setup.backend.runTidy()

    assert setup.backup.store.mappings() == [FolderMapping(path, ROOT_ID, "foliarn", "")]
    assert folder_row(setup, "foliarn")["legacy"] is False
    assert len(setup.client.moves) == 3


def test_a_folder_added_after_the_offer_shows_as_new_until_the_page_has_shown_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: object
) -> None:
    setup = make_setup(tmp_path, monkeypatch, {"foliarn": FOLIARN})
    mark_seen(setup.backup.context)
    setup.backup.library.add_root(tmp_path / "library" / "vinyles")

    assert [row["isNew"] for row in setup.backend.folders] == [False, True]

    setup.backend.markFoldersSeen()
    assert [row["isNew"] for row in setup.backend.folders] == [False, False]


def test_the_status_of_a_ticked_folder_counts_the_songs_left_to_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: object
) -> None:
    setup = make_setup(tmp_path, monkeypatch, {"foliarn": FOLIARN})
    setup.backend.setTicked(str(setup.backup.folders["foliarn"]), True)
    with setup.backup.store.transaction() as conn:
        conn.execute(
            "UPDATE remote_queue SET payload_json = json_object('relative_path', 'foliarn/' ||"
            " rowid || '.flac', 'size', 10)"
        )

    row = folder_row(setup, "foliarn")

    assert row["status"] == "Sending · 3 left" and row["sending"] is True


def test_the_songs_only_on_the_server_are_listed_and_downloaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: object
) -> None:
    setup = make_setup(tmp_path, monkeypatch, {"foliarn": FOLIARN})
    store = setup.backup.store
    for index in range(3):
        setup.backup.add_server_item(f"v{index}", f"vinyles/garage/{index}.flac", b"x" * 10)
        with store.transaction() as conn:
            conn.execute(
                "UPDATE remote_server_items SET source_track_id = ? WHERE item_id = ?",
                (f"track-v{index}", f"v{index}"),
            )

    (collection,) = setup.backend.remoteOnly

    assert (collection["name"], collection["songs"], collection["songsText"]) == (
        "vinyles",
        3,
        "3 songs",
    )
    assert collection["folderReady"] is False
    assert collection["note"] == (
        "The folder vinyles will be created on this computer and added to your library when you "
        "download."
    )
    assert setup.backend.remoteOnlyCount == 3
    assert setup.backend.remoteOnlyText == "3 songs"
    songs = setup.backend.remoteOnlySongs("vinyles", 2, 0)
    assert [song["name"] for song in songs] == ["0.flac", "1.flac"]

    setup.backend.downloadSong("track-v1")
    setup.backend.downloadCollection("vinyles")
    assert setup.downloads == [["track-v1"], ["track-v0", "track-v1", "track-v2"]]
