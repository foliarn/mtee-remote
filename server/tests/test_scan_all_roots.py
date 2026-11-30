"""POST /api/v1/roots/scan: a user asks a rescan of their own roots, and gets 202 at once."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from conftest import MakeDevice, MakeUser
from mtee_remote import services, trash
from mtee_remote.config import Settings
from mtee_remote.watcher import root_folders
from test_scanner import add_root


@pytest.fixture
def alice(app: Starlette, make_user: MakeUser, make_device: MakeDevice) -> dict[str, Any]:
    user = make_user(app, "alice")
    return {**user, **make_device(app, user)}


@pytest.fixture
def bob(app: Starlette, make_user: MakeUser, make_device: MakeDevice) -> dict[str, Any]:
    user = make_user(app, "bob")
    return {**user, **make_device(app, user)}


def test_scan_all_needs_a_token(client: TestClient) -> None:
    assert client.post("/api/v1/roots/scan").status_code == 401


def test_scan_all_queues_only_the_callers_roots(
    client: TestClient, app: Starlette, alice: dict[str, Any], bob: dict[str, Any]
) -> None:
    music = app.state.settings.music_dir
    for name in ("rock", "jazz"):
        client.post("/api/v1/roots", json={"name": name}, headers=alice["headers"])
    client.post("/api/v1/roots", json={"name": "bobs"}, headers=bob["headers"])
    (music / "alice" / "rock" / "a.flac").write_bytes(b"a")
    (music / "alice" / "jazz" / "b.flac").write_bytes(b"b")
    (music / "bob" / "bobs" / "c.flac").write_bytes(b"c")

    response = client.post("/api/v1/roots/scan", headers=alice["headers"])
    assert (response.status_code, response.json()) == (202, {"queued": 2})
    assert app.state.library.wait_idle(60)

    alices = client.get("/api/v1/items?limit=1000", headers=alice["headers"]).json()["items"]
    assert len(alices) == 2
    assert client.get("/api/v1/items?limit=1000", headers=bob["headers"]).json()["items"] == []


def test_scan_all_with_no_roots_queues_nothing(client: TestClient, alice: dict[str, Any]) -> None:
    response = client.post("/api/v1/roots/scan", headers=alice["headers"])
    assert (response.status_code, response.json()) == (202, {"queued": 0})


def test_root_folders_lists_every_root(app: Starlette, make_user: MakeUser) -> None:
    user = make_user(app, "carol")
    root_id, folder = add_root(app, user, "rock")
    settings: Settings = app.state.settings
    assert root_folders(app.state.db, settings) == {root_id: str(folder)}


def test_purge_old_trash_uses_thirty_days(app: Starlette, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, object, int]] = []

    def fake_purge(
        db: object, settings: object, *, days: int = 0, user_id: object = None
    ) -> tuple[int, int]:
        calls.append((db, settings, days))
        return (2, 2048)

    monkeypatch.setattr(trash, "purge_older_than", fake_purge)
    result = services.purge_old_trash(app.state.db, app.state.settings)
    assert result == (2, 2048)
    assert calls == [(app.state.db, app.state.settings, 30)]


def test_purge_old_trash_follows_the_admin_setting(
    app: Starlette, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def fake_purge(
        db: object, settings: object, *, days: int = 0, user_id: object = None
    ) -> tuple[int, int]:
        calls.append(days)
        return (0, 0)

    monkeypatch.setattr(trash, "purge_older_than", fake_purge)
    with app.state.db.transaction() as tx:
        trash.put_trash_days(tx, 7)
    services.purge_old_trash(app.state.db, app.state.settings)
    assert calls == [7]

    # 0 turns the auto-empty off: nothing is purged.
    with app.state.db.transaction() as tx:
        trash.put_trash_days(tx, 0)
    assert services.purge_old_trash(app.state.db, app.state.settings) is None
    assert calls == [7]
    services.run_housekeeping(app.state.db, app.state.settings)


def test_housekeeping_thread_runs_a_pass_and_stops(
    app: Starlette, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = threading.Event()

    def fake_purge(
        db: object, settings: object, *, days: int = 0, user_id: object = None
    ) -> tuple[int, int]:
        ran.set()
        return (0, 0)

    monkeypatch.setattr(trash, "purge_older_than", fake_purge)
    housekeeping = services.Housekeeping(app.state.db, app.state.settings, first_s=0, every_s=3600)
    housekeeping.start()
    try:
        assert ran.wait(10)
    finally:
        housekeeping.stop()
