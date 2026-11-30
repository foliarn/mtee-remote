"""Offline folders (plan 141): a server folder kept on this computer without syncing it.

A mapping made here is the whole server root to a whole watched folder. The files then land under
the watched folder at their server path. Sync stays off: nothing is uploaded and no first match
runs.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from .store import FolderMapping, RemoteStore

ONE_FOLDER_SENTENCE = (
    "Make the offline copies of one server folder at a time: a watched folder keeps one link."
)


def map_roots_to_folder(
    store: RemoteStore, root_ids: Sequence[str], local_root: str
) -> list[FolderMapping]:
    """Save the mapping of whole server roots to a whole watched folder, and return them.

    Everything is checked before anything is written. Raises ``ValueError`` when the watched folder
    is already linked to another server folder, or when more than one server root is given: one
    watched folder keeps one mapping.
    """
    roots = list(dict.fromkeys(root_ids))
    if len(roots) > 1:
        raise ValueError(ONE_FOLDER_SENTENCE)
    existing = store.mappings()
    for root_id in roots:
        for mapping in existing:
            if mapping.local_root_path == local_root and mapping.server_root_id != root_id:
                raise ValueError("This folder is already linked to another server folder.")
    mappings = [FolderMapping(local_root, root_id, "", "") for root_id in roots]
    for mapping in mappings:
        store.save_mapping(mapping)
    return mappings


def map_root_to_folder(store: RemoteStore, root_id: str, local_root: str) -> FolderMapping:
    """Save the mapping of a whole server root to a whole watched folder, and return it.

    Raises ``ValueError`` when the watched folder is already linked to another server folder: one
    watched folder keeps one mapping.
    """
    return map_roots_to_folder(store, [root_id], local_root)[0]


def unmapped_roots(store: RemoteStore, root_ids: Iterable[str]) -> set[str]:
    """The server root ids of ``root_ids`` that no mapping covers."""
    covered = {mapping.server_root_id for mapping in store.mappings()}
    return {root_id for root_id in root_ids if root_id not in covered}
