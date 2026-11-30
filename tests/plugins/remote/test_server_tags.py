"""``ServerTracks.write_tags`` and ``ServerTracks.rename`` against the real server (plan 144 W3b).

A server-only track is edited on the server: its tags are written as a new revision, and its file
is renamed in its folder. The track source the library shows is stored again, so its title and
file name change. A second device of the same account makes the stored revision stale.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from tests.plugins.remote.conftest import RemoteServer
from tests.plugins.remote.devices import (
    Computer,
    MakeUser,
    open_computer,
    source_files,
)
from tests.plugins.remote.test_open_seekable import _item_id, _tracks

from mtee.plugins.remote.sources import (  # pyright: ignore[reportMissingImports]
    ServerTrackError,
)


@pytest.fixture(scope="module")
def sources(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    return source_files(tmp_path_factory.mktemp("server-tags-sources"))


@pytest.fixture
def computer(
    tmp_path: Path, remote_server: RemoteServer, make_user: MakeUser
) -> Iterator[Computer]:
    with open_computer(tmp_path, remote_server, make_user) as device:
        yield device


def _entry_of(device: Computer, item_id: str) -> Any:
    matches = [
        entry for entry in device.context.track_sources.list() if entry.source_key == item_id
    ]
    assert len(matches) == 1, "the server-only track is stored once"
    return matches[0]


def test_write_tags_writes_the_server_file_and_the_track_shows_the_new_title(
    computer: Computer, sources: dict[str, Path]
) -> None:
    item_id = _item_id(computer, "Tags/write.flac", sources["short"])

    _tracks(computer).write_tags(item_id, {"title": "Written here"})

    server_item = computer.client.get_item(item_id)
    assert server_item["revision"] == 2
    assert server_item["metadata"]["title"] == ["Written here"]
    assert _entry_of(computer, item_id).track.title == "Written here"


def test_write_tags_with_a_stale_revision_is_refused_and_the_track_is_unchanged(
    computer: Computer, sources: dict[str, Path]
) -> None:
    item_id = _item_id(computer, "Tags/stale.flac", sources["short"])
    # The second device changes the item first, so the revision this computer holds is stale.
    computer.peer.put_tags(item_id, 1, {"title": "Changed elsewhere"})

    with pytest.raises(ServerTrackError) as raised:
        _tracks(computer).write_tags(item_id, {"title": "Mine"})

    assert "revision" in str(raised.value)
    assert computer.client.get_item(item_id)["metadata"]["title"] == ["Changed elsewhere"]


def test_rename_renames_the_server_file_in_its_folder_and_keeps_the_extension(
    computer: Computer, sources: dict[str, Path]
) -> None:
    item_id = _item_id(computer, "Tags/rename.flac", sources["short"])

    _tracks(computer).rename(item_id, "A better name")

    server_item = computer.client.get_item(item_id)
    assert server_item["relative_path"] == "Tags/A better name.flac"
    assert _entry_of(computer, item_id).track.file_name == "A better name.flac"


def test_rename_refuses_a_name_with_a_folder_separator(
    computer: Computer, sources: dict[str, Path]
) -> None:
    item_id = _item_id(computer, "Tags/nested.flac", sources["short"])
    with pytest.raises(ServerTrackError):
        _tracks(computer).rename(item_id, "other/folder")

    assert computer.client.get_item(item_id)["relative_path"] == "Tags/nested.flac"
