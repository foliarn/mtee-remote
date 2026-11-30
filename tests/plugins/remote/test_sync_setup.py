"""The sync setup dialog (plan 141, S2): its backend without QML, and the dialog in the window.

The backend reads the watched folders of a fake library and the server rows written by hand; the
jobs run at once (``submit`` is replaced), and the first match is a mock that records the call.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from mtee.plugins.remote.catalog import ROOTS_KEY  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.direction import (  # pyright: ignore[reportMissingImports]
    DOWNLOAD_ONLY,
    sync_direction,
)
from mtee.plugins.remote.first_match import REF_COMPARE  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    FolderMapping,
    RemoteStore,
)
from mtee.plugins.remote.ui import (  # pyright: ignore[reportMissingImports]
    sync_setup_backend,
)
from mtee.plugins.remote.ui.sync_setup_backend import (  # pyright: ignore[reportMissingImports]
    SETUP_DIALOG_ID,
    SyncSetupBackend,
)
from PySide6.QtCore import QObject
from tests.helpers.ui_plugin import (
    plugin_ui_of,
    settle,
    start_app,
    window_of,
    workspace_of,
)
from tests.plugins.remote.conftest import PLUGIN_DIR
from tests.plugins.remote.test_suggest import add_server_rows, library_of

from mtee.app import _shutdown
from mtee.plugins.api import PluginContext

TRACKS = [f"Rock/A/{number}.flac" for number in range(1, 13)]
DIALOG_KEY = f"remote.{SETUP_DIALOG_ID}"


def _run_inline(context: object, label: str, work: Any, done: Any, **_: Any) -> None:
    """Run a job at once and call back at once, as the graphical thread would."""
    done(work(None), None)


@pytest.fixture
def inline_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sync_setup_backend, "submit", _run_inline)


def _name_roots(context: PluginContext, names: dict[str, str]) -> None:
    """The names the catalog read stores for the server roots."""
    context.settings.set_json(ROOTS_KEY, {"roots": names})


def _backend(context: PluginContext, first_match: Any = None) -> SyncSetupBackend:
    return SyncSetupBackend(
        context,
        MagicMock(),
        first_match if first_match is not None else MagicMock(),
        MagicMock(),
    )


def _two_folders(tmp_path: Path) -> tuple[PluginContext, Path, Path]:
    """Two watched folders; the tracks are in ``Music`` only, the server has them under music."""
    music = tmp_path / "Music"
    other = tmp_path / "Other"
    context = library_of(tmp_path, TRACKS, roots=[music, other])
    add_server_rows(RemoteStore(context), "root-1", [f"music/{relative}" for relative in TRACKS])
    _name_roots(context, {"root-1": "Server library"})
    return context, music, other


def test_the_folder_with_server_rows_is_suggested_and_on_the_other_is_off(
    tmp_path: Path, inline_jobs: None
) -> None:
    context, music, _other = _two_folders(tmp_path)
    backend = _backend(context)

    backend.load()

    music_row, other_row = backend.folders
    assert music_row["path"] == str(music)
    assert music_row["on"] is True
    assert music_row["rootId"] == "root-1"
    assert music_row["serverSubpath"] == "music"
    assert music_row["suggested"] == "Suggested: Server library/music · 100 % of its songs match"
    assert other_row["on"] is False
    assert other_row["suggested"] == ""
    assert backend.canNext is True
    assert backend.stepText == "Step 1 of 3 · Folders"


def test_next_needs_a_folder_on_with_a_server_folder(tmp_path: Path, inline_jobs: None) -> None:
    context, _music, _other = _two_folders(tmp_path)
    backend = _backend(context)
    backend.load()

    backend.setFolderOn(0, False)
    assert backend.canNext is False
    backend.next()
    assert backend.step == 1

    backend.setFolderOn(0, True)
    backend.chooseRoot(0, "")  # not a server root: refused, nothing changes
    assert backend.folders[0]["rootId"] == "root-1"
    backend.chooseServerFolder(0, "")
    backend.next()
    assert backend.step == 2
    backend.next()
    assert backend.step == 3
    backend.back()
    assert backend.step == 2


def test_compare_saves_the_folders_and_the_direction_then_runs_the_first_match(
    tmp_path: Path, inline_jobs: None
) -> None:
    context, music, _other = _two_folders(tmp_path)
    first_match = MagicMock()
    backend = _backend(context, first_match)
    backend.load()
    backend.setDirection("download_only")

    assert backend.compare() is True

    assert RemoteStore(context).mappings() == [FolderMapping(str(music), "root-1", "music", "")]
    assert sync_direction(context) == DOWNLOAD_ONLY
    first_match.run.assert_called_once_with(REF_COMPARE)
    assert backend.error == ""


def test_a_local_subfolder_is_saved_as_the_start_of_the_folder(
    tmp_path: Path, inline_jobs: None
) -> None:
    context, music, _other = _two_folders(tmp_path)
    (music / "baile").mkdir(parents=True)
    first_match = MagicMock()
    backend = _backend(context, first_match)
    backend.load()
    assert backend.folders[0]["subfolders"] == ["baile"]

    backend.chooseSubfolder(0, "baile")

    assert backend.compare() is True
    assert RemoteStore(context).mappings() == [
        FolderMapping(str(music), "root-1", "music", "baile")
    ]


def test_a_folder_linked_to_another_server_folder_is_refused_and_nothing_is_saved(
    tmp_path: Path, inline_jobs: None
) -> None:
    context, music, _other = _two_folders(tmp_path)
    _name_roots(context, {"root-1": "Server library", "root-2": "Old server"})
    store = RemoteStore(context)
    linked = FolderMapping(str(music), "root-2", "", "")
    store.save_mapping(linked)
    first_match = MagicMock()
    backend = _backend(context, first_match)
    backend.load()
    backend.chooseRoot(0, "root-1")

    assert backend.compare() is False

    assert backend.error == (
        "Music is already linked to another server folder. Change the link in"
        " Plugins > MTEE Remote, Sync tab."
    )
    assert store.mappings() == [linked]
    first_match.run.assert_not_called()


def test_compare_refuses_with_nothing_on(tmp_path: Path, inline_jobs: None) -> None:
    context, _music, _other = _two_folders(tmp_path)
    first_match = MagicMock()
    backend = _backend(context, first_match)
    backend.load()
    backend.setFolderOn(0, False)

    assert backend.compare() is False
    assert backend.error == "Choose at least one folder to sync."
    assert RemoteStore(context).mappings() == []
    first_match.run.assert_not_called()


def _dialog_items(window: Any, name: str) -> list[Any]:
    """The items named ``name`` inside the setup dialog (the popup is not in the window tree)."""
    popup = window.findChild(QObject, "pluginDialog")
    assert popup is not None, "the plugin dialog is not in the window"
    pending = [cast(Any, popup.property("contentItem"))]
    found: list[Any] = []
    while pending:
        item = pending.pop()
        if item.objectName() == name:
            found.append(item)
        pending.extend(item.childItems())
    return found


def test_the_setup_dialog_opens_on_step_one_with_next_off(qapp: object, tmp_path: Path) -> None:
    """The dialog compiles and opens in the window; with no watched folder, Next stays off."""
    runtime = start_app(tmp_path / "data", (PLUGIN_DIR,), ("remote",))
    try:
        workspace = workspace_of(runtime)
        window = window_of(runtime)
        ui = plugin_ui_of(workspace)
        backend = cast(SyncSetupBackend, ui.dialogBackend(DIALOG_KEY))
        assert backend is not None

        ui.open_dialog(DIALOG_KEY, "")
        settle(runtime)

        (step,) = _dialog_items(window, "syncSetupStep")
        assert step.property("text") == "Step 1 of 3 · Folders"
        (dialog,) = _dialog_items(window, "syncSetupDialog")
        assert dialog.property("width") == 600
        (nxt,) = _dialog_items(window, "syncSetupNext")
        assert nxt.property("enabledAction") is False
        assert backend.step == 1
    finally:
        _shutdown(runtime)
