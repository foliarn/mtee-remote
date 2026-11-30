"""The duration and the technical details of a server item, as its source track (plan 143 B).

The server's item has the duration at its top level (``duration_us``); ``server_row`` merges it into
the stored metadata, so ``source_track_of`` reads it from there on every later read.
"""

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
        "relative_path": "Album/Track One.FLAC",
        "size_bytes": 4_000_000,
        "sha256": "a" * 64,
        "audio_hash": None,
        "revision": 1,
        "updated_at_utc": "2026-11-12T10:00:00+00:00",
    }
    item.update(extra)
    return item


def _stored(item: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    row = server_row(item)
    metadata = None if row.metadata_json is None else json.loads(row.metadata_json)
    return row.relative_path, metadata


def test_a_top_level_duration_alone_reaches_the_track() -> None:
    relative, metadata = _stored(
        _item(metadata={"title": ["Song"], "technical": {}}, duration_us=187_000_000)
    )
    track = source_track_of("item-1", relative, metadata)
    assert track.duration_us == 187_000_000


def test_a_metadata_duration_alone_is_kept() -> None:
    relative, metadata = _stored(
        _item(metadata={"title": ["Song"], "technical": {"duration_us": 42_000_000}})
    )
    assert source_track_of("item-1", relative, metadata).duration_us == 42_000_000


def test_the_top_level_duration_wins_over_the_metadata_one() -> None:
    relative, metadata = _stored(
        _item(
            metadata={"title": ["Song"], "technical": {"duration_us": 1_000_000}},
            duration_us=187_000_000,
        )
    )
    assert source_track_of("item-1", relative, metadata).duration_us == 187_000_000


def test_a_missing_duration_is_zero() -> None:
    relative, metadata = _stored(_item(metadata=None, duration_us=None))
    assert metadata is None
    assert source_track_of("item-1", relative, metadata).duration_us == 0


def test_the_technical_values_are_mapped_and_the_format_is_the_extension() -> None:
    relative, metadata = _stored(
        _item(
            metadata={
                "title": ["Song"],
                "technical": {
                    "codec": "flac",
                    "bitrate": 900_500,
                    "sample_rate": 96_000,
                    "bits_per_sample": 24,
                    "channels": 2,
                },
            },
            duration_us=10_000_000,
        )
    )
    track = source_track_of("item-1", relative, metadata, size_bytes=4_000_000)
    assert track.format == "flac"
    assert track.codec == "flac"
    assert track.bitrate_kbps == 900
    assert track.sample_rate_hz == 96_000
    assert track.bit_depth == 24
    assert track.channels == 2
    assert track.size_bytes == 4_000_000


def test_unknown_technical_values_stay_unknown() -> None:
    track = source_track_of("item-1", "Album/x.mp3", {"technical": {"bitrate": 0}})
    assert track.format == "mp3"
    assert track.codec == "" and track.bitrate_kbps is None
    assert track.sample_rate_hz is None and track.bit_depth is None
    assert track.channels is None and track.size_bytes is None


def test_a_size_of_zero_or_less_is_unknown() -> None:
    assert source_track_of("i", "a.flac", None, size_bytes=0).size_bytes is None
    assert source_track_of("i", "a.flac", None, size_bytes=-3).size_bytes is None
