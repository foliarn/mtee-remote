"""Backup by library folder (plan 145): which library folders are backed up, and where they go.

The server has one library root, ``music``. It holds *collections*: a library folder that is ticked
is backed up to ``music/<folder name>/...``, so the person never picks a server folder. A mapping of
the plugin (``remote_mappings``) is one ticked library folder: ``server_subpath`` is its collection
name, ``local_subpath`` stays empty. A folder that two ticks would give the same name gets a suffix
(``Music``, ``Music 2``, ``Music 3``), and a name that another mapping holds counts as taken.

Backup is off until the person ticks a folder, and unticking only removes the mapping: the links,
the server items and the files stay (nothing is deleted on the server). A mapping made before this
plan can still be the whole root (``server_subpath`` empty), or start at a local subfolder; such a
mapping is *legacy*: it keeps working, and the one-time tidy (``tidy.py``) moves its songs into
their collection.

A library folder that is added after the person was offered the backup is *new*: it shows unticked,
with a mark, until the person ticks it or the Sync page has shown it once (``mark_seen``). The set
of the folders already shown is kept in the plugin settings (``seen_roots``); while it was never
stored, backup was never offered and no folder is new.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from mtee.plugins.api import PluginContext

from .store import FolderMapping, RemoteStore

ROOTS_KEY = "server_roots"
SEEN_KEY = "seen_roots"
MUSIC = "music"
_FALLBACK_NAME = "Music"


@dataclass(frozen=True)
class BackupFolder:
    """One library folder as the backup shows it: its collection, and whether it is ticked.

    ``collection`` is the mapping's server folder for a ticked folder, and the name that ticking
    would give for an unticked one. A legacy mapping has an empty collection until the tidy, and
    ``target`` is the collection the tidy would move its songs into (``collection`` otherwise).
    """

    root_id: str
    path: str
    name: str
    collection: str
    ticked: bool
    new: bool
    legacy: bool
    mapping: FolderMapping | None
    target: str

    @property
    def server_text(self) -> str:
        """The server path as the page shows it: ``music/<collection>``."""
        return f"{MUSIC}/{self.collection}" if self.collection else MUSIC


def clean_subpath(text: str) -> str:
    """Return a subfolder as a POSIX path without empty parts, or raise ``ValueError``."""
    parts: list[str] = []
    for raw in text.replace("\\", "/").split("/"):
        part = raw.strip()
        if not part:
            continue
        if part in (".", ".."):
            raise ValueError("The subfolder must not contain '.' or '..'.")
        parts.append(part)
    return "/".join(parts)


def folder_name(path: str | Path) -> str:
    """The name of a library folder: its last part, or the drive letter of a drive root."""
    folder = Path(path)
    return folder.name or folder.drive.rstrip(":\\/") or _FALLBACK_NAME


def unique_name(base: str, taken: set[str]) -> str:
    """``base``, or ``base 2``, ``base 3``... the first one ``taken`` does not hold (lower case)."""
    candidate = base
    number = 2
    while candidate.casefold() in taken:
        candidate = f"{base} {number}"
        number += 1
    return candidate


def server_root_names(context: PluginContext) -> dict[str, str]:
    """The names of the server roots, as the catalog read stored them (``{root_id: name}``)."""
    stored = context.settings.get_json(ROOTS_KEY, None)
    if not isinstance(stored, dict):
        return {}
    roots = stored.get("roots", {})
    if not isinstance(roots, dict):
        return {}
    return {str(key): str(value) for key, value in roots.items()}


def music_root_id(context: PluginContext, store: RemoteStore) -> str | None:
    """The server root that holds the collections: the account's one root (``music``).

    With several roots the one named ``music`` wins, then the root an existing mapping uses, then
    the first by name. None while no root is known (not connected yet).
    """
    names = server_root_names(context)
    if len(names) == 1:
        return next(iter(names))
    for root_id, name in sorted(names.items(), key=lambda item: item[1].casefold()):
        if name.casefold() == MUSIC:
            return root_id
    for mapping in store.mappings():
        if mapping.server_root_id in names:
            return mapping.server_root_id
    if names:
        return min(names, key=lambda root_id: (names[root_id].casefold(), root_id))
    return None


def seen_root_ids(context: PluginContext) -> set[str] | None:
    """The library folders the person was already shown; None while backup was never offered."""
    raw = context.settings.get_json(SEEN_KEY, None)
    ids = raw.get("ids") if isinstance(raw, dict) else None
    if not isinstance(ids, list):
        return None
    return {str(value) for value in ids}


def mark_seen(context: PluginContext, root_ids: Sequence[str] | None = None) -> None:
    """Remember that these library folders were shown (every folder of the library by default)."""
    if root_ids is None:
        root_ids = [root.root_id for root in context.library.roots()]
    seen = seen_root_ids(context) or set()
    context.settings.set_json(SEEN_KEY, {"ids": sorted(seen | set(root_ids))})


def backup_is_on(store: RemoteStore) -> bool:
    """Whether at least one library folder is ticked (a mapping exists)."""
    return bool(store.mappings())


def backup_folders(context: PluginContext, store: RemoteStore) -> list[BackupFolder]:
    """Every library folder, in the order of the library, ticked or not.

    The proposed collection of an unticked folder avoids the names the mappings hold and the names
    proposed to the folders before it, so the same names come back until a tick changes them.
    """
    mappings = {mapping.local_root_path: mapping for mapping in store.mappings()}
    taken = {mapping.server_subpath.casefold() for mapping in mappings.values()}
    seen = seen_root_ids(context)
    rows: list[BackupFolder] = []
    for root in context.library.roots():
        path = str(root.path)
        mapping = mappings.get(path)
        if mapping is not None:
            collection = mapping.server_subpath
            legacy = not collection or bool(mapping.local_subpath)
            target = collection
            if not collection:
                target = unique_name(folder_name(path), taken)
                taken.add(target.casefold())
        else:
            collection = unique_name(folder_name(path), taken)
            taken.add(collection.casefold())
            legacy = False
            target = collection
        rows.append(
            BackupFolder(
                root_id=root.root_id,
                path=path,
                name=folder_name(path),
                collection=collection,
                ticked=mapping is not None,
                new=mapping is None and seen is not None and root.root_id not in seen,
                legacy=legacy,
                mapping=mapping,
                target=target,
            )
        )
    return rows


def plan_ticks(
    context: PluginContext, store: RemoteStore, paths: Sequence[str]
) -> list[FolderMapping]:
    """The mappings that ticking ``paths`` adds; nothing is written.

    Raises ``ValueError`` (a sentence for the person) when no server root is known, or when a path
    is not a library folder. A folder that is ticked already is left out. Each new mapping starts
    at the whole library folder and goes to the collection that the folder row shows.
    """
    root_id = music_root_id(context, store)
    if root_id is None:
        raise ValueError("Connect to the server first.")
    by_path = {folder.path: folder for folder in backup_folders(context, store)}
    taken = {mapping.server_subpath.casefold() for mapping in store.mappings()}
    plan: list[FolderMapping] = []
    for path in dict.fromkeys(paths):
        folder = by_path.get(path)
        if folder is None:
            raise ValueError("This folder is no longer a folder of the library.")
        if folder.ticked:
            continue
        name = unique_name(folder.collection, taken)
        taken.add(name.casefold())
        plan.append(FolderMapping(path, root_id, name, ""))
    return plan


def untick_folder(store: RemoteStore, path: str) -> None:
    """Stop backing up a folder: only its mapping goes; links, server items and files stay."""
    store.remove_mapping(path)
