"""Writing tags into a server file: `PUT /api/v1/items/{id}/tags` (plan 144 W3b)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from mutagen.flac import FLAC, Picture

from helpers import make_audio
from test_uploads import Env, error_code, sha
from test_uploads import env as env
from test_uploads import other as other

COVER = b"\x89PNG\r\n\x1a\n" + b"cover-bytes" * 50


def put_tags(env: Env, item_id: str, base_revision: int, changes: dict[str, Any]) -> Any:
    return env.client.put(
        f"/api/v1/items/{item_id}/tags",
        json={"base_revision": base_revision, "changes": changes},
        headers=env.headers,
    )


@pytest.fixture
def tagged_item(env: Env, tmp_path: Path) -> dict[str, Any]:
    """A FLAC with a title, a comment, an unknown tag and a cover, uploaded as an item."""
    path = make_audio(tmp_path / "src" / "song.flac", "flac", seconds=1.0, title="Old title")
    flac = FLAC(path)
    flac["comment"] = "keep me"
    flac["mystery"] = "unknown tag"
    picture = Picture()
    picture.type = 3
    picture.mime = "image/png"
    picture.data = COVER
    flac.add_picture(picture)
    flac.save()
    item: dict[str, Any] = env.upload("rock/song.flac", path.read_bytes())
    return item


def test_put_tags_writes_the_title_and_keeps_the_rest(
    env: Env, tagged_item: dict[str, Any]
) -> None:
    before = env.folder / tagged_item["relative_path"]
    old_bytes = before.read_bytes()
    response = put_tags(
        env, tagged_item["item_id"], tagged_item["revision"], {"title": "New title"}
    )
    assert response.status_code == 200, response.text
    item = response.json()["item"]
    assert (item["revision"], item["size_bytes"]) == (2, before.stat().st_size)
    assert item["sha256"] == sha(before.read_bytes())
    assert item["metadata"]["title"] == ["New title"]

    flac = FLAC(before)
    assert flac["title"] == ["New title"]
    assert flac["comment"] == ["keep me"]
    assert flac["mystery"] == ["unknown tag"]
    assert [picture.data for picture in flac.pictures] == [COVER]

    # The old version is in the server trash, byte for byte, and the swap is journalled.
    trashed = list((env.library / ".mtee-trash").rglob("song.flac"))
    assert [path.read_bytes() for path in trashed] == [old_bytes]
    assert env.kinds() == ["added", "replaced"]
    assert env.payloads("replaced")[-1]["revision"] == 2
    assert not list((env.library / ".mtee-tmp" / "uploads").glob("*.tags*"))
    assert len(env.trash_entries()) == 1


def test_a_stale_revision_is_a_conflict_and_nothing_changes(
    env: Env, tagged_item: dict[str, Any]
) -> None:
    path = env.folder / tagged_item["relative_path"]
    before = path.read_bytes()
    response = put_tags(env, tagged_item["item_id"], 7, {"title": "Late"})
    assert response.status_code == 409
    assert error_code(response) == "conflict"
    assert path.read_bytes() == before
    assert env.trash_entries() == []


def test_another_users_item_is_not_found(env: Env, other: Env, tagged_item: dict[str, Any]) -> None:
    response = put_tags(other, tagged_item["item_id"], tagged_item["revision"], {"title": "Mine"})
    assert response.status_code == 404
    assert error_code(response) == "not_found"


def test_a_field_that_is_not_editable_is_refused(env: Env, tagged_item: dict[str, Any]) -> None:
    response = put_tags(env, tagged_item["item_id"], 1, {"nonsense": "x"})
    assert response.status_code == 400
    assert error_code(response) == "bad_request"


def test_a_value_that_is_not_text_is_refused(env: Env, tagged_item: dict[str, Any]) -> None:
    response = env.client.put(
        f"/api/v1/items/{tagged_item['item_id']}/tags",
        content=json.dumps({"base_revision": 1, "changes": {"title": 5}}),
        headers={**env.headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 400


def test_the_hash_is_recomputed_for_the_new_file(env: Env, tagged_item: dict[str, Any]) -> None:
    response = put_tags(env, tagged_item["item_id"], 1, {"title": "Hashed"})
    item = response.json()["item"]
    assert item["hash_state"] == "pending"
    assert item["sha256"] == sha((env.folder / item["relative_path"]).read_bytes())
