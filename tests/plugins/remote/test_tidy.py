"""The one-time tidy (plan 145, variant 3b): loose songs at the root of music into a collection.

No real server: the catalog rows are written by hand and ``FakeClient`` answers the moves.
"""

from __future__ import annotations

from pathlib import Path

from tests.plugins.remote.backup_helpers import ROOT_ID, Backup, FakeClient, make_backup
from tests.plugins.remote.helpers import fake_job

from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    FolderMapping,
)
from mtee.plugins.remote.tidy import (  # pyright: ignore[reportMissingImports]
    TidyResult,
    detect_loose,
    run_tidy,
)

FOLIARN = ["d&b/a.flac", "d&b/b.flac", "house/c.flac", "ukg/d.flac"]


def loose_server(backup: Backup, paths: list[str]) -> FakeClient:
    """Store the items at the root of music (as the catalog reads them) and return the server."""
    items = [backup.add_server_item(f"item-{index}", path) for index, path in enumerate(paths)]
    return FakeClient(items)


def test_the_folder_whose_songs_sit_loose_at_the_root_is_offered(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": FOLIARN, "mixs": ["m1.flac"]})
    loose_server(backup, FOLIARN)

    offer = detect_loose(backup.context, backup.store)

    assert offer is not None
    assert offer.path == str(backup.folders["foliarn"])
    assert (offer.name, offer.matched, offer.songs, offer.moves) == ("foliarn", 4, 4, 4)
    assert offer.server_root_id == ROOT_ID


def test_nothing_is_offered_on_an_empty_server(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": FOLIARN})

    assert detect_loose(backup.context, backup.store) is None


def test_nothing_is_offered_when_the_songs_are_in_collections_already(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": FOLIARN})
    loose_server(backup, [f"foliarn/{path}" for path in FOLIARN])
    backup.store.save_mapping(FolderMapping(str(backup.folders["foliarn"]), ROOT_ID, "foliarn", ""))

    assert detect_loose(backup.context, backup.store) is None


def test_a_minority_of_matches_is_not_a_tidy(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": [*FOLIARN, "x/1.flac", "x/2.flac", "x/3.flac"]})
    loose_server(backup, FOLIARN[:2])

    assert detect_loose(backup.context, backup.store) is None


def test_the_other_songs_below_a_top_folder_move_with_it(tmp_path: Path) -> None:
    """Songs of the collection that this computer does not hold (freed here) move too."""
    backup = make_backup(tmp_path, {"foliarn": FOLIARN})
    loose_server(backup, [*FOLIARN, "d&b/freed.flac", "other/unrelated.flac"])

    offer = detect_loose(backup.context, backup.store)

    assert offer is not None
    moved = sorted(item.relative_path for item in offer.items)
    assert moved == sorted([*FOLIARN, "d&b/freed.flac"])


def test_a_legacy_mapping_of_the_whole_root_is_still_offered(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": FOLIARN})
    backup.store.save_mapping(FolderMapping(str(backup.folders["foliarn"]), ROOT_ID, "", ""))
    loose_server(backup, FOLIARN)

    offer = detect_loose(backup.context, backup.store)

    assert offer is not None and offer.name == "foliarn"


def test_the_tidy_moves_the_items_with_no_upload_and_replaces_the_legacy_mapping(
    tmp_path: Path,
) -> None:
    backup = make_backup(tmp_path, {"foliarn": FOLIARN})
    path = str(backup.folders["foliarn"])
    backup.store.save_mapping(FolderMapping(path, ROOT_ID, "", ""))
    client = loose_server(backup, FOLIARN)
    offer = detect_loose(backup.context, backup.store)
    assert offer is not None

    result = run_tidy(backup.context, backup.store, client, fake_job(), offer)  # type: ignore[arg-type]

    assert (result.moved, result.skipped, result.linked) == (4, 0, 4)
    assert sorted(client.items[i]["relative_path"] for i in client.items) == sorted(
        f"foliarn/{path}" for path in FOLIARN
    )
    assert backup.store.mappings() == [FolderMapping(path, ROOT_ID, "foliarn", "")]
    conn = backup.store.connection()
    stored = {
        row["relative_path"]
        for row in conn.execute("SELECT relative_path FROM remote_server_items")
    }
    assert stored == {f"foliarn/{path}" for path in FOLIARN}
    links = conn.execute("SELECT server_path FROM remote_links").fetchall()
    assert sorted(row["server_path"] for row in links) == sorted(f"foliarn/{p}" for p in FOLIARN)
    assert conn.execute("SELECT COUNT(*) AS n FROM remote_queue").fetchone()["n"] == 0
    assert backup.context.settings.get("first_match_done", "") == "true"


def test_a_link_made_before_the_tidy_follows_the_move(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": FOLIARN})
    path = str(backup.folders["foliarn"])
    backup.store.save_mapping(FolderMapping(path, ROOT_ID, "", ""))
    client = loose_server(backup, FOLIARN)
    with backup.store.transaction() as conn:
        conn.execute(
            "INSERT INTO remote_links (track_id, item_id, item_revision, local_sha256,"
            " linked_at_utc, server_path) VALUES (?, 'item-0', 1, ?, 'now', 'd&b/a.flac')",
            ("foliarn/d&b/a.flac", client.items["item-0"]["sha256"]),
        )
    offer = detect_loose(backup.context, backup.store)
    assert offer is not None

    run_tidy(backup.context, backup.store, client, fake_job(), offer)  # type: ignore[arg-type]

    row = (
        backup.store.connection()
        .execute("SELECT server_path FROM remote_links WHERE item_id = 'item-0'")
        .fetchone()
    )
    assert row["server_path"] == "foliarn/d&b/a.flac"


def test_a_move_the_server_refuses_is_skipped_and_counted(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": FOLIARN})
    client = loose_server(backup, FOLIARN)
    client.items["taken"] = {
        **client.items["item-0"],
        "item_id": "taken",
        "relative_path": "foliarn/d&b/a.flac",
    }
    offer = detect_loose(backup.context, backup.store)
    assert offer is not None

    result = run_tidy(backup.context, backup.store, client, fake_job(), offer)  # type: ignore[arg-type]

    assert (result.moved, result.skipped) == (3, 1)
    assert client.items["item-0"]["relative_path"] == "d&b/a.flac"


def test_the_sentence_of_the_job_counts_the_moves() -> None:
    assert TidyResult(2924, 0, 2924).sentence() == (
        "2,924 songs moved into their collection on the server."
    )
    assert TidyResult(3, 1, 3).sentence() == (
        "3 songs moved into their collection on the server, 1 left where they were."
    )
