"""Metadata of the server's items: a move while hashing, the repair command, the ffprobe duration
fallback and the dates in the item JSON (plan 144, W1a)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import pytest
from mtee.domain.metadata import MetadataSnapshot
from mtee.services.metadata_reader import MetadataReader
from starlette.applications import Starlette

from conftest import MakeUser
from helpers import make_audio
from mtee_remote import cli, clock
from mtee_remote.config import Settings
from mtee_remote.db import Database
from mtee_remote.ids import new_id
from mtee_remote.library import hashing, scanner, store


@dataclass
class Root:
    db: Database
    settings: Settings
    user_id: str
    root_id: str
    folder: Path

    def scan(self) -> scanner.ScanResult:
        return scanner.scan_root(self.db, self.settings, self.root_id)

    def hash_all(self) -> int:
        return scanner.hash_pending(self.db, self.settings)

    def row(self, relative_path: str) -> sqlite3.Row:
        row = (
            self.db.conn()
            .execute(
                "SELECT * FROM items WHERE root_id = ? AND relative_path = ? AND state = 'present'",
                (self.root_id, relative_path),
            )
            .fetchone()
        )
        assert row is not None, relative_path
        return row

    def payloads(self, kind: str) -> list[dict[str, object]]:
        rows = self.db.conn().execute(
            "SELECT payload_json FROM journal WHERE user_id = ? AND kind = ? ORDER BY seq",
            (self.user_id, kind),
        )
        return [json.loads(row["payload_json"]) for row in rows]


@pytest.fixture
def root(app: Starlette, make_user: MakeUser) -> Root:
    user = make_user(app)
    settings: Settings = app.state.settings
    folder = settings.music_dir / user["library_dir"] / "lib"
    folder.mkdir(parents=True, exist_ok=True)
    root_id = new_id()
    with app.state.db.transaction() as tx:
        tx.conn.execute(
            "INSERT INTO roots(root_id, user_id, name, relative_dir, adopted, created_at_utc)"
            " VALUES (?,?,?,?,1,?)",
            (root_id, user["user_id"], "lib", "lib", clock.to_iso(clock.utc_now())),
        )
    return Root(app.state.db, settings, user["user_id"], root_id, folder)


@pytest.fixture
def command_env(root: Root, monkeypatch: pytest.MonkeyPatch) -> Root:
    """The commands open the database the same way the server does: give them its folders."""
    monkeypatch.setenv("MTEE_REMOTE_DATA", str(root.settings.data_dir))
    monkeypatch.setenv("MTEE_REMOTE_MUSIC", str(root.settings.music_dir))
    return root


def reread(capsys: pytest.CaptureFixture[str], *extra: str) -> tuple[int, dict[str, int]]:
    code = cli.main(["admin", "reread-metadata", *extra])
    return code, json.loads(capsys.readouterr().out)


def test_a_move_while_hashing_does_not_store_the_old_name(
    root: Root, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first-sync bug: the file is read under its old name, then renamed (DB too) meanwhile."""
    make_audio(root.folder / "Artists" / "Daze 22.00.flac", "flac", title="Daze")
    root.scan()
    item_id = root.row("Artists/Daze 22.00.flac")["item_id"]
    real_sha = hashing.file_sha256
    renamed: list[bool] = []

    def hash_then_rename(path: Path) -> str:
        digest = real_sha(path)
        if not renamed:
            renamed.append(True)
            os.rename(path, path.with_name("Flume - Daze 22.00.flac"))
            with root.db.transaction() as tx:
                store.move_item(tx, item_id, "Artists/Flume - Daze 22.00.flac")
        return digest

    monkeypatch.setattr(hashing, "file_sha256", hash_then_rename)
    assert root.hash_all() == 1
    row = root.row("Artists/Flume - Daze 22.00.flac")
    assert row["item_id"] == item_id
    assert row["hash_state"] == "done"
    metadata = json.loads(row["metadata_json"])
    assert metadata["status"] == "readable"
    assert metadata["title"] == ["Daze"]
    assert row["duration_us"] == metadata["technical"]["duration_us"] > 0
    assert row["sha256"] == real_sha(root.folder / "Artists" / "Flume - Daze 22.00.flac")


def test_set_hashes_refuses_values_read_from_another_path(root: Root) -> None:
    make_audio(root.folder / "a.flac", "flac")
    root.scan()
    row = root.row("a.flac")
    with root.db.transaction() as tx:
        stored = store.set_hashes(
            tx,
            row["item_id"],
            row["revision"],
            sha256="0" * 64,
            audio_hash=None,
            metadata_json="{}",
            duration_us=1,
            ok=True,
            relative_path="elsewhere.flac",
        )
    assert stored is False
    assert root.row("a.flac")["hash_state"] == "pending"


def test_duration_falls_back_to_ffprobe_when_the_tag_reader_has_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_audio(tmp_path / "a.flac", "flac", seconds=1.0)
    monkeypatch.setattr(
        MetadataReader, "read", lambda self, source: MetadataSnapshot(title=("Hello",))
    )
    text, duration = hashing.read_metadata(path)
    assert duration == pytest.approx(1_000_000, abs=100_000)
    data = json.loads(text or "{}")
    assert data["title"] == ["Hello"]
    assert data["technical"]["duration_us"] == duration


def test_probe_duration_is_none_for_a_file_that_is_not_audio(tmp_path: Path) -> None:
    junk = tmp_path / "junk.flac"
    junk.write_text("not audio")
    assert hashing.probe_duration_us(junk) is None
    assert hashing.probe_duration_us(tmp_path / "missing.flac") is None


def test_item_json_has_the_file_and_the_server_dates(root: Root) -> None:
    path = root.folder / "a.flac"
    make_audio(path, "flac")
    os.utime(path, ns=(1_700_000_000_000_000_000, 1_700_000_000_123_456_789))
    root.scan()
    root.hash_all()
    row = root.row("a.flac")
    public = store.item_public_by_id(root.db.conn(), row["item_id"])
    assert public["mtime_utc"] == "2023-11-14T22:13:20.123456Z"
    assert public["created_utc"] == row["created_at_utc"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", public["created_utc"])
    assert public["size_bytes"] == row["size_bytes"]  # existing fields are kept
    assert public["metadata"]["status"] == "readable"


def test_reread_repairs_a_bad_snapshot_and_keeps_the_content(
    command_env: Root, capsys: pytest.CaptureFixture[str]
) -> None:
    root = command_env
    make_audio(root.folder / "Artists" / "Flume - Daze.flac", "flac", title="Daze")
    root.scan()
    root.hash_all()
    before = root.row("Artists/Flume - Daze.flac")
    with root.db.transaction() as tx:
        tx.conn.execute(
            "UPDATE items SET metadata_json = ?, duration_us = NULL WHERE item_id = ?",
            (
                json.dumps({"status": "unreadable", "error": "FileNotFoundError: gone"}),
                before["item_id"],
            ),
        )
    code, answer = reread(capsys)
    assert code == 0
    assert answer == {"checked": 1, "still_unreadable": 0, "updated": 1}
    after = root.row("Artists/Flume - Daze.flac")
    metadata = json.loads(after["metadata_json"])
    assert metadata["status"] == "readable"
    assert metadata["title"] == ["Daze"]
    assert after["duration_us"] > 0
    assert (after["sha256"], after["revision"]) == (before["sha256"], before["revision"])
    assert after["hash_state"] == "done"
    assert root.payloads("metadata")[-1] == {
        "revision": before["revision"],
        "sha256": before["sha256"],
        "audio_hash": before["audio_hash"],
    }


def test_reread_reports_what_stays_unreadable(
    command_env: Root, capsys: pytest.CaptureFixture[str]
) -> None:
    root = command_env
    (root.folder / "bad.flac").write_text("not audio")
    root.scan()
    root.hash_all()
    assert json.loads(root.row("bad.flac")["metadata_json"])["status"] == "unreadable"
    assert reread(capsys) == (0, {"checked": 1, "still_unreadable": 1, "updated": 0})


def test_reread_skips_readable_items_unless_asked_for_all(
    command_env: Root, capsys: pytest.CaptureFixture[str]
) -> None:
    root = command_env
    make_audio(root.folder / "a.flac", "flac", title="A")
    root.scan()
    root.hash_all()
    assert reread(capsys) == (0, {"checked": 0, "still_unreadable": 0, "updated": 0})
    assert reread(capsys, "--all") == (0, {"checked": 1, "still_unreadable": 0, "updated": 0})


def test_reread_leaves_a_missing_file_alone(
    command_env: Root, capsys: pytest.CaptureFixture[str]
) -> None:
    root = command_env
    make_audio(root.folder / "a.flac", "flac", title="A")
    root.scan()
    root.hash_all()
    item_id = root.row("a.flac")["item_id"]
    with root.db.transaction() as tx:
        tx.conn.execute("UPDATE items SET metadata_json = NULL WHERE item_id = ?", (item_id,))
    (root.folder / "a.flac").unlink()
    assert reread(capsys) == (0, {"checked": 1, "still_unreadable": 1, "updated": 0})
    assert root.row("a.flac")["metadata_json"] is None


def test_reread_is_registered_under_admin() -> None:
    args = cli.build_parser().parse_args(["admin", "reread-metadata", "--all"])
    assert args.all is True
    assert args.func is not None


def rehash(capsys: pytest.CaptureFixture[str], *extra: str) -> tuple[int, dict[str, int]]:
    code = cli.main(["admin", "rehash-audio", *extra])
    return code, json.loads(capsys.readouterr().out)


def test_rehash_audio_replaces_an_old_mp3_hash_and_tells_the_clients(
    command_env: Root, capsys: pytest.CaptureFixture[str]
) -> None:
    root = command_env
    make_audio(root.folder / "a.mp3", "mp3", title="A")
    make_audio(root.folder / "b.flac", "flac", title="B")
    root.scan()
    root.hash_all()
    mp3, flac = root.row("a.mp3"), root.row("b.flac")
    with root.db.transaction() as tx:
        tx.conn.execute("UPDATE items SET audio_hash = 'ffmpeg-era-value'")
    before = len(root.payloads("metadata"))

    assert rehash(capsys, "--mp3-only") == (0, {"checked": 1, "skipped": 0, "updated": 1})
    assert root.row("a.mp3")["audio_hash"] == mp3["audio_hash"]
    assert root.row("b.flac")["audio_hash"] == "ffmpeg-era-value"
    sent = root.payloads("metadata")[before:]
    assert sent == [
        {"revision": mp3["revision"], "sha256": mp3["sha256"], "audio_hash": mp3["audio_hash"]}
    ]
    assert (root.row("a.mp3")["sha256"], root.row("a.mp3")["revision"]) == (
        mp3["sha256"],
        mp3["revision"],
    )

    assert rehash(capsys) == (0, {"checked": 2, "skipped": 0, "updated": 1})
    assert root.row("b.flac")["audio_hash"] == flac["audio_hash"]
    assert rehash(capsys) == (0, {"checked": 2, "skipped": 0, "updated": 0})


def test_rehash_audio_skips_a_missing_or_changed_file(
    command_env: Root, capsys: pytest.CaptureFixture[str]
) -> None:
    root = command_env
    make_audio(root.folder / "gone.mp3", "mp3", title="G")
    make_audio(root.folder / "edited.mp3", "mp3", title="E")
    root.scan()
    root.hash_all()
    (root.folder / "gone.mp3").unlink()
    with (root.folder / "edited.mp3").open("ab") as handle:
        handle.write(b"x" * 10)
    assert rehash(capsys, "--mp3-only") == (0, {"checked": 2, "skipped": 2, "updated": 0})


def test_rehash_audio_is_registered_under_admin() -> None:
    args = cli.build_parser().parse_args(["admin", "rehash-audio", "--mp3-only"])
    assert args.mp3_only is True
    assert args.func is not None
