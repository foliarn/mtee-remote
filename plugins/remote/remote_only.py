"""The songs that are only on the server (plan 145), by collection, and their download.

A server song with no local file is *remote only* (its row has a server-only track,
``source_track_id``). Server songs never download by themselves: the Sync page lists the remote-only
songs of each collection (the top folder under ``music``; songs at the very root have the empty
collection) and downloads one song or a whole collection.

A song downloads into the folder of the mapping that holds its path, at the same relative path (the
download code is ``offload.download_tracks``). A collection that no mapping holds, for example
``vinyles`` that only the server has, gets a local folder named like it: it is created next to the
first ticked library folder (or the first library folder), added to the library
(``context.library.add_root``), and mapped to the collection, so it is ticked from then on.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from mtee.plugins.api import CapabilityUnavailableError, PluginContext

from .fetch import _location
from .folders import mark_seen, unique_name
from .store import FolderMapping, RemoteStore

_CHUNK = 400
_INVALID_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
NO_LIBRARY_FOLDER = "Add a folder to your library first: the songs need a place on this computer."
NO_ROOT_API = (
    "This version of MTEE cannot add a library folder for the download yet. "
    "Update MTEE, or add the folder to your library yourself."
)


class FolderError(Exception):
    """The folder of a download cannot be made; the message is the sentence the person reads."""

    readable = True


@dataclass(frozen=True)
class Collection:
    """The remote-only songs of one collection.

    ``folder_ready`` is true when a mapping already holds the collection, so a download goes to its
    local folder; otherwise the download creates the folder (``new_folder`` says its name).
    """

    name: str
    songs: int
    size_bytes: int
    folder_ready: bool

    @property
    def new_folder(self) -> str:
        return "" if self.folder_ready else _safe_name(self.name)


def collection_of(relative_path: str) -> str:
    """The collection of a server path: its top folder, or empty for a file at the root."""
    parts = PurePosixPath(relative_path).parts
    return parts[0] if len(parts) > 1 else ""


def remote_only_collections(store: RemoteStore) -> list[Collection]:
    """The remote-only songs counted per collection, the collection names sorted."""
    mappings = store.mappings()
    totals: dict[tuple[str, str], list[int]] = {}
    rows = store.connection().execute(
        "SELECT root_id, relative_path, size_bytes FROM remote_server_items"
        " WHERE source_track_id IS NOT NULL"
    )
    for row in rows.fetchall():
        key = (str(row["root_id"]), collection_of(str(row["relative_path"])))
        entry = totals.setdefault(key, [0, 0])
        entry[0] += 1
        entry[1] += int(row["size_bytes"])
    collections = [
        Collection(
            name=name,
            songs=count,
            size_bytes=size,
            folder_ready=_has_folder(mappings, root_id, name),
        )
        for (root_id, name), (count, size) in totals.items()
    ]
    return sorted(collections, key=lambda item: (item.name.casefold(), item.name))


def remote_only_songs(
    store: RemoteStore, collection: str, *, limit: int = 50, offset: int = 0
) -> list[dict[str, Any]]:
    """The remote-only songs of one collection, by path: one map per song.

    A map holds ``trackId`` (the server-only track), ``itemId``, ``name`` (the file name),
    ``path`` (the path on the server) and ``size`` (bytes).
    """
    rows = store.connection().execute(
        "SELECT item_id, relative_path, size_bytes, source_track_id FROM remote_server_items"
        " WHERE source_track_id IS NOT NULL ORDER BY relative_path, item_id"
    )
    songs = [
        {
            "trackId": str(row["source_track_id"]),
            "itemId": str(row["item_id"]),
            "name": PurePosixPath(str(row["relative_path"])).name,
            "path": str(row["relative_path"]),
            "size": int(row["size_bytes"]),
        }
        for row in rows.fetchall()
        if collection_of(str(row["relative_path"])) == collection
    ]
    return songs[offset : offset + limit]


def collection_track_ids(store: RemoteStore, collection: str) -> list[str]:
    """The server-only track ids of every remote-only song of a collection."""
    rows = store.connection().execute(
        "SELECT relative_path, source_track_id FROM remote_server_items"
        " WHERE source_track_id IS NOT NULL ORDER BY relative_path"
    )
    return [
        str(row["source_track_id"])
        for row in rows.fetchall()
        if collection_of(str(row["relative_path"])) == collection
    ]


def prepare_folders(
    context: PluginContext, store: RemoteStore, track_ids: Sequence[str]
) -> list[str]:
    """Make the local folder of every collection the songs need; return the folders created.

    Graphical thread (adding a library folder). Raises ``FolderError`` with the sentence to show.
    A collection that a mapping holds needs nothing.
    """
    needed: dict[tuple[str, str], None] = {}
    for chunk in _chunks(list(dict.fromkeys(track_ids))):
        marks = ", ".join("?" for _ in chunk)
        found = store.connection().execute(
            "SELECT root_id, relative_path FROM remote_server_items"
            f" WHERE source_track_id IN ({marks})",
            chunk,
        )
        for row in found.fetchall():
            needed[(str(row["root_id"]), collection_of(str(row["relative_path"])))] = None
    created: list[str] = []
    for root_id, collection in needed:
        if _has_folder(store.mappings(), root_id, collection):
            continue
        created.append(make_collection_folder(context, store, root_id, collection))
    return created


def make_collection_folder(
    context: PluginContext, store: RemoteStore, root_id: str, collection: str
) -> str:
    """Create the local folder of a collection, add it to the library and map it; return its path.

    The folder is named like the collection and made in the parent folder of the first ticked
    library folder (the first library folder when none is ticked). A name already taken by another
    mapped folder gets a suffix. The new folder is ticked: its mapping is saved.
    """
    if not collection:
        raise FolderError(
            "These songs are at the root of the server's music folder. "
            "Tidy the server in Sync first, then download them."
        )
    roots = [Path(root.path) for root in context.library.roots()]
    if not roots:
        raise FolderError(NO_LIBRARY_FOLDER)
    mapped = {mapping.local_root_path for mapping in store.mappings()}
    anchor = next((path for path in roots if str(path) in mapped), roots[0])
    taken = {path.name.casefold() for path in roots if str(path) in mapped}
    name = unique_name(_safe_name(collection), taken)
    folder = anchor.parent / name
    folder.mkdir(parents=True, exist_ok=True)
    add = getattr(context.library, "add_root", None)
    if add is None:
        raise FolderError(NO_ROOT_API)
    try:
        root = add(folder)
    except (CapabilityUnavailableError, AttributeError) as error:
        raise FolderError(NO_ROOT_API) from error
    except (OSError, ValueError) as error:
        raise FolderError(
            f"The folder {folder} could not be added to the library: {error}"
        ) from error
    store.save_mapping(FolderMapping(str(root.path), root_id, collection, ""))
    mark_seen(context, [root.root_id])
    return str(root.path)


def _has_folder(mappings: Sequence[FolderMapping], root_id: str, collection: str) -> bool:
    """Whether a mapping holds the songs of a collection (the whole root counts)."""
    probe = f"{collection}/x" if collection else "x"
    return _location(list(mappings), root_id, probe) is not None


def _safe_name(collection: str) -> str:
    """The collection as a folder name of this computer."""
    cleaned = _INVALID_NAME.sub("_", collection).strip(" .")
    return cleaned or "Songs"


def _chunks(values: list[str]) -> list[list[str]]:
    return [values[start : start + _CHUNK] for start in range(0, len(values), _CHUNK)]
