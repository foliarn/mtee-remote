"""The songs only the server has (plan 145): listed by collection, and the folder a download needs.

The stored catalog is written by hand (a row with a ``source_track_id`` is a remote-only song).
The download itself is ``offload.download_tracks``, tested with a real server in ``test_offload``.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest
from tests.plugins.remote.backup_helpers import ROOT_ID, Backup, make_backup

from mtee.plugins.api import CapabilityUnavailableError
from mtee.plugins.remote.remote_only import (  # pyright: ignore[reportMissingImports]
    FolderError,
    collection_of,
    collection_track_ids,
    make_collection_folder,
    prepare_folders,
    remote_only_collections,
    remote_only_songs,
)
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    FolderMapping,
)


def remote_only(backup: Backup, item_id: str, path: str) -> None:
    """A catalog item with no local file: its row names a server-only track."""
    backup.add_server_item(item_id, path, path.encode())
    with backup.store.transaction() as conn:
        conn.execute(
            "UPDATE remote_server_items SET source_track_id = ? WHERE item_id = ?",
            (f"track-{item_id}", item_id),
        )


@pytest.fixture
def backup(tmp_path: Path) -> Backup:
    backup = make_backup(tmp_path, {"foliarn": ["a.flac"]})
    backup.store.save_mapping(FolderMapping(str(backup.folders["foliarn"]), ROOT_ID, "foliarn", ""))
    remote_only(backup, "f1", "foliarn/d&b/freed.flac")
    remote_only(backup, "v1", "vinyles/garage/one.flac")
    remote_only(backup, "v2", "vinyles/garage/two.flac")
    remote_only(backup, "v3", "vinyles/jungle/three.flac")
    backup.add_server_item("linked", "foliarn/a.flac", backup.contents["a.flac"])
    return backup


def test_the_collection_of_a_path_is_its_top_folder() -> None:
    assert collection_of("vinyles/garage/one.flac") == "vinyles"
    assert collection_of("loose.flac") == ""


def test_the_remote_only_songs_are_counted_by_collection(backup: Backup) -> None:
    collections = remote_only_collections(backup.store)

    assert [(item.name, item.songs, item.folder_ready) for item in collections] == [
        ("foliarn", 1, True),
        ("vinyles", 3, False),
    ]
    vinyles = collections[1]
    assert vinyles.size_bytes == sum(
        len(path)
        for path in (
            "vinyles/garage/one.flac",
            "vinyles/garage/two.flac",
            "vinyles/jungle/three.flac",
        )
    )
    assert vinyles.new_folder == "vinyles"
    assert collections[0].new_folder == ""


def test_a_song_with_a_local_file_is_not_remote_only(backup: Backup) -> None:
    names = [item.name for item in remote_only_collections(backup.store)]

    assert "foliarn" in names
    songs = remote_only_songs(backup.store, "foliarn")
    assert [song["name"] for song in songs] == ["freed.flac"], "a.flac has its local track"


def test_the_songs_of_a_collection_are_listed_by_path_with_a_page(backup: Backup) -> None:
    songs = remote_only_songs(backup.store, "vinyles", limit=2)

    assert [song["path"] for song in songs] == [
        "vinyles/garage/one.flac",
        "vinyles/garage/two.flac",
    ]
    assert songs[0]["trackId"] == "track-v1" and songs[0]["name"] == "one.flac"
    rest = remote_only_songs(backup.store, "vinyles", limit=2, offset=2)
    assert [song["name"] for song in rest] == ["three.flac"]


def test_a_collection_downloads_every_one_of_its_tracks(backup: Backup) -> None:
    assert collection_track_ids(backup.store, "vinyles") == ["track-v1", "track-v2", "track-v3"]
    assert collection_track_ids(backup.store, "nothing") == []


def test_a_collection_with_no_folder_gets_one_next_to_the_first_ticked_folder(
    backup: Backup,
) -> None:
    created = prepare_folders(backup.context, backup.store, ["track-v1", "track-v3"])

    expected = backup.folders["foliarn"].parent / "vinyles"
    assert created == [str(expected)]
    assert expected.is_dir()
    assert FolderMapping(str(expected), ROOT_ID, "vinyles", "") in backup.store.mappings()
    assert [str(root.path) for root in backup.library.roots()][-1] == str(expected)
    assert remote_only_collections(backup.store)[1].folder_ready is True


def test_a_collection_that_a_mapping_holds_needs_no_folder(backup: Backup) -> None:
    assert prepare_folders(backup.context, backup.store, ["track-f1"]) == []
    assert len(backup.library.roots()) == 1


def test_the_first_library_folder_is_the_anchor_when_none_is_ticked(
    tmp_path: Path,
) -> None:
    backup = make_backup(tmp_path, {"a/Music": [], "b/Other": []})
    remote_only(backup, "v1", "vinyles/one.flac")

    created = prepare_folders(backup.context, backup.store, ["track-v1"])

    assert created == [str(tmp_path / "library" / "a" / "vinyles")]


def test_a_folder_of_the_same_name_that_is_mapped_already_gets_a_suffix(backup: Backup) -> None:
    other = backup.library.add_root(backup.folders["foliarn"].parent / "vinyles")
    backup.store.save_mapping(FolderMapping(str(other.path), ROOT_ID, "elsewhere", ""))

    path = make_collection_folder(backup.context, backup.store, ROOT_ID, "vinyles")

    assert Path(path).name == "vinyles 2"


def test_songs_at_the_root_of_the_server_cannot_get_a_folder(backup: Backup) -> None:
    with pytest.raises(FolderError, match="Tidy the server in Sync first"):
        make_collection_folder(backup.context, backup.store, ROOT_ID, "")


def test_a_core_without_add_root_gives_a_clear_error(backup: Backup) -> None:
    class Plain:
        """A library without ``add_root`` (a core older than plan 145)."""

        def roots(self) -> list[Any]:
            return backup.library.roots()

    context = dataclasses.replace(backup.context, library=Plain())  # type: ignore[arg-type]

    with pytest.raises(FolderError, match="cannot add a library folder"):
        make_collection_folder(context, backup.store, ROOT_ID, "vinyles")
    assert backup.store.mappings() == [
        FolderMapping(str(backup.folders["foliarn"]), ROOT_ID, "foliarn", "")
    ]


def test_a_capability_that_is_not_available_gives_the_same_error(backup: Backup) -> None:
    class Unavailable:
        def roots(self) -> list[Any]:
            return backup.library.roots()

        def add_root(self, path: Path) -> None:
            raise CapabilityUnavailableError("add_root")

    context = dataclasses.replace(backup.context, library=Unavailable())  # type: ignore[arg-type]

    with pytest.raises(FolderError, match="cannot add a library folder"):
        make_collection_folder(context, backup.store, ROOT_ID, "vinyles")


def test_invalid_characters_of_a_collection_name_are_replaced(backup: Backup) -> None:
    path = make_collection_folder(backup.context, backup.store, ROOT_ID, 'a:b?"c')

    assert Path(path).name == "a_b__c"
