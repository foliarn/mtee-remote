"""What is being sent (plan 145): the waiting songs, the one on its way, the signal, the delay.

The engine is the real one over a temporary database; the queue rows are written by hand, as the
detection pass writes them. Nothing is sent: the upload itself is tested in ``test_push``.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

from PySide6.QtCore import QObject
from tests.plugins.remote.helpers import FakeLibrary, make_context, track

from mtee.plugins.remote.engine import (  # pyright: ignore[reportMissingImports]
    DEFAULT_IDLE_DELAY_S,
    SyncEngine,
    idle_delay_s,
)


class Link(QObject):
    state = "connected"

    def client(self) -> None:
        return None

    def refresh_status(self) -> None:
        return None


def make_engine(tmp_path: Path) -> SyncEngine:
    library = FakeLibrary([tmp_path], [track("t-late", tmp_path / "late.flac")])
    context = make_context(tmp_path / "plugin", library)
    # The graphical thread is this thread: a call queued to it runs at once.
    context = dataclasses.replace(context, run_on_gui=lambda call: call())
    return SyncEngine(context, Link())


def queue(
    engine: SyncEngine, op_id: str, state: str, payload: dict[str, object], track_id: str
) -> None:
    with engine._store.transaction() as conn:
        conn.execute(
            "INSERT INTO remote_queue (op_id, kind, track_id, state, attempts, payload_json,"
            " created_at_utc, updated_at_utc) VALUES (?, 'upload', ?, ?, 0, ?, 'now', 'now')",
            (op_id, track_id, state, json.dumps(payload)),
        )


def test_the_default_idle_delay_is_ten_seconds(qapp: object, tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    try:
        assert DEFAULT_IDLE_DELAY_S == 10
        assert idle_delay_s(engine._context) == 10
    finally:
        engine.shutdown()


def test_the_waiting_songs_are_listed_with_their_names_and_sizes(
    qapp: object, tmp_path: Path
) -> None:
    engine = make_engine(tmp_path)
    try:
        queue(engine, "a", "pending", {"relative_path": "mixs/set/First.flac", "size": 58}, "t1")
        queue(engine, "b", "pending", {"relative_path": "mixs/Second.flac", "size": 42}, "t2")
        queue(engine, "c", "done", {"relative_path": "mixs/Done.flac", "size": 1}, "t3")

        rows = engine.sending_rows()

        assert [(row["name"], row["size"], row["state"]) for row in rows] == [
            ("First.flac", 58, "waiting"),
            ("Second.flac", 42, "waiting"),
        ]
        assert engine.sending_totals() == (2, 100)
        assert engine.pending == 2
    finally:
        engine.shutdown()


def test_a_song_not_hashed_yet_is_named_from_its_file(qapp: object, tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    try:
        queue(engine, "a", "pending", {}, "t-late")

        (row,) = engine.sending_rows()

        assert (row["name"], row["size"]) == ("late.flac", 0)
        assert engine.sending_totals() == (1, 0)
    finally:
        engine.shutdown()


def test_the_song_on_its_way_comes_first_with_its_progress(qapp: object, tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    try:
        queue(engine, "a", "pending", {"relative_path": "x/One.flac", "size": 100}, "t1")
        queue(engine, "b", "running", {"relative_path": "x/Two.flac", "size": 200}, "t2")
        engine._on_bytes("b", 50, 200)

        first, second = engine.sending_rows()

        assert (first["name"], first["state"], first["progress"]) == ("Two.flac", "sending", 0.25)
        assert (second["name"], second["state"], second["progress"]) == ("One.flac", "waiting", 0.0)
    finally:
        engine.shutdown()


def test_the_signal_fires_when_the_bytes_move(qapp: object, tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    heard: list[str] = []
    engine.sending_changed.connect(lambda: heard.append("moved"))
    try:
        engine._on_bytes("a", 10, 100)
        engine._on_bytes("a", 20, 100)  # inside the same quarter second: not announced again
        engine._on_bytes("a", 100, 100)  # the end is always announced

        assert heard == ["moved", "moved"]
    finally:
        engine.shutdown()


def test_the_last_sync_time_is_the_stored_one(qapp: object, tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    try:
        assert engine.last_sync_utc == ""
        engine._on_fetched(None, None)
        assert engine.last_sync_utc != ""
    finally:
        engine.shutdown()
