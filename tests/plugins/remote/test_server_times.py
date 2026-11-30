"""The file name, folder, dates and full tags of a server item, as its source track."""

from __future__ import annotations

import json
from typing import Any

from mtee.plugins.remote.sources import (  # pyright: ignore[reportMissingImports]
    server_row,
    source_track_of,
)


def _item(**extra: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "item_id": "item-1",
        "root_id": "root-1",
        "relative_path": "Album/Disc 1/Track One.FLAC",
        "size_bytes": 4_000_000,
        "sha256": "a" * 64,
        "audio_hash": None,
        "revision": 1,
        "updated_at_utc": "2026-11-12T10:00:00+00:00",
        "mtime_utc": "2026-02-01T00:00:00+00:00",
        "created_utc": "2026-01-02T03:04:05+00:00",
    }
    item.update(extra)
    return item


def _stored(item: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    row = server_row(item)
    metadata = None if row.metadata_json is None else json.loads(row.metadata_json)
    return row.relative_path, metadata


def test_server_row_keeps_the_times_of_the_item_in_its_metadata() -> None:
    _relative, metadata = _stored(_item(metadata={"title": ["Song"]}))
    assert metadata is not None
    assert metadata["server"] == {
        "mtime_utc": "2026-02-01T00:00:00+00:00",
        "created_utc": "2026-01-02T03:04:05+00:00",
    }
    assert metadata["title"] == ["Song"]


def test_server_row_keeps_the_times_when_the_item_has_no_tags() -> None:
    _relative, metadata = _stored(_item(metadata=None))
    assert metadata == {
        "server": {
            "mtime_utc": "2026-02-01T00:00:00+00:00",
            "created_utc": "2026-01-02T03:04:05+00:00",
        }
    }


def test_server_row_without_times_or_tags_stores_no_metadata() -> None:
    item = _item(metadata=None, mtime_utc=None, created_utc=None)
    assert server_row(item).metadata_json is None


def test_source_track_of_fills_the_file_name_folder_and_dates_from_the_item() -> None:
    relative, metadata = _stored(_item(metadata={"title": ["Song"]}))
    track = source_track_of("item-1", relative, metadata)
    assert track.file_name == "Track One.FLAC"
    assert track.folder == "Album/Disc 1"
    assert track.created_utc == "2026-01-02T03:04:05+00:00"
    assert track.modified_utc == "2026-02-01T00:00:00+00:00"


def test_a_file_at_the_top_of_the_library_has_no_folder() -> None:
    track = source_track_of("i", "song.mp3", None)
    assert track.file_name == "song.mp3"
    assert track.folder == ""
    assert track.created_utc == "" and track.modified_utc == ""


def test_source_track_of_fills_the_complete_tags() -> None:
    _relative, metadata = _stored(
        _item(
            metadata={
                "title": ["Song"],
                "artist": ["Ann", "Ben"],
                "album": ["Album"],
                "genre": ["Ambient"],
                "date": ["2019-05-01"],
                "bpm": ["128"],
                "key": ["8A"],
                "track_number": ["3"],
                "comment": ["Live take"],
                "isrc": "US-RC1-76-07839",
            }
        )
    )
    track = source_track_of("item-1", "Album/Track One.FLAC", metadata)
    assert track.bpm == "128"
    assert track.key == "8A"
    assert track.comment == "Live take"
    assert track.isrc == "USRC17607839"
    assert track.year == 2019 and track.track_number == 3
    assert track.artists == ("Ann", "Ben")


def test_an_invalid_isrc_or_date_from_the_server_is_left_empty_not_refused() -> None:
    track = source_track_of(
        "i",
        "a.flac",
        {"isrc": "bogus", "server": {"created_utc": "last week", "mtime_utc": 5}},
    )
    assert track.isrc == ""
    assert track.created_utc == "" and track.modified_utc == ""
