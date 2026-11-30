"""What the sync setup dialog reads and calls (plan 141, S2): a ``QObject`` over the folder rows.

The dialog has three steps: the folders (which watched folder syncs, with which server folder, and
optionally from one of its subfolders), the direction, and Compare. The rows are read in a job:
the suggestions read the database, and the subfolders are listed on disk. Compare checks the
choices here (nothing is written when one is refused), then saves the mappings and the direction
in a job, and runs the first match, whose summary dialog does the rest. QML names are camel case,
as Qt requires (``# noqa: N802``). Graphical thread only, except the jobs.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Property, QObject, Signal, Slot

from mtee.plugins.api import PluginContext

from ..catalog import ROOTS_KEY
from ..direction import BOTH, DOWNLOAD_ONLY, set_sync_direction, sync_direction
from ..first_match import REF_COMPARE
from ..folders import checked_local_subpath, clean_subpath
from ..store import FolderMapping, RemoteStore
from ..suggest import Suggestion, suggest_mappings
from ..tasks import submit

if TYPE_CHECKING:
    from ..connection import ConnectionManager
    from ..engine import SyncEngine
    from ..first_match import FirstMatchController

SETUP_DIALOG_ID = "sync_setup"
STEPS = ("Folders", "Direction", "Compare")
DIRECTION_TEXT = {BOTH: "Both ways", DOWNLOAD_ONLY: "Server → this computer only"}
UNNAMED_SERVER = "a server folder"


@dataclass
class _Row:
    """One watched folder as the dialog edits it."""

    path: str
    name: str
    on: bool = False
    root_id: str = ""
    server_subpath: str = ""
    local_subpath: str = ""
    mapped: bool = False
    suggestion: Suggestion | None = None
    subfolders: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Loaded:
    """What a read of the folders gives the dialog: the names, the server folders, the rows."""

    root_names: dict[str, str]
    server_folders: dict[str, list[str]]
    rows: list[_Row]


def server_root_names(context: PluginContext) -> dict[str, str]:
    """The names of the server roots, as the catalog read stored them (``{root_id: name}``)."""
    stored = context.settings.get_json(ROOTS_KEY, None)
    if not isinstance(stored, dict):
        return {}
    roots = stored.get("roots", {})
    if not isinstance(roots, dict):
        return {}
    return {str(key): str(value) for key, value in roots.items()}


def server_folders_of(store: RemoteStore) -> dict[str, list[str]]:
    """The first-level folders of each server root, by name, from the server rows."""
    rows = store.connection().execute(
        "SELECT DISTINCT root_id, substr(relative_path, 1, instr(relative_path, '/') - 1) AS head"
        " FROM remote_server_items WHERE instr(relative_path, '/') > 0"
    )
    folders: dict[str, list[str]] = {}
    for row in rows.fetchall():
        head = str(row["head"])
        if head:
            folders.setdefault(str(row["root_id"]), []).append(head)
    return {root: sorted(set(names), key=str.lower) for root, names in folders.items()}


def subfolders_of(folder: str) -> list[str]:
    """The first-level subfolders of a watched folder, by name; none when it cannot be read."""
    try:
        with os.scandir(folder) as entries:
            names = [entry.name for entry in entries if entry.is_dir()]
    except OSError:
        return []
    return sorted(names, key=str.lower)


def read_folders(context: PluginContext, store: RemoteStore) -> _Loaded:
    """The rows of the dialog: one per watched folder, with its mapping or its suggestion."""
    suggestions = {item.local_root: item for item in suggest_mappings(context, store)}
    mappings = {mapping.local_root_path: mapping for mapping in store.mappings()}
    rows: list[_Row] = []
    for root in context.library.roots():
        path = str(root.path)
        row = _Row(path=path, name=Path(path).name, subfolders=subfolders_of(path))
        mapping = mappings.get(path)
        if mapping is not None:
            row.on = row.mapped = True
            row.root_id = mapping.server_root_id
            row.server_subpath = mapping.server_subpath
            row.local_subpath = mapping.local_subpath
        elif path in suggestions:
            suggestion = suggestions[path]
            row.on = True
            row.suggestion = suggestion
            row.root_id = suggestion.root_id
            row.server_subpath = suggestion.server_subpath
        rows.append(row)
    return _Loaded(server_root_names(context), server_folders_of(store), rows)


def _server_text(root_id: str, subpath: str, root_names: dict[str, str]) -> str:
    """The server folder as a path: the root's name, then the subfolder when there is one."""
    if not root_id:
        return ""
    name = root_names.get(root_id, UNNAMED_SERVER)
    return f"{name}/{subpath}" if subpath else name


def _local_text(row: _Row) -> str:
    return f"{row.name}/{row.local_subpath}" if row.local_subpath else row.name


def _suggestion_text(suggestion: Suggestion, root_names: dict[str, str]) -> str:
    percent = round(suggestion.share * 100)
    server = _server_text(suggestion.root_id, suggestion.server_subpath, root_names)
    return f"Suggested: {server} · {percent} % of its songs match"


def _folder_map(
    row: _Row, root_names: dict[str, str], server_folders: dict[str, list[str]]
) -> dict[str, object]:
    """The map the dialog reads for one watched folder."""
    return {
        "path": row.path,
        "name": row.name,
        "on": row.on,
        "mapped": row.mapped,
        "rootId": row.root_id,
        "serverSubpath": row.server_subpath,
        "localSubpath": row.local_subpath,
        "serverText": _server_text(row.root_id, row.server_subpath, root_names),
        "suggested": _suggestion_text(row.suggestion, root_names) if row.suggestion else "",
        "subfolders": list(row.subfolders),
        "serverFolders": list(server_folders.get(row.root_id, [])),
    }


def _save(
    store: RemoteStore, context: PluginContext, mappings: list[FolderMapping], direction: str
) -> None:
    """Write the mappings and the direction (a job thread)."""
    for mapping in mappings:
        store.save_mapping(mapping)
    set_sync_direction(context, direction)


class SyncSetupBackend(QObject):
    """The backend of ``ui/sync_setup.qml``: the steps, the folder rows and Compare."""

    changed = Signal()

    def __init__(
        self,
        context: PluginContext,
        connection: ConnectionManager,
        first_match: FirstMatchController,
        engine: SyncEngine,
    ) -> None:
        super().__init__()
        self._context = context
        self._connection = connection
        self._first_match = first_match
        self._engine = engine
        self._store = RemoteStore(context)
        self._step = 1
        self._loading = False
        self._error = ""
        self._direction = sync_direction(context)
        self._rows: list[_Row] = []
        self._root_names: dict[str, str] = {}
        self._server_folders: dict[str, list[str]] = {}

    # -- reading ---------------------------------------------------------------------------
    @Slot()
    def load(self) -> None:
        """Start again at step 1 and read the folders, in a job. The dialog calls it on opening."""
        self._step = 1
        self._error = ""
        self._loading = True
        self._direction = sync_direction(self._context)
        self.changed.emit()
        context = self._context
        store = self._store
        submit(
            context,
            "Reading your folders",
            lambda _job: read_folders(context, store),
            self._on_loaded,
            visible=False,
        )

    def _on_loaded(self, result: _Loaded | None, error: BaseException | None) -> None:
        self._loading = False
        if error is not None or result is None:
            self._rows = []
            self._error = str(error) or type(error).__name__
        else:
            self._root_names = result.root_names
            self._server_folders = result.server_folders
            self._rows = result.rows
        self.changed.emit()

    # -- properties ------------------------------------------------------------------------
    @Property(int, notify=changed)
    def step(self) -> int:
        return self._step

    @Property(str, notify=changed)
    def stepText(self) -> str:  # noqa: N802
        return f"Step {self._step} of {len(STEPS)} · {STEPS[self._step - 1]}"

    @Property(bool, notify=changed)
    def loading(self) -> bool:
        return self._loading

    @Property(str, notify=changed)
    def error(self) -> str:
        return self._error

    @Property(list, notify=changed)
    def folders(self) -> list[dict[str, object]]:
        return [_folder_map(row, self._root_names, self._server_folders) for row in self._rows]

    @Property(list, notify=changed)
    def serverRoots(self) -> list[dict[str, str]]:  # noqa: N802
        return [
            {"rootId": root_id, "name": name}
            for root_id, name in sorted(self._root_names.items(), key=lambda item: item[1].lower())
        ]

    @Property(str, notify=changed)
    def direction(self) -> str:
        return self._direction

    @Property(str, notify=changed)
    def directionText(self) -> str:  # noqa: N802
        return DIRECTION_TEXT[self._direction]

    @Property(bool, notify=changed)
    def canNext(self) -> bool:  # noqa: N802
        """Step 1 needs one folder on with a server folder; the other steps can always go on."""
        if self._step == 1:
            return not self._loading and any(row.on and row.root_id for row in self._rows)
        return self._step < len(STEPS)

    @Property(str, notify=changed)
    def recap(self) -> str:
        """One line per folder that syncs: this folder, the server folder, the direction."""
        direction = DIRECTION_TEXT[self._direction]
        lines = [
            f"{_local_text(row)} → "
            f"{_server_text(row.root_id, row.server_subpath, self._root_names)} · {direction}"
            for row in self._rows
            if row.on and row.root_id
        ]
        return "\n".join(lines)

    # -- editing the folders (the index is the row of the folder) ------------------------------
    def _row(self, index: int) -> _Row | None:
        return self._rows[index] if 0 <= index < len(self._rows) else None

    @Slot(int, bool)
    def setFolderOn(self, index: int, value: bool) -> None:  # noqa: N802
        row = self._row(index)
        if row is not None:
            row.on = bool(value)
            self.changed.emit()

    @Slot(int, str)
    def chooseRoot(self, index: int, root_id: str) -> None:  # noqa: N802
        """Pick a server root for the folder; its subfolder choice starts again at the root."""
        row = self._row(index)
        if row is not None and root_id in self._root_names:
            row.root_id = root_id
            row.server_subpath = ""
            self.changed.emit()

    @Slot(int, str)
    def chooseServerFolder(self, index: int, subpath: str) -> None:  # noqa: N802
        row = self._row(index)
        if row is not None:
            row.server_subpath = subpath
            self.changed.emit()

    @Slot(int, str)
    def chooseSubfolder(self, index: int, subfolder: str) -> None:  # noqa: N802
        """Start the sync at one subfolder of the watched folder; empty is the whole folder."""
        row = self._row(index)
        if row is not None:
            row.local_subpath = subfolder
            self.changed.emit()

    @Slot(str)
    def setDirection(self, value: str) -> None:  # noqa: N802
        if value in DIRECTION_TEXT:
            self._direction = value
            self.changed.emit()

    # -- steps -----------------------------------------------------------------------------
    @Slot()
    def next(self) -> None:
        if not self.canNext:
            return
        if self._step < len(STEPS):
            self._step += 1
            self._error = ""
            self.changed.emit()

    @Slot()
    def back(self) -> None:
        if self._step > 1:
            self._step -= 1
            self._error = ""
            self.changed.emit()

    # -- compare ---------------------------------------------------------------------------
    def _plan(self) -> list[FolderMapping]:
        """The mappings of the folders that sync. Raises ``ValueError`` with the sentence to show.

        A folder already linked to another server folder (or to another part of this one) is
        refused rather than moved: the link is changed in the Sync tab, where it is said plainly.
        """
        existing = {mapping.local_root_path: mapping for mapping in self._store.mappings()}
        plan: list[FolderMapping] = []
        for row in self._rows:
            if not row.on:
                continue
            if not row.root_id:
                raise ValueError(f"Choose the server folder for {row.name}.")
            mapping = FolderMapping(
                row.path,
                row.root_id,
                clean_subpath(row.server_subpath),
                checked_local_subpath(row.path, row.local_subpath),
            )
            before = existing.get(row.path)
            if before is not None and before != mapping:
                raise ValueError(
                    f"{row.name} is already linked to another server folder. Change the link in"
                    " Plugins > MTEE Remote, Sync tab."
                )
            plan.append(mapping)
        if not plan:
            raise ValueError("Choose at least one folder to sync.")
        return plan

    @Slot(result=bool)
    def compare(self) -> bool:
        """Save the choices and run the first match. False, with ``error`` set, when refused.

        The check reads the links here; the writes run in a job, then the match starts. The dialog
        closes only when this returns True.
        """
        self._error = ""
        if self._connection.client() is None:
            self._error = "Connect to the server first."
            self.changed.emit()
            return False
        try:
            plan = self._plan()
        except ValueError as error:
            self._error = str(error)
            self.changed.emit()
            return False
        store = self._store
        context = self._context
        direction = self._direction
        submit(
            context,
            "Saving the sync setup",
            lambda _job: _save(store, context, plan, direction),
            self._on_saved,
            visible=False,
        )
        return True

    def _on_saved(self, _result: None, error: BaseException | None) -> None:
        if error is not None:
            self._context.notify(str(error) or type(error).__name__)
            return
        self._engine.changed.emit()
        self._first_match.run(REF_COMPARE)
