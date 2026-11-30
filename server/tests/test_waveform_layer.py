"""The track data layer `waveform` (plan 143 D): accepted, read back, other layers kept."""

from __future__ import annotations

import base64

from starlette.applications import Starlette
from starlette.testclient import TestClient

from conftest import MakeDevice, MakeUser
from test_records import TRACK_DATA, _item

WAVEFORM = {
    "duration_us": 2_000_000,
    "points": base64.b64encode(bytes(range(256)) * 24).decode("ascii"),
}


def test_a_waveform_layer_is_stored_and_read_back_beside_the_others(
    app: Starlette, client: TestClient, make_user: MakeUser, make_device: MakeDevice
) -> None:
    alice = make_user(app, "alice")
    headers = make_device(app, alice)["headers"]
    item = _item(app, alice)
    url = f"{TRACK_DATA}/{item}"

    put = client.put(url, json={"analysis": {"bpm": 120}}, headers=headers)
    assert put.status_code == 200
    put = client.put(url, json={"waveform": WAVEFORM}, headers=headers)
    assert put.status_code == 200, put.text
    layers = client.get(url, headers=headers).json()["layers"]
    assert layers["waveform"] == WAVEFORM
    assert layers["analysis"] == {"bpm": 120}

    deleted = client.put(url, json={"waveform": None}, headers=headers)
    assert deleted.status_code == 200
    assert "waveform" not in client.get(url, headers=headers).json()["layers"]
