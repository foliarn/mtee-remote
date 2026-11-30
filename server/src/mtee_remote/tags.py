"""Writing the tags of a server file (plan 144 W3b).

The tags are written onto a copy of the file in the library's `.mtee-tmp`, with the format
adapters of MTEE (`mtee.services.metadata_adapters`, the layer `MetadataEditService` writes
through; the service itself needs the desktop catalogue, so the server does not use it).
Unknown tags and cover art are kept by the adapters, and the adapters verify the copy.

The copy is then committed exactly like a replacement upload: `uploads._swap_in` moves the
old file to the server trash, puts the copy in place, records the new revision, the hash to
recompute and the `replaced` journal entry. An upload row is written for it, as for any
replacement, so the audit trail is the same.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mtee.domain.metadata_edit import MetadataPatch
from mtee.services.metadata_adapters import (
    Id3WaveAdapter,
    MP4MetadataAdapter,
    VorbisCommentAdapter,
)
from mtee.services.metadata_adapters.base import MetadataAdapter
from mtee.services.metadata_reader import MetadataReader

from mtee_remote import uploads
from mtee_remote.config import Settings
from mtee_remote.db import Database
from mtee_remote.errors import ApiError, file_operation
from mtee_remote.ids import new_id
from mtee_remote.library import hashing, store
from mtee_remote.paths import disk_path

log = logging.getLogger(__name__)

_ADAPTERS: tuple[MetadataAdapter, ...] = (
    Id3WaveAdapter(),  # type: ignore[arg-type]
    VorbisCommentAdapter(),  # type: ignore[arg-type]
    MP4MetadataAdapter(),  # type: ignore[arg-type]
)


def patch_of(changes: Mapping[str, Any]) -> MetadataPatch:
    """The patch of a client's `changes` object; a bad field or value is `bad_request`."""
    if not changes:
        raise ApiError("bad_request", "The 'changes' object names no tag to write.")
    for key, value in changes.items():
        if value is not None and not isinstance(value, str):
            raise ApiError("bad_request", f"The value of '{key}' must be text or null.")
    try:
        return MetadataPatch.from_mapping(dict(changes), replace_aliases=False)
    except ValueError as error:
        raise ApiError("bad_request", str(error)) from None


def _adapter_for(path: Path) -> MetadataAdapter:
    for adapter in _ADAPTERS:
        if adapter.supports_path(path):
            return adapter
    raise ApiError("unsupported", "Writing tags has not been verified for this audio format.", 422)


def _copy_new(source: Path, target: Path) -> None:
    """Copy `source` to a new `target`; an existing file is never overwritten."""
    descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with source.open("rb") as input_file, os.fdopen(descriptor, "wb") as output_file:
        while block := input_file.read(1024 * 1024):
            output_file.write(block)
        output_file.flush()
        os.fsync(output_file.fileno())


def _refuse_stale(revision: int, base_revision: int) -> ApiError:
    return ApiError(
        "conflict",
        f"The item is at revision {revision} but the change started from revision {base_revision}.",
    )


@file_operation
def write_item_tags(
    db: Database,
    settings: Settings,
    *,
    user_id: str,
    device_id: str,
    item_id: str,
    base_revision: int,
    changes: Mapping[str, Any],
) -> dict[str, Any]:
    """Write `changes` into the tags of the item's file as its next revision; return the item.

    Refuses a stale `base_revision` (409 `conflict`) and another user's or a trashed item
    (404). Nothing changes on disk when the copy cannot be written or verified.
    """
    patch = patch_of(changes)
    conn = db.conn()
    item = store.get_present_item(conn, user_id, item_id)
    root_id: str = item["root_id"]
    library = uploads.library_folder(conn, settings, user_id)
    root_dir = store.root_path(settings, conn, root_id)
    with store.root_lock(root_id):
        current = store.get_present_item(conn, user_id, item_id)
        if int(current["revision"]) != base_revision:
            raise _refuse_stale(int(current["revision"]), base_revision)
        relative: str = current["relative_path"]
        target = disk_path(root_dir, relative)
        if not target.is_file():
            raise ApiError(
                "conflict", "The current file is missing on the server; scan the root first."
            )
        adapter = _adapter_for(target)
        capabilities = adapter.capabilities(target, replace_aliases=patch.replace_aliases)
        for field, _value in patch.changes:
            editable, reason = capabilities.get(field, (False, "Unknown metadata field."))
            if not editable:
                raise ApiError("unsupported", reason, 422)
        audio, reason = adapter.inspect(target)
        if reason or audio is None:
            raise ApiError("unsupported", reason or "This audio file could not be inspected.", 422)

        upload_id = new_id()
        copy = (
            library
            / uploads.TMP_DIRNAME
            / uploads.UPLOADS_DIRNAME
            / (f"{upload_id}.tags{target.suffix}")
        )
        copy.parent.mkdir(parents=True, exist_ok=True)
        try:
            _copy_new(target, copy)
            prepared, preserved = adapter.prepare(copy, patch)
            adapter.save(prepared, copy)
            adapter.verify(copy, preserved, patch)
            if MetadataReader().read(copy).status != "readable":
                raise ApiError(
                    "unsupported", "The edited copy could not be read back as audio.", 422
                )
            size, _mtime_ns, _inode = uploads.file_facts(copy)
            digest = hashing.file_sha256(copy)
            quota = conn.execute(
                "SELECT quota_bytes FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()[0]
            replaced_size = int(current["size_bytes"])
            if (
                quota is not None
                and uploads.used_bytes(conn, user_id) + size - replaced_size > quota
            ):
                raise ApiError("quota_exceeded", "This change would exceed the storage quota.")
            with db.transaction() as tx:
                _insert_upload(
                    tx,
                    upload_id,
                    user_id,
                    device_id,
                    root_id,
                    relative,
                    item_id,
                    base_revision,
                    size,
                    digest,
                )
            upload = conn.execute(
                "SELECT * FROM uploads WHERE upload_id = ?", (upload_id,)
            ).fetchone()
            uploads._swap_in(
                db,
                upload,
                copy,
                target,
                library=library,
                root_id=root_id,
                relative=relative,
                replaced_size=replaced_size,
                user_id=user_id,
                device_id=device_id,
            )
            # The tags of the new file are read now, so the answer and the clients see them at
            # once. A failure here keeps the committed revision; the hash worker reads them later.
            try:
                metadata_json, duration_us = hashing.read_metadata(target)
                with db.transaction() as tx:
                    store.set_metadata(
                        tx,
                        item_id,
                        base_revision + 1,
                        relative,
                        metadata_json=metadata_json,
                        duration_us=duration_us,
                    )
            except Exception:
                log.warning(
                    "The tags of item %s are read by the hash worker.", item_id, exc_info=True
                )
        except BaseException:
            with contextlib.suppress(OSError):
                copy.unlink(missing_ok=True)
            with contextlib.suppress(sqlite3.Error):
                uploads._set_state(db, upload_id, "cancelled")
            raise
    return store.item_public_by_id(conn, item_id)


def _insert_upload(
    tx: Any,
    upload_id: str,
    user_id: str,
    device_id: str,
    root_id: str,
    relative: str,
    item_id: str,
    base_revision: int,
    size: int,
    digest: str,
) -> None:
    stamp = uploads.now_iso()
    tx.conn.execute(
        "INSERT INTO uploads(upload_id, user_id, device_id, purpose, root_id, relative_path,"
        " base_item_id, base_revision, label, size_bytes, sha256, received_bytes, state,"
        " created_at_utc, updated_at_utc) VALUES (?,?,?,'item',?,?,?,?,NULL,?,?,?,'open',?,?)",
        (
            upload_id,
            user_id,
            device_id,
            root_id,
            relative,
            item_id,
            base_revision,
            size,
            digest,
            size,
            stamp,
            stamp,
        ),
    )
