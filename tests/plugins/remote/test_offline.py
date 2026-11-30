"""Offline folders (plan 141): a whole server root kept in a watched folder, with no sync.

The mapping functions are tested on the store. The track action is tested with its download job
replaced: the job is recorded, and the download itself is a stand-in.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from mtee.plugins.remote import offload  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.offline import (  # pyright: ignore[reportMissingImports]
    map_root_to_folder,
    unmapped_roots,
)
from mtee.plugins.remote.offload import (  # pyright: ignore[reportMissingImports]
    DOWNLOAD_ACTION,
    OffloadService,
)
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    FolderMapping,
    RemoteStore,
)
from mtee.plugins.remote.ui.offline_folder_backend import (  # pyright: ignore[reportMissingImports]
    OFFLINE_DIALOG_ID,
    OfflineFolderBackend,
)
from PySide6.QtCore import QUrl
from PySide6.QtQml import QQmlComponent
from tests.helpers.ui_plugin import start_app, window_of
from tests.plugins.remote.conftest import PLUGIN_DIR
from tests.plugins.remote.helpers import FakeLibrary, fake_job, make_context
from tests.plugins.remote.test_suggest import add_server_rows

from mtee.app import _shutdown
from mtee.plugins.api import PluginContext

UI_DIR = PLUGIN_DIR / "remote" / "ui"
DOWNLOAD_LABEL = "Downloading from MTEE Remote"
REFUSED = "This folder is already linked to another server folder."


def store_of(tmp_path: Path) -> RemoteStore:
    local = tmp_path / "Music"
    return RemoteStore(make_context(tmp_path / "plugin", FakeLibrary([local], [])))


def test_the_mapping_of_a_whole_root_to_a_whole_folder_is_saved(tmp_path: Path) -> None:
    store = store_of(tmp_path)
    local = str(tmp_path / "Music")

    mapping = map_root_to_folder(store, "root-1", local)

    assert mapping == FolderMapping(local, "root-1", "", "")
    assert store.mappings() == [mapping]


def test_a_folder_already_linked_to_another_root_is_refused(tmp_path: Path) -> None:
    store = store_of(tmp_path)
    local = str(tmp_path / "Music")
    map_root_to_folder(store, "root-1", local)

    with pytest.raises(ValueError, match="already linked to another server folder"):
        map_root_to_folder(store, "root-2", local)

    assert [mapping.server_root_id for mapping in store.mappings()] == ["root-1"]


def test_unmapped_roots_lists_the_roots_no_mapping_covers(tmp_path: Path) -> None:
    store = store_of(tmp_path)
    map_root_to_folder(store, "root-1", str(tmp_path / "Music"))

    assert unmapped_roots(store, ["root-1", "root-2", "root-3"]) == {"root-2", "root-3"}
    assert unmapped_roots(store, []) == set()


# -- the track action and the folder question ----------------------------------------------
class _Link:
    """A connection of a test: a client while signed in."""

    state = "connected"

    def __init__(self, client: Any) -> None:
        self._client = client

    def client(self) -> Any:
        return self._client


class _Recorder:
    """What the context and the job submission of one test record."""

    def __init__(self) -> None:
        self.dialogs: list[tuple[str, str]] = []
        self.jobs: list[tuple[str, Callable[[Any], Any]]] = []

    def open_dialog(self, dialog_id: str, ref: str = "") -> None:
        self.dialogs.append((dialog_id, ref))


@dataclasses.dataclass
class Offline:
    context: PluginContext
    store: RemoteStore
    music: Path
    recorder: _Recorder
    service: OffloadService

    def action(self) -> Any:
        return next(
            item for item in self.service.track_actions() if item.action_id == DOWNLOAD_ACTION
        )


@pytest.fixture
def offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Offline:
    """One watched folder, and one server-only track of a server root with no mapping yet."""
    music = tmp_path / "Music"
    base = make_context(tmp_path / "plugin", FakeLibrary([music], []))
    recorder = _Recorder()
    context = dataclasses.replace(base, open_dialog=recorder.open_dialog)
    store = RemoteStore(context)
    add_server_rows(store, "root-2", ["Album/a.flac"])
    with store.transaction() as conn:
        conn.execute(
            "UPDATE remote_server_items SET source_track_id = 'track-a' WHERE item_id = 'root-2-0'"
        )
    service = OffloadService(context, store, _Link(MagicMock()))

    def submit(_context: object, label: str, work: Any, _done: Any, **_: Any) -> None:
        recorder.jobs.append((label, work))

    monkeypatch.setattr(offload, "submit", submit)
    return Offline(context, store, music, recorder, service)


def test_the_track_action_is_called_make_available_offline_and_keeps_its_id(
    offline: Offline,
) -> None:
    action = offline.action()

    assert action.action_id == DOWNLOAD_ACTION
    assert action.label == "Make available offline"
    assert action.group == "Remote"


def test_an_unmapped_root_asks_for_a_folder_and_downloads_nothing(offline: Offline) -> None:
    offline.action().run([{"trackId": "track-a"}])

    assert offline.recorder.dialogs == [(OFFLINE_DIALOG_ID, "")]
    assert offline.recorder.jobs == []
    assert offline.store.mappings() == []
    assert offline.service.offline.folders == [{"path": str(offline.music), "name": "Music"}]
    assert offline.service.offline.selected == 0


def test_confirming_maps_the_root_to_the_chosen_folder_and_downloads_the_kept_ids(
    offline: Offline, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads: list[list[str]] = []

    def fake_download(
        _context: object, _store: object, _client: object, _job: object, ids: list[str]
    ) -> str:
        downloads.append(ids)
        return "Downloaded 1 track."

    monkeypatch.setattr(offload, "download_tracks", fake_download)
    offline.action().run([{"trackId": "track-a"}])

    assert offline.service.offline.confirm() is True

    assert offline.store.mappings() == [FolderMapping(str(offline.music), "root-2", "", "")]
    assert len(offline.recorder.jobs) == 1
    label, work = offline.recorder.jobs[0]
    assert label == DOWNLOAD_LABEL
    assert work(fake_job()) == "Downloaded 1 track."
    assert downloads == [["track-a"]]


def test_a_refused_mapping_keeps_the_dialog_error_and_downloads_nothing(offline: Offline) -> None:
    map_root_to_folder(offline.store, "root-1", str(offline.music))
    offline.action().run([{"trackId": "track-a"}])

    assert offline.service.offline.confirm() is False

    assert offline.service.offline.error == REFUSED
    assert offline.recorder.jobs == []
    assert [mapping.server_root_id for mapping in offline.store.mappings()] == ["root-1"]


def test_with_every_root_mapped_the_action_downloads_directly(offline: Offline) -> None:
    map_root_to_folder(offline.store, "root-2", str(offline.music))

    offline.action().run([{"trackId": "track-a"}])

    assert offline.recorder.dialogs == []
    assert [label for label, _work in offline.recorder.jobs] == [DOWNLOAD_LABEL]


def test_the_folder_choice_moves_to_the_chosen_row(tmp_path: Path) -> None:
    music = tmp_path / "Music"
    other = tmp_path / "Other"
    context = make_context(tmp_path / "plugin", FakeLibrary([music, other], []))
    backend = OfflineFolderBackend(context, RemoteStore(context), lambda ids: None)
    backend.ask(["track-a"], ["root-2"])
    assert backend.selected == 0

    backend.choose(1)
    assert backend.selected == 1

    backend.choose(5)
    assert backend.selected == 1


def test_the_offline_folder_dialog_compiles_in_the_application(
    qapp: object, tmp_path: Path
) -> None:
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        window_of(runtime)
        component = QQmlComponent(
            runtime.engine, QUrl.fromLocalFile(str(UI_DIR / "offline_folder.qml"))
        )
        errors = [error.toString() for error in component.errors()]
        component.deleteLater()
        assert errors == []
    finally:
        _shutdown(runtime)
