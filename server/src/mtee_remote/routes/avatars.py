"""`GET` and `PUT /api/v1/records/avatar`: the avatar of the account (plan 143 G).

The rules live in `mtee_remote/avatars.py`. The picture is sent as its bytes, with its own
`Content-Type`; `GET` answers its sha256 as the ETag, 304 when the caller already holds it, and 404
when no avatar is set. Every route works on the caller's own avatar.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import anyio.to_thread
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from mtee_remote import avatars
from mtee_remote.db import Database
from mtee_remote.errors import ApiError
from mtee_remote.http import json_ok
from mtee_remote.security import auth


async def _bounded_body(request: Request) -> bytes:
    """The body of the request, refused (413) as soon as it is above the avatar size limit."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > avatars.MAX_AVATAR_BYTES:
        raise ApiError("too_large", "The avatar must be at most 5 MB.", 413)
    chunks: list[bytes] = []
    size = 0
    stream: AsyncIterator[bytes] = request.stream()
    async for chunk in stream:
        size += len(chunk)
        if size > avatars.MAX_AVATAR_BYTES:
            raise ApiError("too_large", "The avatar must be at most 5 MB.", 413)
        chunks.append(chunk)
    return b"".join(chunks)


async def get_avatar(request: Request) -> Response:
    context = auth(request)
    db: Database = request.app.state.db

    def work() -> avatars.Avatar | None:
        return avatars.get_avatar(db, context.user_id)

    avatar = await anyio.to_thread.run_sync(work)
    if avatar is None:
        raise ApiError("not_found", "No avatar is set.")
    etag = f'"{avatar.sha256}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(avatar.data, media_type=avatar.content_type, headers={"ETag": etag})


async def put_avatar(request: Request) -> JSONResponse:
    """`PUT /api/v1/records/avatar`, body = the picture; answers `{sha256}`."""
    context = auth(request)
    content_type = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    data = await _bounded_body(request)
    db: Database = request.app.state.db

    def work() -> str:
        return avatars.put_avatar(db, context.user_id, content_type, data)

    return json_ok({"sha256": await anyio.to_thread.run_sync(work)})


ROUTES: list[BaseRoute] = [
    Route("/api/v1/records/avatar", get_avatar, methods=["GET"]),
    Route("/api/v1/records/avatar", put_avatar, methods=["PUT"]),
]
