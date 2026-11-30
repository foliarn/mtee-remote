"""The waveform of a track of MTEE Remote (plan 143 D): the layer, the server's answer and the sync.

The unit tests use a fake client and a temporary database. The end-to-end tests use the real
server and two devices, as ``test_records_sync.py`` does.
"""

from __future__ import annotations

import base64
import dataclasses
from pathlib import Path
from typing import Any

import pytest
from mtee.plugins.remote import (  # pyright: ignore[reportMissingImports]
    waveforms as waveforms_module,
)
from mtee.plugins.remote.client import ApiError  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.records import (  # pyright: ignore[reportMissingImports]
    push_track_data,
    track_of_item,
)
from mtee.plugins.remote.store import RemoteStore  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.waveforms import (  # pyright: ignore[reportMissingImports]
    fetch_waveform,
    layer_of_waveform,
    waveform_of_layer,
)
from tests.plugins.remote.helpers import FakeLibrary
from tests.plugins.remote.records_helpers import make_sync_context, new_device_id
from tests.plugins.remote.test_records_sync import (
    Pair,
    fetch,
    item_of,
    share_one_track,
)
from tests.plugins.remote.test_records_sync import pair as pair
from tests.plugins.remote.test_records_sync import sources as sources

from mtee.domain.waveform import WaveformPoints
from mtee.plugins.api import TrackAnalysisData, TrackWaveform

DURATION_US = 2_000_000


def _points() -> WaveformPoints:
    count = 1200
    return WaveformPoints(
        DURATION_US,
        tuple(-(index % 90) for index in range(count)),
        tuple(index % 90 for index in range(count)),
        tuple(5 + index % 40 for index in range(count)),
    )


# -- the layer ---------------------------------------------------------------------------------
def test_the_layer_and_the_server_answer_hold_the_core_format() -> None:
    waveform = TrackWaveform(DURATION_US, _points().to_bytes())
    layer = layer_of_waveform(waveform)
    assert set(layer) == {"duration_us", "points"}
    assert base64.b64decode(layer["points"]) == waveform.points
    assert waveform_of_layer(layer) == waveform


@pytest.mark.parametrize(
    "value",
    [
        "not an object",
        {"duration_us": DURATION_US},
        {"duration_us": "2", "points": ""},
        {"duration_us": DURATION_US, "points": "@@ not base64 @@"},
    ],
)
def test_a_malformed_waveform_is_refused(value: Any) -> None:
    with pytest.raises(ValueError):
        waveform_of_layer(value)


# -- fetching the server's waveform, with a fake client ----------------------------------------
class _Server:
    """A server that answers 202 a given number of times, then the waveform (or a refusal)."""

    def __init__(self, pending: int, answer: Any = None, error: ApiError | None = None) -> None:
        self.pending = pending
        self.answer = answer
        self.error = error
        self.calls = 0

    def waveform(self, item_id: str) -> dict[str, Any] | None:
        self.calls += 1
        if self.error is not None:
            raise self.error
        if self.pending > 0:
            self.pending -= 1
            return None
        return self.answer


@pytest.fixture
def device(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    folder = tmp_path / "device"
    local = folder / "Music"
    local.mkdir(parents=True)
    context, stub = make_sync_context(folder, FakeLibrary([local], []), new_device_id())
    store = RemoteStore(context)
    track_id = "track-server"
    stub.titles[track_id] = "Server song"
    context.database.connection().execute(
        "INSERT OR IGNORE INTO tracks(track_id) VALUES (?)", (track_id,)
    )
    # The server item of the track, as a fetch records a server-only track.
    monkeypatch.setattr(waveforms_module, "_item_of", lambda _store, _track: "item-1")
    return SimpleNamespaceDevice(context=context, store=store, track_id=track_id)


@dataclasses.dataclass
class SimpleNamespaceDevice:
    context: Any
    store: RemoteStore
    track_id: str


def test_a_server_waveform_is_stored_once_it_is_computed(device: Any) -> None:
    answer = layer_of_waveform(TrackWaveform(DURATION_US, _points().to_bytes()))
    server = _Server(pending=2, answer=answer)
    done = fetch_waveform(
        device.context, device.store, server, device.track_id, pause=0, sleep=lambda _s: None
    )
    assert done is True
    assert server.calls == 3  # 202, 202, then the waveform
    stored = device.context.waveforms.read(device.track_id)
    assert stored == TrackWaveform(DURATION_US, _points().to_bytes())

    # Already stored: no request at all.
    idle = _Server(pending=0, answer=None)
    assert fetch_waveform(device.context, device.store, idle, device.track_id) is True
    assert idle.calls == 0


def test_a_server_that_does_not_know_the_song_stores_nothing(device: Any) -> None:
    refusal = ApiError(404, "not_found", "Unknown item.")
    server = _Server(pending=0, error=refusal)
    assert fetch_waveform(device.context, device.store, server, device.track_id) is False
    assert device.context.waveforms.read(device.track_id) is None


def test_a_waveform_that_is_still_computing_after_the_attempts_is_asked_again_later(
    device: Any,
) -> None:
    server = _Server(pending=10**6)
    assert (
        fetch_waveform(
            device.context, device.store, server, device.track_id, attempts=3, sleep=lambda _s: None
        )
        is False
    )
    assert server.calls == 3


# -- the push keeps a refused waveform apart from the other layers -----------------------------
class _RefusingWaveformServer:
    """A track-data store that refuses the waveform layer (as a server without the layer does)."""

    def __init__(self) -> None:
        self.puts: list[set[str]] = []

    def track_data(self, item_id: str) -> dict[str, Any]:
        del item_id
        return {}

    def put_track_data(self, item_id: str, layers: dict[str, Any]) -> dict[str, Any]:
        del item_id
        self.puts.append(set(layers))
        if "waveform" in layers:
            raise ApiError(400, "bad_request", "Unknown track data layer: waveform.")
        return {}


def test_a_refused_waveform_does_not_hold_back_the_other_layers(device: Any) -> None:
    context = device.context
    context.database.connection().execute(
        "INSERT INTO remote_links(track_id, item_id, local_sha256, linked_at_utc)"
        " VALUES (?, ?, ?, ?)",
        (device.track_id, "item-1", "0" * 64, "2026-01-01T00:00:00+00:00"),
    )
    context.track_data.write_analysis(device.track_id, TrackAnalysisData(bpm=120.0))
    context.waveforms.store(device.track_id, TrackWaveform(DURATION_US, _points().to_bytes()))
    server = _RefusingWaveformServer()

    assert push_track_data(context, device.store, server) == 1
    assert server.puts[0] == {"analysis"}  # the analysis went, in its own call
    assert {"waveform"} in server.puts  # the waveform was attempted on its own call

    # The waveform was not taken, so it is tried again on the next pass; the analysis is not sent.
    server.puts.clear()
    push_track_data(context, device.store, server)
    assert server.puts == [{"waveform"}]


# -- end to end: two devices and the real server -----------------------------------------------
def test_a_waveform_of_one_device_reaches_the_other_device_and_is_not_sent_back(
    pair: Pair,
    sources: dict[str, Path],
) -> None:
    track_id = share_one_track(pair, sources)
    item_id = item_of(pair.a, track_id)
    b_track = track_of_item(pair.b.store, item_id)
    assert b_track is not None
    pair.a.context.waveforms.store(track_id, TrackWaveform(DURATION_US, _points().to_bytes()))

    assert push_track_data(pair.a.context, pair.a.store, pair.a.client) == 1
    fetch(pair.b)
    assert pair.b.context.waveforms.read(b_track) == TrackWaveform(
        DURATION_US, _points().to_bytes()
    )
    assert push_track_data(pair.b.context, pair.b.store, pair.b.client) == 0


def test_a_server_only_song_gets_the_waveform_the_server_computes(
    pair: Pair,
    sources: dict[str, Path],
) -> None:
    track_id = share_one_track(pair, sources)
    item_id = item_of(pair.a, track_id)
    b_track = track_of_item(pair.b.store, item_id)
    assert b_track is not None
    assert pair.b.context.waveforms.read(b_track) is None

    done = fetch_waveform(
        pair.b.context, pair.b.store, pair.b.client, b_track, pause=0.2, attempts=150
    )
    assert done is True
    received = pair.b.context.waveforms.read(b_track)
    assert received is not None
    # One point per 20 ms bin, at most 1200: a short song has fewer points (as in the core).
    points = WaveformPoints.from_bytes(received.duration_us, received.points)
    assert 0 < len(points) <= 1200
    assert received.duration_us > 0
    # The received waveform is remembered as received: it is not sent back.
    assert push_track_data(pair.b.context, pair.b.store, pair.b.client) == 0
