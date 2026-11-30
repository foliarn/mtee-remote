"""The folder suggestion (plan 141): votes of the server rows against a watched folder's tracks.

No server is needed: the server rows are written by hand into the plugin's table, and the local
library is the fake one, with no file behind its tracks (only the paths are compared).
"""

from __future__ import annotations

from pathlib import Path

from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    RemoteStore,
    ServerRow,
    upsert_server_item,
)
from mtee.plugins.remote.suggest import (  # pyright: ignore[reportMissingImports]
    strong,
    suggest_mappings,
)
from tests.plugins.remote.helpers import FakeLibrary, make_context, track

from mtee.plugins.api import PluginContext

TRACKS = [f"Rock/A/{number}.flac" for number in range(1, 13)]


def library_of(
    tmp_path: Path, relatives: list[str], roots: list[Path] | None = None
) -> PluginContext:
    """A fake library with one watched folder ``Music`` (or ``roots``) holding ``relatives``."""
    music = tmp_path / "Music"
    folders = roots if roots is not None else [music]
    tracks = [track(f"t{index}", music / relative) for index, relative in enumerate(relatives)]
    return make_context(tmp_path / "plugin", FakeLibrary(folders, tracks))


def add_server_rows(store: RemoteStore, root_id: str, paths: list[str]) -> None:
    with store.transaction() as conn:
        for index, relative in enumerate(paths):
            upsert_server_item(
                conn,
                ServerRow(
                    item_id=f"{root_id}-{index}",
                    root_id=root_id,
                    relative_path=relative,
                    size_bytes=1,
                    sha256="0" * 64,
                    audio_hash=None,
                    revision=1,
                    metadata_json=None,
                    updated_at_utc="2026-11-12T00:00:00Z",
                ),
            )


def test_the_prefix_of_the_matching_server_folder_is_suggested(tmp_path: Path) -> None:
    context = library_of(tmp_path, TRACKS)
    store = RemoteStore(context)
    add_server_rows(store, "root-1", [f"music/{relative}" for relative in TRACKS])

    (suggestion,) = suggest_mappings(context, store)

    assert suggestion.root_id == "root-1"
    assert suggestion.server_subpath == "music"
    assert suggestion.votes == 12
    assert suggestion.sample == 12
    assert suggestion.share == 1.0
    assert suggestion.local_name == "Music"
    assert strong([suggestion]) == [suggestion]


def test_fewer_than_ten_votes_is_no_suggestion(tmp_path: Path) -> None:
    context = library_of(tmp_path, TRACKS)
    store = RemoteStore(context)
    add_server_rows(store, "root-1", [f"music/{relative}" for relative in TRACKS[:5]])

    assert suggest_mappings(context, store) == []


def test_a_folder_whose_tracks_match_nothing_has_no_suggestion(tmp_path: Path) -> None:
    context = library_of(tmp_path, TRACKS)
    store = RemoteStore(context)
    add_server_rows(store, "root-1", [f"music/Other/{number}.flac" for number in range(1, 13)])

    assert suggest_mappings(context, store) == []


def test_the_better_of_two_roots_wins(tmp_path: Path) -> None:
    context = library_of(tmp_path, TRACKS)
    store = RemoteStore(context)
    add_server_rows(store, "root-1", [f"music/{relative}" for relative in TRACKS])
    add_server_rows(store, "root-2", [f"other/{relative}" for relative in TRACKS[:10]])

    (suggestion,) = suggest_mappings(context, store)

    assert (suggestion.root_id, suggestion.server_subpath, suggestion.votes) == (
        "root-1",
        "music",
        12,
    )


def test_names_match_in_any_case_and_the_server_spelling_of_the_prefix_is_kept(
    tmp_path: Path,
) -> None:
    context = library_of(tmp_path, TRACKS)
    store = RemoteStore(context)
    add_server_rows(store, "root-1", [f"MUSIC/ROCK/a/{number}.FLAC" for number in range(1, 13)])

    (suggestion,) = suggest_mappings(context, store)

    assert suggestion.server_subpath == "MUSIC"
    assert suggestion.votes == 12


def test_a_server_root_path_with_no_prefix_is_suggested_as_the_whole_root(tmp_path: Path) -> None:
    context = library_of(tmp_path, TRACKS)
    store = RemoteStore(context)
    add_server_rows(store, "root-1", list(TRACKS))

    (suggestion,) = suggest_mappings(context, store)

    assert suggestion.server_subpath == ""
    assert suggestion.votes == 12


def test_strong_keeps_only_the_shares_at_or_above_the_threshold(tmp_path: Path) -> None:
    context = library_of(tmp_path, TRACKS)
    store = RemoteStore(context)
    # Twelve local tracks; the server has ten of them under "music", so the share is 10/12.
    add_server_rows(store, "root-1", [f"music/{relative}" for relative in TRACKS[:10]])

    (suggestion,) = suggest_mappings(context, store)

    assert suggestion.votes == 10
    assert strong([suggestion]) == [suggestion]
    assert strong([suggestion], threshold=0.9) == []
