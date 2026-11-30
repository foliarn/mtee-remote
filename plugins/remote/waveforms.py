"""The waveform of a track of MTEE Remote (plan 143 D).

Two ways a track gets a waveform: a device that analysed the song sends it as the ``waveform`` track
data layer (see ``records.py``), and a server-only song without one gets the waveform the server
computes (``GET /api/v1/items/{id}/waveform``). Both are stored through ``context.waveforms``, the
core's own waveform table, so the waveform view reads them like a local one.

The layer and the server answer carry the same object: ``duration_us`` and ``points``, the base64
of the core's stored bytes (1200 records of ``<hhH``, see ``mtee.domain.waveform``).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import time
from collections.abc import Callable
from typing import Any

from mtee.plugins.api import PluginContext, TrackWaveform

from .client import ApiError, NetworkError, RemoteClient
from .store import RemoteStore

# The server answers 202 while it computes a waveform: the client asks again after this pause.
RETRY_PAUSE_S = 2.0
MAX_ATTEMPTS = 60


def layer_of_waveform(waveform: TrackWaveform) -> dict[str, Any]:
    """The JSON of a waveform: the layer value and the server's answer."""
    return {
        "duration_us": waveform.duration_us,
        "points": base64.b64encode(waveform.points).decode("ascii"),
    }


def waveform_of_layer(value: Any) -> TrackWaveform:
    """The waveform of a layer value or of a server answer; ``ValueError`` when it is not one."""
    if not isinstance(value, dict):
        raise ValueError("The waveform is not an object.")
    duration = value.get("duration_us")
    points = value.get("points")
    if type(duration) is not int or not isinstance(points, str):
        raise ValueError("The waveform is incomplete.")
    try:
        raw = base64.b64decode(points, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("The waveform points are not base64.") from None
    return TrackWaveform(duration_us=duration, points=raw)


def fetch_waveform(
    context: PluginContext,
    store: RemoteStore,
    client: RemoteClient,
    track_id: str,
    *,
    attempts: int = MAX_ATTEMPTS,
    pause: float = RETRY_PAUSE_S,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Store the server's waveform of a track that has none; return whether one is stored.

    A track that already has a waveform is left alone. The item is the link of a local track or the
    server-only track itself. The server computes the waveform on the first request and answers 202
    meanwhile, so this waits (``attempts`` times, ``pause`` seconds apart): call it from a job
    thread,
    never from the graphical thread. A refusal or a network error is logged and gives ``False``.
    The received waveform is remembered as received, so it is not sent back.
    """
    if context.waveforms.read(track_id) is not None:
        return True
    item_id = _item_of(store, track_id)
    if item_id is None:
        return False
    for _ in range(attempts):
        try:
            answer = client.waveform(item_id)
        except ApiError as error:
            context.log.warning("The server has no waveform for this song: %s", error.message)
            return False
        except NetworkError:
            return False
        if answer is not None:
            return _store_received(context, store, item_id, track_id, answer)
        sleep(pause)
    context.log.warning("The server is still computing the waveform; it is asked again later.")
    return False


def _store_received(
    context: PluginContext, store: RemoteStore, item_id: str, track_id: str, answer: dict[str, Any]
) -> bool:
    try:
        waveform = waveform_of_layer(answer)
        context.waveforms.store(track_id, waveform)
    except (ValueError, LookupError) as error:
        context.log.warning("The server's waveform was not stored: %s", error)
        return False
    _remember_received(store, item_id, layer_of_waveform(waveform))
    return True


def _remember_received(store: RemoteStore, item_id: str, value: dict[str, Any]) -> None:
    """Keep the digest of a received waveform, so it is not sent back (as ``records.digest_of``)."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO remote_track_data_sync (item_id, layer, digest) VALUES (?, ?, ?)"
            " ON CONFLICT (item_id, layer) DO UPDATE SET digest = excluded.digest",
            (item_id, "waveform", digest),
        )


def _item_of(store: RemoteStore, track_id: str) -> str | None:
    """The server item of a track: its link, or the server-only track's own item."""
    conn = store.connection()
    row = conn.execute(
        "SELECT item_id FROM remote_links WHERE track_id = ?", (track_id,)
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT item_id FROM remote_server_items WHERE source_track_id = ?", (track_id,)
        ).fetchone()
    return None if row is None else str(row["item_id"])
