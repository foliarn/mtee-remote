"""What the cloud icon of the title bar says about the sends (plan 145).

The icon itself is the plugin's ``StatusItem``, driven by ``ConnectionManager._show_status``
(connected, offline, conflicts). While songs are sent it also gets a thin progress line, which is
how far the current batch is: the songs sent out of those that waited since the last idle moment,
the one on its way counting for its share. Idle, there is no line. Graphical thread only.
"""

from __future__ import annotations

from .engine import SyncEngine
from .offload import format_size

TOOLTIP_ICON = "cloud"


def sending_sentence(songs: int, size: int) -> str:
    """'Sending 3 songs', with the bytes when they are known."""
    text = f"Sending {songs:,} song{'' if songs == 1 else 's'}"
    return f"{text} · {format_size(size)}" if size else text


class SendingProgress:
    """The progress of the current batch of sends, read from the engine."""

    def __init__(self, engine: SyncEngine) -> None:
        self._engine = engine
        self._batch = 0

    def current(self) -> tuple[float, str] | None:
        """``(progress, sentence)`` while songs wait to be sent; None when idle."""
        songs, size = self._engine.sending_totals()
        if not songs:
            self._batch = 0
            return None
        self._batch = max(self._batch, songs)
        part = 0.0
        for row in self._engine.sending_rows(1):
            if row["state"] == "sending":
                part = float(row["progress"])
        done = (self._batch - songs + part) / self._batch
        return min(1.0, max(0.0, done)), sending_sentence(songs, size)
