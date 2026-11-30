"""The avatar of an account: one picture per user, kept on the server (plan 143 G).

The picture travels between the computers of the account: a device sends it when it changes, and
the others fetch it. The server keeps the bytes as they are and checks only that they are a PNG,
JPEG or WebP picture of at most 5 MB; it never decodes them. Every change adds one journal entry
`avatar` `{sha256}`, and the sha256 is the ETag of the picture.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from mtee_remote import clock, journal
from mtee_remote.db import Database
from mtee_remote.errors import ApiError

MAX_AVATAR_BYTES = 5 * 1024 * 1024
CONTENT_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
_PNG = b"\x89PNG\r\n\x1a\n"
_JPEG = b"\xff\xd8\xff"


@dataclass(frozen=True)
class Avatar:
    sha256: str
    content_type: str
    data: bytes


def sniff(data: bytes) -> str | None:
    """The content type of the picture ``data`` by its first bytes, or None for another."""
    if data.startswith(_PNG):
        return "image/png"
    if data.startswith(_JPEG):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def put_avatar(db: Database, user_id: str, content_type: str, data: bytes) -> str:
    """Store ``data`` as the avatar of ``user_id``; return its sha256.

    An unknown content type, or bytes that are not a picture of that type, is `unsupported_type`
    (415). A picture above 5 MB is `too_large` (413). The same picture again changes nothing and
    adds no journal entry.
    """
    if content_type not in CONTENT_TYPES:
        raise ApiError("unsupported_type", "The avatar must be a PNG, JPEG or WebP picture.", 415)
    if not data:
        raise ApiError("bad_request", "The avatar is empty.")
    if len(data) > MAX_AVATAR_BYTES:
        raise ApiError("too_large", "The avatar must be at most 5 MB.", 413)
    if sniff(data) != content_type:
        raise ApiError("unsupported_type", "The picture is not a PNG, JPEG or WebP image.", 415)
    sha256 = hashlib.sha256(data).hexdigest()
    with db.transaction() as tx:
        row = tx.conn.execute(
            "SELECT sha256 FROM user_avatars WHERE user_id = ?", (user_id,)
        ).fetchone()
        if row is not None and row["sha256"] == sha256:
            return sha256
        tx.conn.execute(
            "INSERT INTO user_avatars(user_id, sha256, content_type, data, updated_at_utc)"
            " VALUES (?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET"
            " sha256 = excluded.sha256, content_type = excluded.content_type,"
            " data = excluded.data, updated_at_utc = excluded.updated_at_utc",
            (user_id, sha256, content_type, data, clock.to_iso(clock.utc_now())),
        )
        journal.append(tx, user_id, "avatar", None, {"sha256": sha256})
    return sha256


def get_avatar(db: Database, user_id: str) -> Avatar | None:
    """The avatar of ``user_id``, or None when none is set."""
    row = (
        db.conn()
        .execute(
            "SELECT sha256, content_type, data FROM user_avatars WHERE user_id = ?", (user_id,)
        )
        .fetchone()
    )
    if row is None:
        return None
    return Avatar(str(row["sha256"]), str(row["content_type"]), bytes(row["data"]))
