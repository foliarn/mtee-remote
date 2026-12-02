"""The cloud icon of the title bar while songs are sent, and the one-time offer of the backup.

The status item is a recorder; the engine is the pane tests' stand-in. The service is the real one,
on a temporary profile, with a connection that is told it is connected.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any, cast

from tests.plugins.remote.helpers import FakeLibrary, make_context
from tests.plugins.remote.records_helpers import make_sync_context, new_device_id
from tests.plugins.remote.test_activity import FakeEngine

from mtee.plugins.remote import create  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.cloud_status import (  # pyright: ignore[reportMissingImports]
    SendingProgress,
    sending_sentence,
)
from mtee.plugins.remote.connection import (  # pyright: ignore[reportMissingImports]
    ConnectionManager,
)

BACKUP = "backup"


class Status:
    """Stands in for the status item: keeps each call with its keyword arguments."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def update(self, text: str, tone: str = "neutral", **kwargs: Any) -> None:
        self.calls.append((text, {"tone": tone, **kwargs}))

    def clear(self) -> None:
        self.calls.append(("clear", {}))


def _engine(*sizes: int, progress: float = 0.0) -> FakeEngine:
    engine = FakeEngine()
    engine.sending = [
        {"size": size, "state": "sending" if index == 0 else "waiting", "progress": progress}
        for index, size in enumerate(sizes)
    ]
    return engine


def test_the_sentence_counts_the_songs_and_names_their_size() -> None:
    assert sending_sentence(3, 168 * 1024 * 1024) == "Sending 3 songs \u00b7 168 MB"
    assert sending_sentence(1, 0) == "Sending 1 song"


def test_the_progress_is_the_share_of_the_batch_that_is_sent() -> None:
    engine = _engine(10, 10, 10, 10, progress=0.5)
    sending = SendingProgress(cast(Any, engine))

    first = sending.current()
    assert first is not None and first[0] == 0.5 / 4

    engine.sending = engine.sending[1:]
    engine.sending[0]["progress"] = 0.0
    second = sending.current()
    assert second is not None and second[0] == 1 / 4

    # New songs join the batch: the total grows with them, and the line starts over.
    engine.sending = [*engine.sending, *_engine(10, 10, 10, 10).sending]
    third = sending.current()
    assert third is not None and third[0] == 0.0

    engine.sending = []
    assert sending.current() is None
    engine.sending = _engine(10).sending
    again = sending.current()
    assert again is not None and again[0] == 0.0, "an idle moment starts a new batch"


def test_the_icon_gets_its_progress_line_while_songs_are_sent_and_loses_it_when_idle(
    tmp_path: Path,
) -> None:
    status = Status()
    context = dataclasses.replace(
        make_context(tmp_path, FakeLibrary([], [])), status_item=cast(Any, status)
    )
    manager = ConnectionManager(context)
    engine = _engine(10, 10, progress=0.5)
    manager.set_sending(SendingProgress(cast(Any, engine)).current)
    manager._state = "connected"
    try:
        manager.refresh_status()
        text, kwargs = status.calls[-1]
        assert text == "Sending"
        assert kwargs["progress"] == 0.25
        assert kwargs["tooltip"] == "Sending 2 songs \u00b7 20 B"
        assert kwargs["icon"] == "cloud"

        engine.sending = []
        manager.refresh_status()
        text, kwargs = status.calls[-1]
        assert text == "Connected"
        assert "progress" not in kwargs
    finally:
        manager.shutdown()


def test_the_backup_is_offered_once_right_after_connecting(tmp_path: Path) -> None:
    opened: list[tuple[str, str]] = []
    context, _ = make_sync_context(tmp_path, FakeLibrary([], []), new_device_id())
    context = dataclasses.replace(
        context, open_dialog=lambda dialog_id, ref="": opened.append((dialog_id, ref))
    )
    service = create(context)
    try:
        connection = service._connection  # type: ignore[attr-defined]
        connection._state = "connecting"
        connection.stateChanged.emit("connecting")
        assert opened == []

        connection._state = "connected"
        connection.stateChanged.emit("connected")
        assert opened == [(BACKUP, "")]

        connection.stateChanged.emit("connected")
        assert opened == [(BACKUP, "")], "offered once per run"
    finally:
        service.unload()


def test_the_backup_is_not_offered_again_after_later(tmp_path: Path) -> None:
    opened: list[tuple[str, str]] = []
    context, _ = make_sync_context(tmp_path, FakeLibrary([], []), new_device_id())
    context = dataclasses.replace(
        context, open_dialog=lambda dialog_id, ref="": opened.append((dialog_id, ref))
    )
    service = create(context)
    try:
        service._backup.later()  # type: ignore[attr-defined]
        connection = service._connection  # type: ignore[attr-defined]
        connection._state = "connected"
        connection.stateChanged.emit("connected")
        assert opened == []
    finally:
        service.unload()
