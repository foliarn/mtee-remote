"""Backup by library folder (plan 145): the collection names, ticking, and the New mark.

The rules run over the plugin's own tables and the fake library; no server is needed. The
migration that gave a mapping its local subfolder (plan 129.1) is kept: old mappings stay valid.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from tests.plugins.remote.backup_helpers import ROOT_ID, make_backup
from tests.plugins.remote.conftest import PLUGIN_DIR

from mtee.persistence.database import Database, discover_migrations
from mtee.plugins.api import PluginContext
from mtee.plugins.remote.folders import (  # pyright: ignore[reportMissingImports]
    backup_folders,
    backup_is_on,
    clean_subpath,
    folder_name,
    mark_seen,
    music_root_id,
    plan_ticks,
    seen_root_ids,
    unique_name,
    untick_folder,
)
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    FolderMapping,
    RemoteStore,
)


def test_backup_is_off_by_default_and_every_folder_is_unticked(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"Music": ["a.flac"], "mixs": ["b.flac"]})

    rows = backup_folders(backup.context, backup.store)

    assert backup_is_on(backup.store) is False
    assert [(row.name, row.collection, row.ticked) for row in rows] == [
        ("Music", "Music", False),
        ("mixs", "mixs", False),
    ]
    assert [row.server_text for row in rows] == ["music/Music", "music/mixs"]


def test_two_folders_with_one_name_get_a_suffix(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"a/Music": ["x.flac"], "b/Music": ["y.flac"], "c/Music": []})

    rows = backup_folders(backup.context, backup.store)

    assert [row.collection for row in rows] == ["Music", "Music 2", "Music 3"]


def test_a_name_that_another_mapping_holds_is_taken(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"a/Music": ["x.flac"], "b/Music": ["y.flac"]})
    backup.store.save_mapping(FolderMapping(str(backup.folders["b/Music"]), ROOT_ID, "Music", ""))

    first, second = backup_folders(backup.context, backup.store)

    assert (first.ticked, first.collection) == (False, "Music 2")
    assert (second.ticked, second.collection, second.legacy) == (True, "Music", False)


def test_ticking_plans_one_mapping_per_folder_and_writes_nothing(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"a/Music": ["x.flac"], "b/Music": ["y.flac"], "mixs": []})
    paths = [str(backup.folders["a/Music"]), str(backup.folders["b/Music"])]

    plan = plan_ticks(backup.context, backup.store, paths)

    assert plan == [
        FolderMapping(paths[0], ROOT_ID, "Music", ""),
        FolderMapping(paths[1], ROOT_ID, "Music 2", ""),
    ]
    assert backup.store.mappings() == []


def test_a_folder_ticked_already_is_left_out_of_the_plan(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"Music": ["x.flac"]})
    path = str(backup.folders["Music"])
    backup.store.save_mapping(FolderMapping(path, ROOT_ID, "Music", ""))

    assert plan_ticks(backup.context, backup.store, [path]) == []


def test_ticking_refuses_a_path_that_is_not_a_library_folder(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"Music": []})

    with pytest.raises(ValueError, match="no longer a folder of the library"):
        plan_ticks(backup.context, backup.store, [str(tmp_path / "elsewhere")])


def test_ticking_needs_a_known_server_root(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"Music": []})
    backup.context.settings.set_json("server_roots", {"roots": {}})

    with pytest.raises(ValueError, match="Connect to the server first"):
        plan_ticks(backup.context, backup.store, [str(backup.folders["Music"])])


def test_unticking_removes_only_the_mapping(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"Music": ["x.flac"]})
    path = str(backup.folders["Music"])
    backup.store.save_mapping(FolderMapping(path, ROOT_ID, "Music", ""))
    backup.add_server_item("item-1", "Music/x.flac")
    with backup.store.transaction() as conn:
        conn.execute(
            "INSERT INTO remote_links (track_id, item_id, item_revision, local_sha256,"
            " linked_at_utc, server_path) VALUES ('Music/x.flac', 'item-1', 1, 'abc', 'now',"
            " 'Music/x.flac')"
        )

    untick_folder(backup.store, path)

    conn = backup.store.connection()
    assert backup.store.mappings() == []
    assert conn.execute("SELECT COUNT(*) AS n FROM remote_links").fetchone()["n"] == 1
    assert conn.execute("SELECT COUNT(*) AS n FROM remote_server_items").fetchone()["n"] == 1


def test_no_folder_is_new_until_the_backup_was_offered(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"Music": []})

    assert seen_root_ids(backup.context) is None
    assert [row.new for row in backup_folders(backup.context, backup.store)] == [False]


def test_a_folder_added_after_the_offer_is_new_until_ticked_or_shown(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"Music": []})
    mark_seen(backup.context)
    added = backup.library.add_root(tmp_path / "library" / "vinyles")

    rows = backup_folders(backup.context, backup.store)
    assert [(row.name, row.new) for row in rows] == [("Music", False), ("vinyles", True)]

    mark_seen(backup.context)
    assert [row.new for row in backup_folders(backup.context, backup.store)] == [False, False]
    assert seen_root_ids(backup.context) == {"local-0", added.root_id}


def test_a_new_folder_that_is_ticked_is_not_new(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"Music": []})
    mark_seen(backup.context)
    added = backup.library.add_root(tmp_path / "library" / "vinyles")
    backup.store.save_mapping(FolderMapping(str(added.path), ROOT_ID, "vinyles", ""))

    assert [row.new for row in backup_folders(backup.context, backup.store)] == [False, False]


def test_a_mapping_of_the_whole_root_is_legacy_until_the_tidy(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"foliarn": ["a.flac"], "mixs": []})
    backup.store.save_mapping(FolderMapping(str(backup.folders["foliarn"]), ROOT_ID, "", ""))

    foliarn, mixs = backup_folders(backup.context, backup.store)

    assert (foliarn.ticked, foliarn.legacy, foliarn.collection) == (True, True, "")
    assert foliarn.server_text == "music"
    assert (mixs.ticked, mixs.legacy, mixs.collection) == (False, False, "mixs")


def test_the_music_root_is_the_only_root_or_the_one_named_music(tmp_path: Path) -> None:
    backup = make_backup(tmp_path, {"Music": []})
    assert music_root_id(backup.context, backup.store) == ROOT_ID

    backup.context.settings.set_json(
        "server_roots", {"roots": {"r-b": "Other", "r-a": "Music", "r-c": "Zed"}}
    )
    assert music_root_id(backup.context, backup.store) == "r-a"

    backup.context.settings.set_json("server_roots", {"roots": {"r-b": "Other", "r-c": "Zed"}})
    assert music_root_id(backup.context, backup.store) == "r-b"

    backup.context.settings.set_json("server_roots", {"roots": {}})
    assert music_root_id(backup.context, backup.store) is None


def test_the_name_of_a_folder_and_the_numbered_names() -> None:
    assert folder_name(Path("C:/Users/x/Music")) == "Music"
    assert folder_name("D:\\") == "D"
    assert unique_name("Music", set()) == "Music"
    assert unique_name("Music", {"music", "music 2"}) == "Music 3"


def test_a_subpath_is_cleaned_or_refused() -> None:
    assert clean_subpath(" Jazz\\Baile/ ") == "Jazz/Baile"
    assert clean_subpath("/ ") == ""
    with pytest.raises(ValueError, match="must not contain"):
        clean_subpath("../elsewhere")


def test_the_migration_keeps_existing_mappings_with_an_empty_local_subpath(
    tmp_path: Path,
) -> None:
    migrations = discover_migrations(PLUGIN_DIR / "remote" / "migrations")
    names = [migration.file_name for migration in migrations]
    (index,) = [at for at, name in enumerate(names) if name.startswith("006_local_subpath")]
    database = Database(tmp_path / "mtee.sqlite3")
    database.migrate()
    # A database as the plugin left it before this milestone: migrations 001 to 005 only.
    database.migrate_plugin("remote", migrations[:index])
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO remote_mappings (local_root_path, server_root_id, server_subpath)"
            " VALUES (?, ?, ?)",
            (str(tmp_path / "Music"), "root-1", "Incoming"),
        )

    database.migrate_plugin("remote", migrations)

    store = RemoteStore(cast(PluginContext, SimpleNamespace(database=database)))
    assert store.mappings() == [FolderMapping(str(tmp_path / "Music"), "root-1", "Incoming", "")]
    database.close()
