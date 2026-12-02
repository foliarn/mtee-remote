"""What the backup dialog and the Sync page read and call (plan 145): a ``QObject`` of the folders.

Backup is by library folder: each ticked folder goes to its own collection ``music/<folder name>``
(``folders.py``). This backend holds the folder rows (ticked or not, new, with the comparison with
the server), the one-time tidy offer, the songs that are only on the server, and the actions:
tick and untick, back up, tidy, download. The dialog (opened after connecting, or from Set up) and
the Sync page use the same object. QML names are camel case, as Qt requires (``# noqa: N802``).
Graphical thread only, except the jobs.

The comparison (``preview.build_preview``) hashes the files that are not hashed yet, so it runs in a
job; ``analysing`` and ``analysisProgress`` tell the page. The rows carry what the mock-up shows:
``summary`` ("2,924 already on the server · 26 to send"), ``status`` ("Up to date", "Sending · 3
left", "Not backed up") and the ``new`` mark.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from PySide6.QtCore import Property, QObject, Signal, Slot

from mtee.plugins.api import JobContext, PluginContext

from ..connection import ConnectionManager
from ..engine import CONNECTED, SyncEngine
from ..first_match import SyncSummary, set_up_mappings, sync_is_set_up
from ..folders import (
    BackupFolder,
    backup_folders,
    mark_seen,
    plan_ticks,
    seen_root_ids,
    untick_folder,
)
from ..offload import format_size
from ..preview import FolderPreview, build_preview
from ..remote_only import (
    Collection,
    collection_track_ids,
    remote_only_collections,
    remote_only_songs,
)
from ..store import FolderMapping, RemoteStore
from ..tasks import submit
from ..tidy import TidyOffer, TidyResult, detect_loose, run_tidy

BACKUP_DIALOG_ID = "backup"
NOT_BACKED_UP = "Not backed up"
UP_TO_DATE = "Up to date"
ROOT_COLLECTION_LABEL = "Loose songs at the root"
_PROGRESS_STEP = 0.02


@dataclass(frozen=True)
class Analysis:
    """The result of the comparison job: the tidy offer, and the preview of each folder."""

    offer: TidyOffer | None
    previews: list[FolderPreview]


class _ProgressJob:
    """A job that also tells a function about its progress (the dialog's bar)."""

    def __init__(self, job: JobContext, on_progress: Callable[[float], None]) -> None:
        self._job = job
        self._on_progress = on_progress

    def raise_if_cancelled(self) -> None:
        self._job.raise_if_cancelled()

    def report_progress(self, progress: float) -> None:
        self._job.report_progress(progress)
        self._on_progress(progress)


def analyse(
    context: PluginContext, store: RemoteStore, job: JobContext, paths: list[str] | None = None
) -> Analysis:
    """Look for the tidy, then compare the folders with the server (job thread)."""
    offer = detect_loose(context, store)
    return Analysis(offer, build_preview(context, store, job, offer=offer, paths=paths))


def summary_text(preview: FolderPreview) -> str:
    """The comparison as a line: ``2,924 already on the server · 26 to send`` or ``140 to send``."""
    if preview.already:
        return f"{preview.already:,} already on the server · {preview.to_send:,} to send"
    return f"{preview.to_send:,} to send · {format_size(preview.bytes_to_send)}"


def moves_text(moves: int) -> str:
    """The line under a folder that the tidy moves into its collection."""
    return (
        f"{moves:,} songs at the root of music move into this collection when you back it up. "
        "Nothing is uploaded twice."
    )


def _plural(count: int, noun: str) -> str:
    return f"{count:,} {noun}" if count == 1 else f"{count:,} {noun}s"


class BackupBackend(QObject):
    """The backend of the backup dialog and of the Sync page's folders and server-only songs."""

    changed = Signal()

    def __init__(
        self,
        context: PluginContext,
        connection: ConnectionManager,
        engine: SyncEngine,
        download: Callable[[list[str]], None],
    ) -> None:
        super().__init__()
        self._context = context
        self._connection = connection
        self._engine = engine
        self._download = download
        self._store = RemoteStore(context)
        self._selected: set[str] = set()
        self._previews: dict[str, FolderPreview] = {}
        self._offer: TidyOffer | None = None
        self._analysing = False
        self._again = False
        self._progress = 0.0
        self._working = False
        engine.changed.connect(self._on_engine_changed)
        engine.sending_changed.connect(self.changed.emit)
        connection.stateChanged.connect(self._on_state)

    # -- state ---------------------------------------------------------------------------
    def _connected(self) -> bool:
        return self._connection.state == CONNECTED

    @Property(bool, notify=changed)
    def connected(self) -> bool:
        return self._connected()

    @Property(bool, notify=changed)
    def backupOn(self) -> bool:  # noqa: N802
        """Whether at least one library folder is ticked."""
        return bool(self._store.mappings())

    @Property(bool, notify=changed)
    def analysing(self) -> bool:
        """The comparison with the server runs (hashing included)."""
        return self._analysing

    @Property(float, notify=changed)
    def analysisProgress(self) -> float:  # noqa: N802
        return self._progress

    @Property(bool, notify=changed)
    def working(self) -> bool:
        """A backup or a tidy runs now: the buttons that start one are off."""
        return self._working

    @Property(bool, notify=changed)
    def shouldOffer(self) -> bool:  # noqa: N802
        """True while the person was never offered the backup and has no folder ticked.

        The window opens the dialog right after connecting when this is true; ``later`` and every
        tick make it false (they store the folders as shown).
        """
        return (
            self._connected()
            and not self._store.mappings()
            and not sync_is_set_up(self._context)
            and seen_root_ids(self._context) is None
        )

    # -- the folders -----------------------------------------------------------------------
    @Property(list, notify=changed)
    def folders(self) -> list[dict[str, Any]]:
        """One map per library folder, ticked or not, in the order of the library.

        Keys: ``path``, ``name``, ``collection``, ``serverPath`` (``music/<collection>``),
        ``ticked``, ``selected`` (the dialog's box), ``isNew`` (unticked, added after the offer),
        ``legacy`` (a mapping of an older version, tidied by ``runTidy``), ``status``,
        ``previewReady``, ``songs``, ``already``, ``toSend``, ``bytes``, ``bytesText``,
        ``summary``, ``moves`` and ``movesText`` (empty when no tidy concerns the folder).
        """
        pending = _pending_by_top(self._store)
        total_pending = sum(pending.values())
        rows = backup_folders(self._context, self._store)
        named = {row.collection for row in rows if row.ticked and row.collection}
        elsewhere = sum(pending.get(name, 0) for name in named)
        return [self._row(folder, pending, total_pending - elsewhere) for folder in rows]

    def _row(self, folder: BackupFolder, pending: dict[str, int], rest: int) -> dict[str, Any]:
        preview = self._previews.get(folder.path)
        left = (
            (pending.get(folder.collection, 0) if folder.collection else rest)
            if folder.ticked
            else 0
        )
        if not folder.ticked:
            status = NOT_BACKED_UP
        elif left:
            status = f"Sending · {left:,} left"
        else:
            status = UP_TO_DATE
        moves = preview.moves if preview is not None else 0
        return {
            "path": folder.path,
            "name": folder.name,
            "localText": os.path.normpath(folder.path),
            "serverText": folder.server_text,
            "collection": folder.collection,
            "serverPath": folder.server_text,
            "ticked": folder.ticked,
            "selected": folder.path in self._selected,
            "isNew": folder.new,
            "legacy": folder.legacy,
            "status": status,
            "sending": bool(left),
            "previewReady": preview is not None,
            "songs": preview.songs if preview is not None else 0,
            "already": preview.already if preview is not None else 0,
            "toSend": preview.to_send if preview is not None else 0,
            "bytes": preview.bytes_to_send if preview is not None else 0,
            "bytesText": format_size(preview.bytes_to_send) if preview is not None else "",
            "summary": summary_text(preview) if preview is not None else "",
            "moves": moves,
            "movesText": moves_text(moves) if moves else "",
        }

    @Property(dict, notify=changed)
    def tidyOffer(self) -> dict[str, Any]:  # noqa: N802
        """The one-time tidy, when the server has loose songs that match a library folder.

        Empty when there is none. Keys: ``available``, ``rootId`` (the library folder's id),
        ``path``, ``name`` (the collection), ``matched`` (the folder's songs found loose),
        ``moves`` (the server items that move), ``title`` and ``text`` (the dialog's notice).
        """
        offer = self._offer
        if offer is None:
            return {}
        return {
            "available": True,
            "rootId": offer.root_id,
            "path": offer.path,
            "name": offer.name,
            "matched": offer.matched,
            "moves": offer.moves,
            "title": f"Your server's songs match {offer.name}.",
            "text": f"They will be moved to music/{offer.name} (no re-upload).",
        }

    # -- the dialog's selection --------------------------------------------------------------
    @Property(int, notify=changed)
    def selectedCount(self) -> int:  # noqa: N802
        return len(self._selected)

    @Property(str, notify=changed)
    def startLabel(self) -> str:  # noqa: N802
        """'Back up 2 folders (12 GB)', or 'Back up' while nothing is ticked."""
        count = len(self._selected)
        if not count:
            return "Back up"
        size = sum(
            preview.bytes_to_send
            for path, preview in self._previews.items()
            if path in self._selected
        )
        return f"Back up {_plural(count, 'folder')} ({format_size(size)})"

    @Property(bool, notify=changed)
    def canStart(self) -> bool:  # noqa: N802
        return bool(self._selected) and self._connected() and not self._working

    @Slot(str, bool)
    def setSelected(self, path: str, value: bool) -> None:  # noqa: N802
        """Tick or untick a folder's box in the dialog; nothing is saved until ``start``."""
        if value:
            self._selected.add(path)
        else:
            self._selected.discard(path)
        self.changed.emit()

    @Slot()
    def later(self) -> None:
        """Close the offer without backing up: the folders count as shown, none is new."""
        self._selected.clear()
        mark_seen(self._context)
        self.changed.emit()

    @Slot()
    def start(self) -> None:
        """Back up the folders ticked in the dialog (the tidy first, for the folder it offers)."""
        self._back_up(sorted(self._selected))

    # -- ticking on the page -------------------------------------------------------------------
    @Slot(str, bool)
    def setTicked(self, path: str, value: bool) -> None:  # noqa: N802
        """Tick a folder (back it up) or untick it (only the mapping goes; nothing is deleted)."""
        if value:
            self._back_up([path])
            return
        untick_folder(self._store, path)
        self._engine.changed.emit()
        self.changed.emit()

    @Slot()
    def markFoldersSeen(self) -> None:  # noqa: N802
        """The page showed the folders: a new one is not new any more."""
        mark_seen(self._context)
        self.changed.emit()

    def _back_up(self, paths: list[str]) -> None:
        client = self._connection.client()
        if client is None:
            self._context.notify("Connect to the server first.")
            return
        if self._working:
            return
        offer = self._offer if self._offer is not None and self._offer.path in paths else None
        try:
            plan = plan_ticks(self._context, self._store, paths)
        except ValueError as error:
            self._context.notify(str(error))
            return
        mappings = [
            mapping for mapping in plan if offer is None or mapping.local_root_path != offer.path
        ]
        if not mappings and offer is None:
            return
        mark_seen(self._context)
        self._selected.clear()
        self._working = True
        self.changed.emit()
        context = self._context
        store = self._store
        submit(
            context,
            "Backing up your folders",
            lambda job: _back_up_job(context, store, client, job, mappings, offer),
            self._on_backed_up,
            summary=_backed_up_sentence,
        )

    def _on_backed_up(self, result: _BackedUp | None, error: BaseException | None) -> None:
        del result, error
        self._working = False
        self._finish()

    # -- the tidy --------------------------------------------------------------------------
    @Slot()
    def runTidy(self) -> None:  # noqa: N802
        """Move the loose songs into their collection on the server (no re-upload), in a job."""
        client = self._connection.client()
        offer = self._offer
        if client is None or offer is None or self._working:
            if client is None:
                self._context.notify("Connect to the server first.")
            return
        self._working = True
        self.changed.emit()
        context = self._context
        store = self._store
        submit(
            context,
            "Tidying your server",
            lambda job: run_tidy(context, store, client, job, offer),
            self._on_tidied,
            summary=TidyResult.sentence,
        )

    def _on_tidied(self, result: TidyResult | None, error: BaseException | None) -> None:
        del result, error
        self._working = False
        self._finish()

    def _finish(self) -> None:
        """After a backup or a tidy: the engine sends, the lists and the comparison read again."""
        self._context.availability_changed(None)
        self._context.refresh_ui()
        self._engine.changed.emit()
        self._engine.request_pass()
        self.refresh()

    # -- the comparison ----------------------------------------------------------------------
    @Slot()
    def refresh(self) -> None:
        """Compare the folders with the server in a job; a call made while one runs repeats it."""
        self.changed.emit()
        if not self._connected():
            return
        if self._analysing:
            self._again = True
            return
        self._analysing = True
        self._progress = 0.0
        self.changed.emit()
        context = self._context
        store = self._store
        submit(
            context,
            "Comparing your folders with the server",
            lambda job: analyse(
                context, store, cast(JobContext, _ProgressJob(job, self._on_progress))
            ),
            self._on_analysed,
            visible=False,
        )

    def _on_progress(self, progress: float) -> None:
        """Hashing moved (job thread): the bar follows, 50 steps in all."""
        if progress - self._progress < _PROGRESS_STEP and progress < 1.0:
            return
        self._progress = progress
        self._context.run_on_gui(self.changed.emit)

    def _on_analysed(self, result: Analysis | None, error: BaseException | None) -> None:
        self._analysing = False
        if error is not None:
            self._context.log.warning("Comparing the folders failed: %s", error)
        elif result is not None:
            self._offer = result.offer
            self._previews = {preview.path: preview for preview in result.previews}
        self.changed.emit()
        if self._again:
            self._again = False
            self.refresh()

    def _on_state(self, state: str) -> None:
        if state == CONNECTED:
            self.refresh()
        else:
            self.changed.emit()

    def _on_engine_changed(self) -> None:
        self.changed.emit()

    # -- the songs that are only on the server -----------------------------------------------------
    @Property(list, notify=changed)
    def remoteOnly(self) -> list[dict[str, Any]]:  # noqa: N802
        """The collections that hold songs only the server has, one map each.

        Keys: ``name`` (empty for songs at the root of ``music``), ``label``, ``songs``,
        ``songsText``, ``bytes``, ``bytesText``, ``folderReady`` (a folder of this computer
        already holds the collection) and ``note`` (what a download does with the folder).
        """
        return [_collection_row(item) for item in remote_only_collections(self._store)]

    @Property(int, notify=changed)
    def remoteOnlyCount(self) -> int:  # noqa: N802
        return sum(item.songs for item in remote_only_collections(self._store))

    @Property(str, notify=changed)
    def remoteOnlyText(self) -> str:  # noqa: N802
        return _plural(sum(item.songs for item in remote_only_collections(self._store)), "song")

    @Slot(str, int, int, result=list)
    def remoteOnlySongs(self, collection: str, limit: int, offset: int) -> list[dict[str, Any]]:  # noqa: N802
        """The remote-only songs of one collection (``trackId``, ``name``, ``path``, ``size``)."""
        return remote_only_songs(
            self._store, collection, limit=max(1, limit), offset=max(0, offset)
        )

    @Slot(str)
    def downloadSong(self, track_id: str) -> None:  # noqa: N802
        """Download one remote-only song into the folder of its collection."""
        self._download([track_id])

    @Slot(str)
    def downloadCollection(self, collection: str) -> None:  # noqa: N802
        """Download every remote-only song of a collection (its local folder is made if needed)."""
        ids = collection_track_ids(self._store, collection)
        if ids:
            self._download(ids)


@dataclass(frozen=True)
class _BackedUp:
    """What the backup job did: the songs the server already had, and the ones queued to send."""

    linked: int
    queued: int
    moved: int


def _back_up_job(
    context: PluginContext,
    store: RemoteStore,
    client: Any,
    job: JobContext,
    mappings: list[FolderMapping],
    offer: TidyOffer | None,
) -> _BackedUp:
    """Tidy the offered folder, then back up the other ticked ones (job thread)."""
    linked = queued = moved = 0
    if offer is not None:
        tidied = run_tidy(context, store, client, job, offer)
        moved = tidied.moved
        linked += tidied.linked
    if mappings:
        summary: SyncSummary = set_up_mappings(context, store, client, mappings, job)
        linked += summary.linked
        queued += summary.queued
    return _BackedUp(linked, queued, moved)


def _backed_up_sentence(result: _BackedUp) -> str:
    text = f"Backup is on: {result.linked:,} songs already on the server, {result.queued:,} to send"
    if result.moved:
        text += f", {result.moved:,} moved into their collection"
    return text + "."


def _collection_row(item: Collection) -> dict[str, Any]:
    label = item.name or ROOT_COLLECTION_LABEL
    if item.folder_ready:
        note = "Already in your library as entries, only the files are missing."
    else:
        note = (
            f"The folder {item.new_folder} will be created on this computer and added to your "
            "library when you download."
        )
    return {
        "name": item.name,
        "label": label,
        "songs": item.songs,
        "songsText": _plural(item.songs, "song"),
        "bytes": item.size_bytes,
        "bytesText": format_size(item.size_bytes),
        "folderReady": item.folder_ready,
        "note": note,
    }


def _pending_by_top(store: RemoteStore) -> dict[str, int]:
    """The songs waiting to be sent, counted by the top folder (collection) of their server path."""
    rows = store.connection().execute(
        "SELECT top, COUNT(*) AS n FROM ("
        " SELECT substr(p, 1, instr(p || '/', '/') - 1) AS top FROM ("
        "  SELECT json_extract(payload_json, '$.relative_path') AS p FROM remote_queue"
        "  WHERE state IN ('pending', 'running') AND kind IN ('upload', 'replace'))"
        " WHERE p IS NOT NULL) GROUP BY top"
    )
    return {str(row["top"]): int(row["n"]) for row in rows.fetchall()}
