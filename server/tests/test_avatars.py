"""The avatar of an account (plan 143 G): put and get, the ETag, the refusals and the journal."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from starlette.applications import Starlette
from starlette.testclient import TestClient

from conftest import MakeDevice, MakeUser

AVATAR = "/api/v1/records/avatar"
PNG = b"\x89PNG\r\n\x1a\n" + b"png-picture-bytes"
JPEG = b"\xff\xd8\xff\xe0" + b"jpeg-picture-bytes"
WEBP = b"RIFF" + b"\x10\x00\x00\x00" + b"WEBP" + b"webp-picture-bytes"


def _journal(app: Starlette, user: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    rows = (
        app.state.db.conn()
        .execute(
            "SELECT payload_json FROM journal WHERE user_id = ? AND kind = ? ORDER BY seq",
            (user["user_id"], kind),
        )
        .fetchall()
    )
    return [json.loads(row["payload_json"]) for row in rows]


def test_put_then_get_returns_the_bytes_with_their_type_and_etag(
    app: Starlette, client: TestClient, make_user: MakeUser, make_device: MakeDevice
) -> None:
    alice = make_user(app, "alice")
    device = make_device(app, alice, name="A")

    put = client.put(
        AVATAR, content=PNG, headers={**device["headers"], "Content-Type": "image/png"}
    )
    assert put.status_code == 200
    sha = hashlib.sha256(PNG).hexdigest()
    assert put.json() == {"sha256": sha}

    got = client.get(AVATAR, headers=device["headers"])
    assert got.status_code == 200
    assert got.content == PNG
    assert got.headers["content-type"] == "image/png"
    assert got.headers["etag"] == f'"{sha}"'


def test_get_answers_304_when_the_caller_holds_the_picture(
    app: Starlette, client: TestClient, make_user: MakeUser, make_device: MakeDevice
) -> None:
    alice = make_user(app, "alice")
    device = make_device(app, alice)
    client.put(AVATAR, content=JPEG, headers={**device["headers"], "Content-Type": "image/jpeg"})
    etag = f'"{hashlib.sha256(JPEG).hexdigest()}"'

    same = client.get(AVATAR, headers={**device["headers"], "If-None-Match": etag})
    assert same.status_code == 304
    assert same.content == b""


def test_get_is_404_when_no_avatar_is_set(
    app: Starlette, client: TestClient, make_user: MakeUser, make_device: MakeDevice
) -> None:
    alice = make_user(app, "alice")
    device = make_device(app, alice)

    response = client.get(AVATAR, headers=device["headers"])
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_a_new_picture_replaces_the_old_and_adds_a_journal_entry(
    app: Starlette, client: TestClient, make_user: MakeUser, make_device: MakeDevice
) -> None:
    alice = make_user(app, "alice")
    device = make_device(app, alice)
    headers = device["headers"]

    client.put(AVATAR, content=PNG, headers={**headers, "Content-Type": "image/png"})
    client.put(AVATAR, content=WEBP, headers={**headers, "Content-Type": "image/webp"})
    got = client.get(AVATAR, headers=headers)
    assert got.content == WEBP
    assert got.headers["content-type"] == "image/webp"
    assert _journal(app, alice, "avatar") == [
        {"sha256": hashlib.sha256(PNG).hexdigest()},
        {"sha256": hashlib.sha256(WEBP).hexdigest()},
    ]


def test_the_same_picture_again_adds_no_journal_entry(
    app: Starlette, client: TestClient, make_user: MakeUser, make_device: MakeDevice
) -> None:
    alice = make_user(app, "alice")
    device = make_device(app, alice)
    headers = {**device["headers"], "Content-Type": "image/png"}

    client.put(AVATAR, content=PNG, headers=headers)
    again = client.put(AVATAR, content=PNG, headers=headers)
    assert again.status_code == 200
    assert len(_journal(app, alice, "avatar")) == 1


def test_a_picture_that_is_not_of_the_declared_type_is_refused(
    app: Starlette, client: TestClient, make_user: MakeUser, make_device: MakeDevice
) -> None:
    alice = make_user(app, "alice")
    device = make_device(app, alice)
    headers = device["headers"]

    wrong_type = client.put(AVATAR, content=PNG, headers={**headers, "Content-Type": "image/jpeg"})
    assert wrong_type.status_code == 415
    assert wrong_type.json()["error"]["code"] == "unsupported_type"

    not_a_picture = client.put(
        AVATAR, content=b"GIF89a-not-kept", headers={**headers, "Content-Type": "image/png"}
    )
    assert not_a_picture.status_code == 415

    unknown = client.put(AVATAR, content=PNG, headers={**headers, "Content-Type": "image/gif"})
    assert unknown.status_code == 415

    empty = client.put(AVATAR, content=b"", headers={**headers, "Content-Type": "image/png"})
    assert empty.status_code == 400

    assert client.get(AVATAR, headers=headers).status_code == 404
    assert _journal(app, alice, "avatar") == []


def test_a_picture_above_5_mb_is_refused_before_it_is_kept(
    app: Starlette, client: TestClient, make_user: MakeUser, make_device: MakeDevice
) -> None:
    alice = make_user(app, "alice")
    device = make_device(app, alice)
    too_big = PNG + b"0" * (5 * 1024 * 1024)

    response = client.put(
        AVATAR, content=too_big, headers={**device["headers"], "Content-Type": "image/png"}
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "too_large"
    assert client.get(AVATAR, headers=device["headers"]).status_code == 404


def test_the_avatar_is_scoped_to_its_user(
    app: Starlette, client: TestClient, make_user: MakeUser, make_device: MakeDevice
) -> None:
    alice = make_user(app, "alice")
    bob = make_user(app, "bob")
    alice_device = make_device(app, alice)
    bob_device = make_device(app, bob)

    client.put(
        AVATAR, content=PNG, headers={**alice_device["headers"], "Content-Type": "image/png"}
    )

    assert client.get(AVATAR, headers=bob_device["headers"]).status_code == 404
    assert _journal(app, bob, "avatar") == []
    assert client.get(AVATAR, headers=alice_device["headers"]).content == PNG


def test_the_avatar_needs_a_device_token(app: Starlette, client: TestClient) -> None:
    assert client.get(AVATAR).status_code == 401
    assert client.put(AVATAR, content=PNG, headers={"Content-Type": "image/png"}).status_code == 401
