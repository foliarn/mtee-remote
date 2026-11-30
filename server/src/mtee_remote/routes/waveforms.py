"""`GET /api/v1/items/{id}/waveform`: the waveform of an item (plan 143 D).

The first request of an item starts the computation in a thread and answers 202 with `Retry-After`;
the next requests answer 202 until it is done, then 200 with the waveform: `item_id`, `revision`,
`duration_us`, `algorithm_version` and `points` (base64 of the core's stored bytes, see
`mtee_remote.waveforms`). A failed computation answers 422 `waveform_failed` once.
The item is the caller's own, as for the other item routes: another user's item is `not_found`.
"""

from __future__ import annotations

import base64
import logging
import threading
from pathlib import Path
from typing import Any

import anyio.to_thread
from mtee.domain.analysis import WAVEFORM_ALGORITHM_VERSION
from mtee.domain.waveform import WaveformPoints
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from mtee_remote import waveforms
from mtee_remote.db import Database
from mtee_remote.errors import ApiError
from mtee_remote.http import json_ok
from mtee_remote.library import store
from mtee_remote.paths import disk_path
from mtee_remote.security import auth
from mtee_remote.waveforms import WaveformError, Workers

log = logging.getLogger(__name__)

RETRY_AFTER_S = "2"
_REGISTRY_LOCK = threading.Lock()


def _workers(request: Request) -> Workers:
    with _REGISTRY_LOCK:
        workers: Workers | None = getattr(request.app.state, "waveform_workers", None)
        if workers is None:
            workers = Workers()
            request.app.state.waveform_workers = workers
        return workers


async def get_waveform(request: Request) -> JSONResponse:
    context = auth(request)
    item_id: str = request.path_params["item_id"]
    db = request.app.state.db
    settings = request.app.state.settings

    def lookup() -> tuple[Any, Any, Path | None]:
        conn = db.conn()
        row = store.get_present_item(conn, context.user_id, item_id)
        cached = waveforms.stored(conn, item_id, int(row["revision"]))
        if cached is not None:
            return row, cached, None
        path = disk_path(store.root_path(settings, conn, row["root_id"]), row["relative_path"])
        return row, None, path

    row, cached, path = await anyio.to_thread.run_sync(lookup)
    if cached is not None:
        return json_ok(_body(item_id, int(row["revision"]), cached))

    key = (item_id, int(row["revision"]))
    workers = _workers(request)
    failure = workers.failure(key)
    if failure is not None:
        raise ApiError("waveform_failed", failure, 422)
    assert path is not None
    if workers.start(key, lambda: _compute(db, workers, key, path)):
        log.info("Waveform of item %s computed on request.", item_id)
    return JSONResponse(
        {"status": "computing"}, status_code=202, headers={"Retry-After": RETRY_AFTER_S}
    )


def _compute(db: Database, workers: Workers, key: tuple[str, int], path: Path) -> None:
    item_id, revision = key
    try:
        points = waveforms.compute(path)
        waveforms.save(db, item_id, revision, points)
    except WaveformError as error:
        workers.finish(key, str(error))
    except Exception:
        log.exception("The waveform of an item could not be computed.")
        workers.finish(key, "The waveform could not be computed.")
    else:
        workers.finish(key)


def _body(item_id: str, revision: int, points: WaveformPoints) -> dict[str, Any]:
    return {
        "item_id": item_id,
        "revision": revision,
        "duration_us": points.duration_us,
        "algorithm_version": WAVEFORM_ALGORITHM_VERSION,
        "points": base64.b64encode(points.to_bytes()).decode("ascii"),
    }


ROUTES: list[BaseRoute] = [
    Route("/api/v1/items/{item_id}/waveform", get_waveform, methods=["GET"]),
]
