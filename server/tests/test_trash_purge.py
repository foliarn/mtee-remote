"""The server trash: automatic and manual emptying, the trash days setting (milestone 144 W1c)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from conftest import MakeDevice, MakeUser
from mtee_remote import cli, clock, trash
from mtee_remote.config import Settings
from mtee_remote.db import Database
from mtee_remote.errors import ApiError
from test_uploads import Env, blob, build_env


def trash_item(env: Env, name: str, data: bytes) -> str:
    """Upload a file, trash it through the API, and return the trash id."""
    item = env.upload(name, data)
    response = env.client.post(f"/api/v1/items/{item['item_id']}/trash", headers=env.headers)
    trash_id: str = response.json()["trash_id"]
    return trash_id


def age(db: Database, trash_id: str, days: int) -> None:
    """Pretend that the entry was trashed `days` days ago."""
    when = clock.to_iso(clock.utc_now() - timedelta(days=days))
    with db.transaction() as tx:
        tx.conn.execute("UPDATE trash SET trashed_at_utc = ? WHERE trash_id = ?", (when, trash_id))


def remaining(db: Database) -> list[str]:
    rows = db.conn().execute("SELECT trash_id FROM trash ORDER BY rowid").fetchall()
    return [str(row["trash_id"]) for row in rows]


def item_state(db: Database, trash_id: str) -> str | None:
    """The state of the item that a trash entry holds, or None when the item row is gone."""
    row = (
        db.conn()
        .execute(
            "SELECT items.state FROM items JOIN trash ON trash.item_id = items.item_id"
            " WHERE trash.trash_id = ?",
            (trash_id,),
        )
        .fetchone()
    )
    return None if row is None else str(row["state"])


@pytest.fixture
def env(client: TestClient, app: Starlette, make_user: MakeUser, make_device: MakeDevice) -> Env:
    return build_env(client, app, make_user, make_device, "alice")


@pytest.fixture
def second(client: TestClient, app: Starlette, make_user: MakeUser, make_device: MakeDevice) -> Env:
    return build_env(client, app, make_user, make_device, "bob")


# -- the setting -------------------------------------------------------------------------


def test_trash_days_defaults_to_thirty_and_stores_a_whole_number(app: Starlette) -> None:
    db: Database = app.state.db
    assert trash.trash_days(db) == 30
    with db.transaction() as tx:
        assert trash.put_trash_days(tx, 0) == 0
    assert trash.trash_days(db) == 0
    with db.transaction() as tx:
        trash.put_trash_days(tx, 3650)
    assert trash.trash_days(db) == 3650


@pytest.mark.parametrize("bad", [-1, 3651, True, 7.5, "7", None])
def test_trash_days_refuses_values_out_of_range(app: Starlette, bad: Any) -> None:
    db: Database = app.state.db
    with pytest.raises(ApiError) as caught, db.transaction() as tx:
        trash.put_trash_days(tx, bad)
    assert caught.value.code == "bad_request"
    assert trash.trash_days(db) == 30


def test_a_stored_value_that_is_not_valid_falls_back_to_the_default(app: Starlette) -> None:
    db: Database = app.state.db
    for raw in ('"ten"', "-4", "99999", "true", "{not json"):
        with db.transaction() as tx:
            tx.conn.execute(
                "INSERT INTO server_settings(key, value_json) VALUES ('trash_days', ?)"
                " ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
                (raw,),
            )
        assert trash.trash_days(db) == 30, raw


# -- summary and purge by age ------------------------------------------------------------


def test_summary_counts_every_users_trash(env: Env, second: Env, app: Starlette) -> None:
    db: Database = app.state.db
    settings: Settings = app.state.settings
    assert trash.trash_summary(db, settings) == {"entries": 0, "bytes": 0, "oldest_utc": None}
    trash_item(env, "a.flac", blob(100, "a"))
    old = trash_item(second, "b.flac", blob(250, "b"))
    age(db, old, 9)
    summary = trash.trash_summary(db, settings)
    assert (summary["entries"], summary["bytes"]) == (2, 350)
    assert (
        summary["oldest_utc"]
        == db.conn().execute("SELECT MIN(trashed_at_utc) AS oldest FROM trash").fetchone()["oldest"]
    )


def test_purge_older_than_removes_only_the_old_entries_with_their_files(
    env: Env, app: Starlette
) -> None:
    db: Database = app.state.db
    settings: Settings = app.state.settings
    old = trash_item(env, "old.flac", blob(100, "old"))
    recent = trash_item(env, "new.flac", blob(200, "new"))
    age(db, old, 31)
    age(db, recent, 29)
    assert trash.purge_older_than(db, settings, days=30) == (1, 100)
    assert remaining(db) == [recent]
    assert not (env.library / ".mtee-trash" / old).exists()
    assert (env.library / ".mtee-trash" / recent / "new.flac").is_file()
    assert item_state(db, recent) == "trashed"


def test_purge_older_than_defaults_to_thirty_days(env: Env, app: Starlette) -> None:
    db: Database = app.state.db
    settings: Settings = app.state.settings
    old = trash_item(env, "old.flac", blob(100, "old"))
    age(db, old, 45)
    assert trash.purge_older_than(db, settings) == (1, 100)
    assert remaining(db) == []
    assert db.conn().execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0


def test_zero_days_purges_every_entry_and_user_id_limits_the_pass(
    env: Env, second: Env, app: Starlette
) -> None:
    db: Database = app.state.db
    settings: Settings = app.state.settings
    alice = trash_item(env, "a.flac", blob(100, "a"))
    bob = trash_item(second, "b.flac", blob(50, "b"))
    assert trash.purge_older_than(db, settings, days=0, user_id=second.user_id) == (1, 50)
    assert remaining(db) == [alice]
    assert not (second.library / ".mtee-trash" / bob).exists()
    assert (env.library / ".mtee-trash" / alice / "a.flac").is_file()
    assert trash.purge_older_than(db, settings, days=0) == (1, 100)
    assert remaining(db) == []
    assert not (env.library / ".mtee-trash" / alice).exists()


def test_an_empty_trash_and_a_negative_age(app: Starlette) -> None:
    db: Database = app.state.db
    settings: Settings = app.state.settings
    assert trash.purge_older_than(db, settings, days=0) == (0, 0)
    with pytest.raises(ApiError) as caught:
        trash.purge_older_than(db, settings, days=-1)
    assert caught.value.code == "bad_request"


# -- admin commands ----------------------------------------------------------------------


@pytest.fixture
def command_env(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """The folders of the `settings` fixture, so the command reads the database of `app`."""
    monkeypatch.setenv("MTEE_REMOTE_DATA", str(settings.data_dir))
    monkeypatch.setenv("MTEE_REMOTE_MUSIC", str(settings.music_dir))
    return settings


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, Any]]:
    code = cli.main(["admin", *args])
    return code, json.loads(capsys.readouterr().out)


def test_admin_trash_commands_answer_in_json(
    command_env: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    code, summary = run(capsys, "trash")
    assert code == 0
    assert summary == {"entries": 0, "bytes": 0, "oldest_utc": None, "auto_empty_days": 30}

    code, saved = run(capsys, "set-trash-days", "7")
    assert (code, saved["auto_empty_days"]) == (0, 7)
    assert run(capsys, "trash")[1]["auto_empty_days"] == 7

    code, answer = run(capsys, "set-trash-days", "3651")
    assert code == 1
    assert "error" in answer
    assert run(capsys, "trash")[1]["auto_empty_days"] == 7

    assert run(capsys, "empty-trash") == (0, {"purged": 0, "bytes": 0})
    assert run(capsys, "empty-trash", "--older-than", "30") == (0, {"purged": 0, "bytes": 0})
    code, answer = run(capsys, "empty-trash", "--older-than", "-1")
    assert code == 1
    assert "error" in answer


def test_admin_empty_trash_purges_the_entries_of_the_server(
    command_env: Settings,
    capsys: pytest.CaptureFixture[str],
    env: Env,
    app: Starlette,
) -> None:
    db: Database = app.state.db
    old = trash_item(env, "old.flac", blob(100, "old"))
    recent = trash_item(env, "new.flac", blob(200, "new"))
    age(db, old, 40)
    code, answer = run(capsys, "empty-trash", "--older-than", "30")
    assert (code, answer) == (0, {"purged": 1, "bytes": 100})
    assert remaining(db) == [recent]

    code, summary = run(capsys, "trash")
    assert (code, summary["entries"], summary["bytes"]) == (0, 1, 200)

    code, answer = run(capsys, "empty-trash")
    assert (code, answer) == (0, {"purged": 1, "bytes": 200})
    assert remaining(db) == []
    assert not (env.library / ".mtee-trash" / recent).exists()
