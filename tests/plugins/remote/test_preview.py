"""The per-folder preview of the backup (plan 145): already on the server, to send, and the size.

The files are small plain files (hashed for real, SHA-256 only) and the server is the stored
catalog, so an empty server and a full one are both a table row away.
"""

from __future__ import annotations

from pathlib import Path

from tests.plugins.remote.backup_helpers import ROOT_ID, make_backup
from tests.plugins.remote.helpers import FakeJob, fake_job

from mtee.plugins.remote.preview import build_preview  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    FolderMapping,
)
from mtee.plugins.remote.tidy import detect_loose  # pyright: ignore[reportMissingImports]

FOLIARN = ["d&b/a.flac", "d&b/b.flac", "house/c.flac"]


def test_on_an_empty_server_everything_is_to_send(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": FOLIARN, "mixs": ["m1.flac"]})

    foliarn, mixs = build_preview(backup.context, backup.store, fake_job())

    assert (foliarn.name, foliarn.collection) == ("foliarn", "foliarn")
    assert (foliarn.songs, foliarn.already, foliarn.to_send) == (3, 0, 3)
    assert foliarn.bytes_to_send == sum(len(f"foliarn:{path}") for path in FOLIARN)
    assert (mixs.songs, mixs.already, mixs.to_send, mixs.moves) == (1, 0, 1, 0)


def test_on_a_full_server_the_songs_it_holds_are_recognised(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": FOLIARN})
    for index, path in enumerate(FOLIARN[:2]):
        backup.add_server_item(f"i{index}", f"foliarn/{path}", backup.contents[path])

    (foliarn,) = build_preview(backup.context, backup.store, fake_job())

    assert (foliarn.songs, foliarn.already, foliarn.to_send) == (3, 2, 1)
    assert foliarn.bytes_to_send == len("foliarn:house/c.flac")


def test_a_song_is_recognised_by_its_bytes_wherever_it_sits_in_the_collection(
    tmp_path: Path,
) -> None:
    backup = make_backup(tmp_path, {"foliarn": ["a.flac"]})
    backup.add_server_item("i0", "foliarn/elsewhere/renamed.flac", backup.contents["a.flac"])

    (foliarn,) = build_preview(backup.context, backup.store, fake_job())

    assert (foliarn.already, foliarn.to_send) == (1, 0)


def test_only_the_items_of_the_collection_count(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": ["a.flac"]})
    backup.add_server_item("i0", "vinyles/a.flac", backup.contents["a.flac"])

    (foliarn,) = build_preview(backup.context, backup.store, fake_job())

    assert (foliarn.already, foliarn.to_send) == (0, 1)


def test_songs_that_a_tidy_would_move_in_count_as_already_there(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": FOLIARN, "mixs": ["m1.flac"]})
    for index, path in enumerate(FOLIARN):
        backup.add_server_item(f"i{index}", path)
    offer = detect_loose(backup.context, backup.store)
    assert offer is not None

    foliarn, mixs = build_preview(backup.context, backup.store, fake_job(), offer=offer)

    assert (foliarn.already, foliarn.to_send, foliarn.moves) == (3, 0, 3)
    assert (mixs.already, mixs.to_send, mixs.moves) == (0, 1, 0)


def test_a_legacy_mapping_of_the_whole_root_compares_with_the_whole_root(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": FOLIARN})
    backup.store.save_mapping(FolderMapping(str(backup.folders["foliarn"]), ROOT_ID, "", ""))
    for index, path in enumerate(FOLIARN):
        backup.add_server_item(f"i{index}", path)

    (foliarn,) = build_preview(backup.context, backup.store, fake_job())

    assert (foliarn.already, foliarn.to_send) == (3, 0)


def test_a_second_copy_of_a_song_is_not_sent_twice(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": ["a.flac"]})
    copy = backup.folders["foliarn"] / "copy" / "a copy.flac"
    copy.parent.mkdir()
    copy.write_bytes(backup.contents["a.flac"])
    from tests.plugins.remote.helpers import track

    backup.library.add(track("foliarn/copy/a copy.flac", copy))

    (foliarn,) = build_preview(backup.context, backup.store, fake_job())

    assert (foliarn.songs, foliarn.to_send, foliarn.duplicates) == (2, 1, 1)


def test_only_the_asked_folders_are_compared_and_the_hashing_reports_progress(
    tmp_path: Path,
) -> None:
    backup = make_backup(tmp_path, {"foliarn": FOLIARN, "mixs": ["m1.flac"]})
    job = FakeJob()

    (mixs,) = build_preview(
        backup.context,
        backup.store,
        job,
        paths=[str(backup.folders["mixs"])],  # type: ignore[arg-type]
    )

    assert mixs.name == "mixs"
    assert job.progress == [1.0], "only the one file of the asked folder was hashed"


def test_no_server_root_known_gives_no_preview(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": FOLIARN})
    backup.context.settings.set_json("server_roots", {"roots": {}})

    assert build_preview(backup.context, backup.store, fake_job()) == []
