"""`POST /api/v1/items/{id}/analyse`: analyse this song on the server first (plan 144, W2a).

The item is the caller's own present item, as for the other item routes (another user's item or a
trashed one is `not_found`). The request queues the item at the front of the server's analysis
worker and answers 202 `{item_id, status: "queued"}`; the result arrives as track data, which the
devices pull. A server with the worker switched off (`MTEE_REMOTE_ANALYSE=0`) answers 409
`analysis_disabled`.
"""

from __future__ import annotations

import anyio.to_thread
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from mtee_remote.errors import ApiError
from mtee_remote.library import store
from mtee_remote.security import auth


async def analyse_item(request: Request) -> JSONResponse:
    context = auth(request)
    item_id: str = request.path_params["item_id"]
    db = request.app.state.db

    def check() -> None:
        # Raises `not_found` for an unknown, another user's or a trashed item.
        store.get_present_item(db.conn(), context.user_id, item_id)

    await anyio.to_thread.run_sync(check)
    worker = getattr(request.app.state, "analysis", None)
    if worker is None:
        raise ApiError("analysis_disabled", "The analysis on the server is switched off.", 409)
    worker.request(context.user_id, item_id)
    return JSONResponse({"item_id": item_id, "status": "queued"}, status_code=202)


ROUTES: list[BaseRoute] = [
    Route("/api/v1/items/{item_id}/analyse", analyse_item, methods=["POST"]),
]
