"""The server's analysis reaches a server-only track with the sync off (plan 144, W2a).

No server runs here: the client is a fake that returns the track data of the server songs, and the
plugin's tables and the core's track data store are real (``make_context``).
"""

from __future__ import annotations

import dataclasses
import hashlib
import threading
import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from mtee.plugins.remote.analysis import (  # pyright: ignore[reportMissingImports]
    ANALYSE_ACTION,
    ANALYSE_LABEL,
    request_analysis,
)
from mtee.plugins.remote.catalog import (  # pyright: ignore[reportMissingImports]
    CatalogReader,
)
from mtee.plugins.remote.client import ApiError  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.fetch import fetch_once  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.first_match import DONE_SETTING  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.offload import (  # pyright: ignore[reportMissingImports]
    GROUP,
    OffloadService,
)
from mtee.plugins.remote.records import (  # pyright: ignore[reportMissingImports]
    BACKFILL_CURSOR_SETTING,
    TRACK_DATA_PULLED_SETTING,
    backfill_track_data,
    pull_server_only_track_data,
    track_of_item,
)
from mtee.plugins.remote.sources import (  # pyright: ignore[reportMissingImports]
    show_as_server_only,
)
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    RemoteStore,
    ServerRow,
    insert_link,
    upsert_server_item,
)
from tests.plugins.remote.helpers import FakeLibrary, fake_job, make_context

from mtee.domain.jobs import JobCancelledError  # pyright: ignore[reportMissingImports]
from mtee.plugins.api import (  # pyright: ignore[reportMissingImports]
    TrackAnalysisData,
    TrackData,
    TrackLoudnessData,
)

ANALYSIS = {
    "bpm": 124.0,
    "key_tonic": 9,
    "key_minor": True,
    "bpm_user_edited": False,
    "key_user_edited": False,
    "source_duration_us": 30_000_000,
    "algorithm_version": 2,
    "analyzed_at_utc": "2026-11-26T10:00:00+00:00",
}
LOUDNESS = {
    "integrated_lufs": -13.5,
    "sample_peak_dbfs": -1.2,
    "loudness_version": 1,
    "source_duration_us": 30_000_000,
}


class FakeServer:
    """The two calls of the records and the action: the track data of an item, and the analysis."""

    def __init__(self, layers: dict[str, dict[str, Any]] | None = None) -> None:
        self._layers = layers or {}
        self.read: list[str] = []
        self.analysed: list[str] = []
        self.refuse: ApiError | None = None

    def track_data(self, item_id: str) -> dict[str, Any]:
        self.read.append(item_id)
        return dict(self._layers.get(item_id, {}))

    def analyse_item(self, item_id: str) -> None:
        if self.refuse is not None:
            raise self.refuse
        self.analysed.append(item_id)

    def get_cursor(self) -> int:
        return 0

    def put_cursor(self, cursor: int) -> None:
        del cursor

    def changes(self, since: int | None = None, limit: int = 500, wait: float = 0) -> Any:
        del since, limit, wait
        return Page(
            [
                {
                    "kind": "track_data",
                    "item_id": "song-1",
                    "payload": {"item_id": "song-1", "layers": ["analysis", "loudness"]},
                }
            ],
            next=7,
            more=False,
        )


@dataclass
class Page:
    changes: list[dict[str, Any]]
    next: int
    more: bool


def _server_song(context: Any, store: RemoteStore, item_id: str) -> None:
    """A server song with no local file: its server row and its server-only track."""
    with store.transaction() as conn:
        upsert_server_item(
            conn,
            ServerRow(
                item_id=item_id,
                root_id="root-1",
                relative_path=f"House/{item_id}.flac",
                size_bytes=10,
                sha256=hashlib.sha256(item_id.encode()).hexdigest(),
                audio_hash=None,
                revision=1,
                metadata_json=None,
                updated_at_utc="2026-11-26T10:00:00+00:00",
            ),
        )
    show_as_server_only(context, store, item_id, f"House/{item_id}.flac", None)


class RecordingTrackData:
    """The core's track data store, recorded: the core's own writes are tested in its own suite."""

    def __init__(self) -> None:
        self.analysis: dict[str, TrackAnalysisData] = {}
        self.loudness: dict[str, TrackLoudnessData] = {}

    def read(self, track_id: str) -> TrackData:
        return TrackData(track_id, self.analysis.get(track_id), self.loudness.get(track_id), ())

    def write_analysis(self, track_id: str, analysis: TrackAnalysisData) -> None:
        self.analysis[track_id] = analysis

    def write_loudness(self, track_id: str, loudness: TrackLoudnessData) -> None:
        self.loudness[track_id] = loudness

    def write_corrections(self, track_id: str, corrections: Any) -> None:
        del track_id, corrections

    def changed_since(self, cursor: str | None, limit: int) -> tuple[list[str], str | None]:
        del cursor, limit
        return [], None


class NoWaveforms:
    def read(self, track_id: str) -> None:
        del track_id
        return None

    def store(self, track_id: str, waveform: Any) -> None:
        del track_id, waveform


def _setup(tmp_path: Any) -> tuple[Any, RemoteStore, RecordingTrackData]:
    track_data = RecordingTrackData()
    context = make_context(tmp_path, FakeLibrary([tmp_path / "Music"], []))
    context = dataclasses.replace(
        context,
        run_on_gui=lambda call: call(),
        track_data=track_data,
        waveforms=NoWaveforms(),
    )
    return context, RemoteStore(context), track_data


def test_a_server_song_gets_its_pulled_loudness_and_analysis_with_sync_off(tmp_path: Any) -> None:
    context, store, track_data = _setup(tmp_path)
    _server_song(context, store, "song-1")
    track_id = track_of_item(store, "song-1")
    assert track_id is not None
    assert context.settings.get(DONE_SETTING, "") != "true"
    server = FakeServer({"song-1": {"analysis": ANALYSIS, "loudness": LOUDNESS}})

    written = pull_server_only_track_data(context, store, server, ["song-1"])

    assert written == 2
    data = track_data.read(track_id)
    assert data.analysis is not None and data.analysis.bpm == 124.0
    assert data.loudness is not None and data.loudness.integrated_lufs == -13.5


def test_a_linked_song_is_left_to_the_sync(tmp_path: Any) -> None:
    context, store, _track_data = _setup(tmp_path)
    _server_song(context, store, "song-2")
    server = FakeServer({"song-2": {"analysis": ANALYSIS}})
    with store.transaction() as conn:
        insert_link(
            conn,
            track_id="local-1",
            item_id="song-2",
            item_revision=1,
            local_sha256="0" * 64,
            audio_hash=None,
            server_path="House/song-2.flac",
        )

    assert pull_server_only_track_data(context, store, server, ["song-2"]) == 0
    assert server.read == []


def test_a_fetch_with_the_sync_off_pulls_the_track_data_of_a_server_song(tmp_path: Any) -> None:
    context, store, track_data = _setup(tmp_path)
    _server_song(context, store, "song-1")
    track_id = track_of_item(store, "song-1")
    assert track_id is not None
    server = FakeServer({"song-1": {"analysis": ANALYSIS, "loudness": LOUDNESS}})

    fetch_once(context, store, server, fake_job())  # type: ignore[arg-type]

    assert server.read == ["song-1"]
    data = track_data.read(track_id)
    assert data.loudness is not None and data.loudness.integrated_lufs == -13.5


def test_the_action_is_shown_for_server_songs_and_queues_them_first(tmp_path: Any) -> None:
    context, store, _track_data = _setup(tmp_path)
    _server_song(context, store, "song-1")
    track_id = track_of_item(store, "song-1")
    assert track_id is not None
    server = FakeServer()
    service = OffloadService(context, store, SimpleNamespace(client=lambda: server))
    action = next(item for item in service.track_actions() if item.action_id == ANALYSE_ACTION)
    assert action.label == ANALYSE_LABEL == "Analyse on the server"
    assert action.group == GROUP

    assert action.enabled_fn is not None
    assert action.enabled_fn([{"trackId": track_id}]) is True
    assert action.enabled_fn([{"trackId": track_id}, {"trackId": "not-a-server-song"}]) is False

    submitted: dict[str, Any] = {}

    def capture(_context: Any, label: str, work: Any, done: Any, summary: Any = None) -> None:
        del done, summary
        submitted["label"] = label
        submitted["work"] = work

    fake_submit = MagicMock(side_effect=capture)
    with patch.dict(OffloadService.__init__.__globals__, {"submit": fake_submit}):
        action.run([{"trackId": track_id}])
    text = submitted["work"](fake_job())

    assert server.analysed == ["song-1"]
    assert text == "1 song queued for analysis on the server."


def test_a_refused_song_is_counted_and_the_job_says_why(tmp_path: Any) -> None:
    server = FakeServer()
    server.refuse = ApiError(409, "analysis_disabled", "The analysis on the server is off.")

    text = request_analysis(server, fake_job(), ["song-1", "song-2"])  # type: ignore[arg-type]

    assert server.analysed == []
    assert text == ("0 songs queued; 2 refused by the server: The analysis on the server is off.")


class SlowServer(FakeServer):
    """A server whose track data answers slowly, and that counts the requests in flight."""

    def __init__(self, layers: dict[str, dict[str, Any]]) -> None:
        super().__init__(layers)
        self._guard = threading.Lock()
        self.in_flight = 0
        self.most_in_flight = 0

    def track_data(self, item_id: str) -> dict[str, Any]:
        with self._guard:
            self.in_flight += 1
            self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            time.sleep(0.02)
            return super().track_data(item_id)
        finally:
            with self._guard:
                self.in_flight -= 1


def _three_songs(tmp_path: Any) -> tuple[Any, RemoteStore, RecordingTrackData, dict[str, Any]]:
    context, store, track_data = _setup(tmp_path)
    layers = {}
    for item_id in ("song-1", "song-2", "song-3"):
        _server_song(context, store, item_id)
        layers[item_id] = {"analysis": ANALYSIS, "loudness": LOUDNESS}
    return context, store, track_data, layers


def test_the_backfill_pulls_every_server_song_once_and_sets_the_flag_at_the_end(
    tmp_path: Any,
) -> None:
    context, store, track_data, layers = _three_songs(tmp_path)
    server = FakeServer(layers)

    written = backfill_track_data(context, store, server, fake_job())  # type: ignore[arg-type]

    assert written == 6
    assert sorted(server.read) == ["song-1", "song-2", "song-3"]
    assert context.settings.get(TRACK_DATA_PULLED_SETTING, "") == "true"
    assert context.settings.get(BACKFILL_CURSOR_SETTING, "") == ""
    tracks = [track_of_item(store, item) for item in ("song-1", "song-2", "song-3")]
    assert all(
        track is not None and track_data.read(track).loudness is not None for track in tracks
    )


def test_a_cancelled_backfill_resumes_after_its_last_batch(tmp_path: Any) -> None:
    context, store, _track_data, layers = _three_songs(tmp_path)
    server = FakeServer(layers)
    checks = iter([True, False])  # the first batch runs; the connection ends before the second

    with (
        patch.dict(backfill_track_data.__globals__, {"BACKFILL_BATCH": 1}),
        patch.dict(backfill_track_data.__globals__, {"BACKFILL_PAUSE_S": 0}),
        pytest.raises(JobCancelledError),
    ):
        backfill_track_data(
            context,
            store,
            server,
            fake_job(),  # type: ignore[arg-type]
            is_connected=lambda: next(checks),
        )

    assert server.read == ["song-1"]
    assert context.settings.get(TRACK_DATA_PULLED_SETTING, "") != "true"
    assert context.settings.get(BACKFILL_CURSOR_SETTING, "") == "song-1"

    server.read.clear()
    with (
        patch.dict(backfill_track_data.__globals__, {"BACKFILL_BATCH": 1}),
        patch.dict(backfill_track_data.__globals__, {"BACKFILL_PAUSE_S": 0}),
    ):
        backfill_track_data(context, store, server, fake_job())  # type: ignore[arg-type]

    assert server.read == ["song-2", "song-3"]
    assert context.settings.get(TRACK_DATA_PULLED_SETTING, "") == "true"


def test_the_backfill_runs_at_most_four_requests_at_a_time(tmp_path: Any) -> None:
    context, store, _track_data, _layers = _three_songs(tmp_path)
    layers = {f"bulk-{number:02d}": {"analysis": ANALYSIS} for number in range(12)}
    for item_id in layers:
        _server_song(context, store, item_id)
    server = SlowServer(layers)

    with patch.dict(backfill_track_data.__globals__, {"BACKFILL_PAUSE_S": 0}):
        backfill_track_data(context, store, server, fake_job())  # type: ignore[arg-type]

    assert server.most_in_flight <= 4
    assert server.most_in_flight > 1


def test_a_read_only_starts_the_backfill_as_a_hidden_job(tmp_path: Any) -> None:
    context, store, _track_data, _layers = _three_songs(tmp_path)
    server = FakeServer({"song-1": {"analysis": ANALYSIS}})
    connection = SimpleNamespace(client=lambda: server, state="connected")
    reader = CatalogReader(context, store, connection, covers=SimpleNamespace())  # type: ignore[arg-type]
    submitted: dict[str, Any] = {}

    def capture(_context: Any, label: str, work: Any, done: Any, **options: Any) -> None:
        del done
        submitted["label"] = label
        submitted["work"] = work
        submitted["options"] = options

    with patch.dict(CatalogReader.__init__.__globals__, {"submit": MagicMock(side_effect=capture)}):
        reader._start_track_data([])

    assert submitted["options"]["visible"] is False
    assert "Pulling the analysis" in submitted["label"]
    assert server.read == []  # nothing is read by the start itself
    with patch.dict(backfill_track_data.__globals__, {"BACKFILL_PAUSE_S": 0}):
        submitted["work"](fake_job())
    assert server.read == ["song-1", "song-2", "song-3"]
