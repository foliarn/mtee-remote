"""Helpers of the backup tests (plan 145): a library of small files, a catalog, a fake server.

The files hold plain bytes (no audio): their SHA-256 is the key of the match, and the audio hash is
left empty because ffmpeg cannot read them. The catalog rows are written by hand into the plugin's
table, as the catalog read would write them; ``FakeClient`` answers what the backup asks of the
server (the items of a folder, a move) from a dict.
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.plugins.remote.helpers import FakeLibrary, make_context, track

from mtee.plugins.api import PluginContext
from mtee.plugins.remote.client import ApiError  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    RemoteStore,
    ServerRow,
    upsert_server_item,
)

ROOT_ID = "root-music"


def sha_of(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


@dataclass
class Backup:
    """A computer with library folders, the plugin's tables, and a stored server catalog."""

    context: PluginContext
    store: RemoteStore
    library: FakeLibrary
    folders: dict[str, Path]
    contents: dict[str, bytes]

    def add_server_item(
        self, item_id: str, path: str, content: bytes | None = None, *, root_id: str = ROOT_ID
    ) -> dict[str, Any]:
        """Store a server item (as the catalog read does) whose bytes are ``content``."""
        data = content if content is not None else self.contents.get(path, path.encode())
        item = server_item(item_id, path, data, root_id=root_id)
        with self.store.transaction() as conn:
            upsert_server_item(conn, row_of(item))
        return item


def server_item(
    item_id: str, path: str, content: bytes, *, root_id: str = ROOT_ID
) -> dict[str, Any]:
    """The item of the server as its API returns it."""
    return {
        "item_id": item_id,
        "root_id": root_id,
        "relative_path": path,
        "size_bytes": len(content),
        "sha256": sha_of(content),
        "audio_hash": None,
        "revision": 1,
        "metadata": None,
        "updated_at_utc": "2026-12-01T00:00:00Z",
    }


def row_of(item: Mapping[str, Any]) -> ServerRow:
    return ServerRow(
        item_id=str(item["item_id"]),
        root_id=str(item["root_id"]),
        relative_path=str(item["relative_path"]),
        size_bytes=int(item["size_bytes"]),
        sha256=str(item["sha256"]),
        audio_hash=None,
        revision=int(item["revision"]),
        metadata_json=None,
        updated_at_utc=str(item["updated_at_utc"]),
    )


def make_backup(
    tmp_path: Path, folders: Mapping[str, list[str]], *, root_name: str = "music"
) -> Backup:
    """Library folders named like the keys of ``folders``, each holding the listed files.

    A key may be a name or a path under ``tmp_path`` (``"a/Music"``). The content of a file is its
    folder and path, so two files with the same relative path in two folders differ.
    """
    paths: dict[str, Path] = {}
    contents: dict[str, bytes] = {}
    tracks = []
    old = time.time() - 60
    for key, relatives in folders.items():
        root = tmp_path / "library" / key
        paths[key] = root
        root.mkdir(parents=True, exist_ok=True)
        for relative in relatives:
            data = f"{key}:{relative}".encode()
            file = root / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
            os.utime(file, (old, old))
            contents[relative] = data
            tracks.append(track(f"{key}/{relative}", file))
    library = FakeLibrary(list(paths.values()), tracks)
    context = make_context(tmp_path / "plugin", library)
    context.settings.set_json("server_roots", {"roots": {ROOT_ID: root_name}})
    return Backup(context, RemoteStore(context), library, paths, contents)


class FakeClient:
    """The server as the backup asks of it: items by id, a listing by prefix, and moves."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items = {str(item["item_id"]): dict(item) for item in items}
        self.moves: list[tuple[str, str]] = []
        self.cursor: int | None = None

    def all_items(
        self, *, root_id: str | None = None, prefix: str | None = None
    ) -> list[dict[str, Any]]:
        return [
            dict(item)
            for item in self.items.values()
            if (root_id is None or item["root_id"] == root_id)
            and (not prefix or str(item["relative_path"]).startswith(prefix))
        ]

    def move_item(self, item_id: str, relative_path: str) -> dict[str, Any]:
        if item_id not in self.items:
            raise ApiError(404, "not_found", "No such item.")
        if any(
            other["relative_path"] == relative_path
            for other in self.items.values()
            if other["item_id"] != item_id
        ):
            raise ApiError(409, "path_taken", "The path is taken.")
        self.items[item_id]["relative_path"] = relative_path
        self.items[item_id]["revision"] += 1
        self.moves.append((item_id, relative_path))
        return dict(self.items[item_id])

    def put_cursor(self, seq: int) -> None:
        self.cursor = seq
