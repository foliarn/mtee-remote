"""The per-folder preview of the backup (plan 145): what is on the server, and what would be sent.

For each library folder: how many songs it holds, how many the server has already (``already``),
how many would be sent (``to_send``) and their size. It is the first match, run on one folder at a
time and written nowhere: the local tracks are hashed (the hash cache answers for a file that did
not change; a new file is hashed on the job, with progress) and matched with the server items of
the folder's collection by the same rules as the first match (``matcher.match``). On an empty
server everything is to send; on a full one what the server holds is recognised.

The server items come from the stored catalog (``remote_server_items``), not from the network. When
a tidy is offered for a folder (``tidy.TidyOffer``), the loose items it would move into the
collection count as being in it, and ``moves`` says how many. A folder with a legacy mapping is
compared with what its mapping holds.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass

from mtee.plugins.api import JobContext, PluginContext

from .first_match import owned_tracks
from .folders import BackupFolder, backup_folders, music_root_id
from .hashing import hash_tracks
from .matcher import UNREADABLE, LocalTrack, ServerItem, match
from .store import FolderMapping, RemoteStore, ServerRow
from .tidy import TidyOffer


@dataclass(frozen=True)
class FolderPreview:
    """The comparison of one library folder with its collection on the server."""

    path: str
    name: str
    collection: str
    songs: int
    already: int
    to_send: int
    bytes_to_send: int
    duplicates: int
    unreadable: int
    moves: int


def build_preview(
    context: PluginContext,
    store: RemoteStore,
    job: JobContext,
    *,
    offer: TidyOffer | None = None,
    paths: Sequence[str] | None = None,
) -> list[FolderPreview]:
    """Compare the folders (``paths``, or every library folder) with the server; a job thread.

    Every library folder takes part in who owns which track (a folder inside another one gives its
    tracks to the deeper folder), but only the asked folders are hashed and reported.
    """
    root_id = music_root_id(context, store)
    folders = backup_folders(context, store)
    if root_id is None or not folders:
        return []
    wanted = {folder.path for folder in folders} if paths is None else set(paths)
    scope = [_scope_of(folder, root_id) for folder in folders]
    owned = owned_tracks(context, scope)
    readable = [
        entry.track.track_id
        for entry in owned
        if entry.readable and folders[entry.mapping].path in wanted
    ]
    hashed = hash_tracks(context, readable, job)
    server_rows = store.server_items(root_id)
    previews: list[FolderPreview] = []
    for index, folder in enumerate(folders):
        if folder.path not in wanted:
            continue
        entries = [entry for entry in owned if entry.mapping == index]
        local: list[LocalTrack] = []
        sizes: dict[str, int] = {}
        for entry in entries:
            hashes = hashed.hashes.get(entry.track.track_id)
            sizes[entry.track.track_id] = _size(entry.track.path)
            local.append(
                LocalTrack(
                    entry.track.track_id,
                    entry.relative,
                    hashes.sha256 if hashes else None,
                    hashes.audio_hash if hashes else None,
                )
            )
        moving = offer is not None and offer.path == folder.path
        items = _items_of(server_rows, scope[index], offer if moving else None)
        result = match(local, items)
        previews.append(
            FolderPreview(
                path=folder.path,
                name=folder.name,
                collection=folder.collection,
                songs=len(entries),
                already=len(result.matched) + len(result.tags_differ),
                to_send=len(result.to_upload),
                bytes_to_send=sum(sizes[track.track_id] for track in result.to_upload),
                duplicates=sum(1 for item in result.not_matched if item.reason != UNREADABLE),
                unreadable=sum(1 for item in result.not_matched if item.reason == UNREADABLE),
                moves=offer.moves if moving and offer is not None else 0,
            )
        )
    return previews


def _scope_of(folder: BackupFolder, root_id: str) -> FolderMapping:
    """The mapping a folder has, or the one ticking it would make."""
    return folder.mapping or FolderMapping(folder.path, root_id, folder.collection, "")


def _items_of(
    rows: Sequence[ServerRow], scope: FolderMapping, offer: TidyOffer | None
) -> list[ServerItem]:
    """The server items of a mapping's collection, with paths relative to it.

    The items a tidy would move into the collection are in it too, under the path they have now.
    """
    moving = {item.item_id for item in offer.items} if offer is not None else set()
    prefix = scope.server_subpath + "/" if scope.server_subpath else ""
    items: list[ServerItem] = []
    for row in rows:
        if row.item_id in moving:
            inside = row.relative_path
        elif row.relative_path.startswith(prefix):
            inside = row.relative_path[len(prefix) :]
        else:
            continue
        items.append(
            ServerItem(
                item_id=row.item_id,
                root_id=row.root_id,
                relative_path=inside,
                sha256=row.sha256 or "",
                audio_hash=row.audio_hash or None,
                revision=row.revision,
                item_path=row.relative_path,
                size_bytes=row.size_bytes,
                metadata_json=row.metadata_json,
                updated_at_utc=row.updated_at_utc,
            )
        )
    return items


def _size(path: object) -> int:
    try:
        return os.stat(str(path)).st_size
    except OSError:
        return 0
