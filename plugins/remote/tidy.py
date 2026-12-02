"""The one-time tidy (plan 145, variant 3b): loose songs at the root of ``music`` into a collection.

Before collections, a library folder could be synced to the whole root, so its songs sit at the
root of ``music`` (``d&b/x.flac``) instead of under ``music/<folder name>/``. ``detect_loose`` finds
that: it compares the library folders with the server items that are under no collection, and offers
the folder whose tracks the loose items match (by relative path, at least half of its tracks). It
reads the stored catalog and the library only: no file is hashed and nothing is asked of the server.

``run_tidy`` moves the offered items into ``music/<name>/`` with server moves (``move_item``: the
songs are not uploaded again), keeps the links and the stored server rows right, and then backs the
folder up under its collection (``first_match.set_up_mappings``), which replaces the old mapping.
A move the server refuses (the new path is taken, the item is gone) is skipped and counted; a
server that cannot be reached stops the run, and the next run continues where it stopped, because
the moved items are no longer loose.

Which items move: the loose items whose path is the relative path of a track of the folder, and the
other loose items below a top folder of that folder (the songs of a collection that this computer
does not hold, for example the ones that were freed here).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from mtee.plugins.api import JobContext, PluginContext

from .client import ApiError, RemoteClient
from .first_match import owned_tracks, set_up_mappings
from .folders import backup_folders, music_root_id
from .sources import server_row, show_as_server_only
from .store import FolderMapping, RemoteStore, ServerRow, upsert_server_item, write_log

# A folder is offered when this share of its tracks is found loose on the server.
MAJORITY = 0.5


@dataclass(frozen=True)
class LooseItem:
    """A server item at the root of ``music``, with its path before the move."""

    item_id: str
    relative_path: str


@dataclass(frozen=True)
class TidyOffer:
    """What the tidy would do: which library folder, which collection, which items move.

    ``matched`` counts the folder's tracks found loose on the server out of ``songs``; ``items``
    are the server items that move (the matched ones and the other songs of the same folders).
    """

    root_id: str
    path: str
    name: str
    server_root_id: str
    matched: int
    songs: int
    items: tuple[LooseItem, ...]

    @property
    def moves(self) -> int:
        return len(self.items)


@dataclass(frozen=True)
class TidyResult:
    """What a tidy did: the items moved, the ones the server refused, the songs linked after."""

    moved: int
    skipped: int
    linked: int

    def sentence(self) -> str:
        noun = "song" if self.moved == 1 else "songs"
        text = f"{self.moved:,} {noun} moved into their collection on the server"
        if self.skipped:
            text += f", {self.skipped:,} left where they were"
        return text + "."


def loose_items(
    store: RemoteStore, server_root_id: str, mappings: Sequence[FolderMapping]
) -> list[ServerRow]:
    """The stored items of the root that sit under no collection (no mapping's folder holds them).

    A mapping to the whole root (the legacy one) holds nothing as a collection: its songs are the
    loose ones the tidy is made for.
    """
    prefixes = tuple(
        mapping.server_subpath.casefold() + "/"
        for mapping in mappings
        if mapping.server_subpath and mapping.server_root_id == server_root_id
    )
    return [
        row
        for row in store.server_items(server_root_id)
        if not row.relative_path.casefold().startswith(prefixes)
    ]


def detect_loose(context: PluginContext, store: RemoteStore) -> TidyOffer | None:
    """The folder whose songs sit loose at the root of ``music``, or None when nothing does.

    Runs on a job thread (it lists the library). A folder that is ticked into a collection already,
    or that starts at a local subfolder, is not considered.
    """
    server_root_id = music_root_id(context, store)
    if server_root_id is None:
        return None
    mappings = store.mappings()
    loose = loose_items(store, server_root_id, mappings)
    if not loose:
        return None
    by_path = {row.relative_path.casefold(): row for row in loose}
    folders = {folder.path: folder for folder in backup_folders(context, store)}
    candidates = [
        folder
        for folder in folders.values()
        if folder.mapping is None
        or (folder.mapping.server_subpath == "" and not folder.mapping.local_subpath)
    ]
    scope = [FolderMapping(folder.path, server_root_id, "", "") for folder in candidates]
    owned = owned_tracks(context, scope)
    best: tuple[int, TidyOffer] | None = None
    for index, folder in enumerate(candidates):
        relatives = [entry.relative for entry in owned if entry.mapping == index]
        if not relatives:
            continue
        found = [relative for relative in relatives if relative.casefold() in by_path]
        if not found or len(found) < len(relatives) * MAJORITY:
            continue
        tops = {relative.split("/")[0].casefold() for relative in relatives if "/" in relative}
        wanted = {relative.casefold() for relative in relatives}
        items = tuple(
            LooseItem(row.item_id, row.relative_path)
            for row in loose
            if _belongs(row, wanted, tops)
        )
        offer = TidyOffer(
            root_id=folder.root_id,
            path=folder.path,
            name=folder.target,
            server_root_id=server_root_id,
            matched=len(found),
            songs=len(relatives),
            items=items,
        )
        if best is None or offer.matched > best[0]:
            best = (offer.matched, offer)
    return None if best is None else best[1]


def _belongs(row: ServerRow, wanted: set[str], tops: set[str]) -> bool:
    """Whether a loose item belongs to a folder: its path, or a top folder, is the folder's."""
    path = row.relative_path
    if path.casefold() in wanted:
        return True
    return "/" in path and path.split("/")[0].casefold() in tops


def run_tidy(
    context: PluginContext,
    store: RemoteStore,
    client: RemoteClient,
    job: JobContext,
    offer: TidyOffer,
) -> TidyResult:
    """Move the offered items into their collection, then back the folder up there (job thread)."""
    moved = skipped = 0
    total = len(offer.items)
    for index, loose in enumerate(offer.items):
        job.raise_if_cancelled()
        target = f"{offer.name}/{loose.relative_path}"
        try:
            item = client.move_item(loose.item_id, target)
        except ApiError as error:
            if error.status not in (404, 409) and error.code != "path_taken":
                raise
            skipped += 1
            with store.transaction() as conn:
                write_log(conn, f"Not moved to {target}: {error.message}", "warning")
            continue
        _store_move(context, store, item)
        moved += 1
        if total:
            job.report_progress((index + 1) / total)
    mapping = FolderMapping(offer.path, offer.server_root_id, offer.name, "")
    summary = set_up_mappings(context, store, client, [mapping], job)
    with store.transaction() as conn:
        write_log(conn, f"Tidied {offer.path}: {moved} songs moved into {offer.name}.")
    return TidyResult(moved, skipped, summary.linked)


def _store_move(context: PluginContext, store: RemoteStore, item: dict[str, Any]) -> None:
    """Record a move the server made: the item's row, the link's path, the server-only track."""
    row = server_row(item)
    with store.transaction() as conn:
        upsert_server_item(conn, row)
        conn.execute(
            "UPDATE remote_links SET server_path = ? WHERE item_id = ?",
            (row.relative_path, row.item_id),
        )
        source = conn.execute(
            "SELECT source_track_id FROM remote_server_items WHERE item_id = ?", (row.item_id,)
        ).fetchone()
    if source is not None and source["source_track_id"] is not None:
        # The song is only on the server: its track carries the path, so it is stored again.
        show_as_server_only(context, store, row.item_id, row.relative_path, row.metadata_json)
