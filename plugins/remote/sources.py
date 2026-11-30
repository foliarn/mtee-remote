"""Server tracks that are not on this computer (plan 126.4): their track source and their file.

A server item with no linked local track is a *server-only* track. Its row stays in
``remote_server_items``, and ``context.track_sources`` holds the track under the item id as its key,
so the library lists it like any other track. ``ServerTracks`` is the ``TrackSource`` of the plugin:
when such a track is played, it plays a copy from the stream cache (``cache.py``) when there is a
verified one, else the server's stream at the chosen level (plan 127.5). Its cover is read from the
server once and kept under ``<data-dir>/covers``.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, TypeGuard
from urllib.parse import quote

from mtee.plugins.api import JobContext, PlayableSource, PluginContext, SourceTrack

from .cache import StreamCache, ext_of, open_cache
from .client import ApiError, DownloadError, NetworkError, RemoteClient
from .connection import ConnectionManager
from .covers import COVER_SIZE, CoverStore
from .store import RemoteStore, ServerRow, upsert_server_item
from .tasks import submit
from .waveforms import fetch_waveform

STREAM_LEVEL_SETTING = "stream_level"
STREAM_LEVELS = ("original", "lossless", "320", "128")
# The codecs a desktop accepts from the server: FLAC as stored, Opus for the lossy levels.
PLAY_CODECS = ("flac", "opus")
# How long ``open`` downloads an original itself before it streams it instead (see _fetch_quickly).
HEAD_START_S = 1.5
# How long ``open_seekable`` waits for a transcode still being written, and how often it asks.
PREPARE_WAIT_S = 30.0
PREPARE_POLL_S = 0.5
PREPARING_TEXT = "MTEE Remote is still preparing this track."
HEAD_START_CHUNK = 256 * 1024
_MAX_TEXT = 2000
OFFLINE_TEXT = "Not available offline."
_UNKNOWN = "MTEE Remote does not know this track any more. Fetch to refresh the list of tracks."
_UNREACHABLE = "MTEE Remote could not be reached; nothing was changed on the server."


class ServerTrackError(Exception):
    """A server-only track that cannot be opened now; the message names the cause."""

    readable = True


def server_row(item: Mapping[str, Any]) -> ServerRow:
    """The row that keeps a server item (as ``GET /api/v1/items/{id}`` or a list returns it).

    The server puts the duration of the item at its top level (``duration_us``); it is merged into
    the stored metadata as ``technical.duration_us``, so every later read of the row has it. The
    times of the item (``mtime_utc``, ``created_utc``) are merged under ``server`` the same way.
    """
    sha256 = item.get("sha256")
    audio_hash = item.get("audio_hash")
    metadata = _with_server_times(
        _with_duration(item.get("metadata"), item.get("duration_us")), item
    )
    updated = item.get("updated_at_utc")
    return ServerRow(
        item_id=str(item["item_id"]),
        root_id=str(item["root_id"]),
        relative_path=str(item["relative_path"]),
        size_bytes=_count(item.get("size_bytes")),
        sha256=sha256 if isinstance(sha256, str) else None,
        audio_hash=audio_hash if isinstance(audio_hash, str) else None,
        revision=_count(item.get("revision")),
        metadata_json=None
        if metadata is None
        else json.dumps(metadata, ensure_ascii=False, sort_keys=True),
        updated_at_utc=updated if isinstance(updated, str) else "",
    )


def _with_duration(metadata: Any, duration_us: Any) -> Any:
    """The metadata with the item's top-level duration as ``technical.duration_us`` (it wins).

    A metadata that is not an object, or a duration that is not a positive count, is left as is.
    """
    if not isinstance(metadata, Mapping) or not _is_count(duration_us) or duration_us <= 0:
        return metadata
    merged = dict(metadata)
    technical = merged.get("technical")
    merged["technical"] = {
        **(technical if isinstance(technical, Mapping) else {}),
        "duration_us": duration_us,
    }
    return merged


def _with_server_times(metadata: Any, item: Mapping[str, Any]) -> Any:
    """The metadata with the item's times on the server, under ``server``.

    ``mtime_utc`` is the modification time of the file and ``created_utc`` when the server first
    saw it. The row has no column for them, so they are kept in the metadata. A metadata that is
    not an object is left as it is.
    """
    times = {
        name: value
        for name in ("created_utc", "mtime_utc")
        if isinstance(value := item.get(name), str) and value.strip()
    }
    if not times or (metadata is not None and not isinstance(metadata, Mapping)):
        return metadata
    merged = dict(metadata) if isinstance(metadata, Mapping) else {}
    merged["server"] = times
    return merged


def remember_item(store: RemoteStore, item: Mapping[str, Any]) -> None:
    """Store the server view of an item (its row), in one transaction."""
    with store.transaction() as conn:
        upsert_server_item(conn, server_row(item))


def source_track_of(
    item_id: str,
    relative_path: str,
    metadata: Mapping[str, Any] | None,
    *,
    size_bytes: int | None = None,
) -> SourceTrack:
    """The display record of a server item: its title, artists, album and so on from its tags.

    The server stores the tags of the file as a snapshot (``metadata``): lists of text per field and
    the technical values (``technical``: duration, codec, bitrate in bits per second, sample rate,
    bit depth, and channels when it has them). The duration of the item's top level is merged into
    ``technical`` by ``server_row``. ``format`` is the file extension; ``size_bytes`` is the size of
    the item on the server. The file name and the folder come from ``relative_path``; the times
    come from ``server`` (see ``server_row``). A missing field falls back to the file name, or to
    nothing.
    """
    meta: Mapping[str, Any] = metadata if isinstance(metadata, Mapping) else {}
    raw_technical = meta.get("technical")
    technical: Mapping[str, Any] = raw_technical if isinstance(raw_technical, Mapping) else {}
    raw_server = meta.get("server")
    server: Mapping[str, Any] = raw_server if isinstance(raw_server, Mapping) else {}
    path = PurePosixPath(relative_path)
    duration_us = technical.get("duration_us")
    year_text = _first(meta.get("date"))
    number_text = _first(meta.get("track_number"))
    bitrate_bps = _count(technical.get("bitrate"))
    return SourceTrack(
        source_key=item_id,
        title=_clip(_first(meta.get("title")) or path.stem),
        artists=_strings(meta.get("artist")),
        album=_clip(_first(meta.get("album"))),
        album_artist=_clip(_first(meta.get("album_artist"))),
        track_number=int(number_text) if number_text.isdigit() else None,
        duration_us=duration_us if _is_count(duration_us) else 0,
        genre=_strings(meta.get("genre")),
        year=int(year_text[:4]) if year_text[:4].isdigit() else None,
        format=path.suffix.lstrip(".").lower(),
        codec=_clip(_first(technical.get("codec"))),
        bitrate_kbps=bitrate_bps // 1000 or None,
        sample_rate_hz=_count(technical.get("sample_rate")) or None,
        bit_depth=_count(technical.get("bits_per_sample")) or None,
        channels=_count(technical.get("channels")) or None,
        size_bytes=size_bytes if _is_count(size_bytes) and size_bytes > 0 else None,
        bpm=_clip(_first(meta.get("bpm"))),
        key=_clip(_first(meta.get("key"))),
        comment=_clip(" / ".join(_strings(meta.get("comment")))),
        isrc=_isrc_of(meta.get("isrc")),
        file_name=_clip(path.name),
        folder=_clip("" if path.parent == PurePosixPath(".") else path.parent.as_posix()),
        created_utc=_instant_of(server.get("created_utc")),
        modified_utc=_instant_of(server.get("mtime_utc")),
    )


def show_as_server_only(
    context: PluginContext,
    store: RemoteStore,
    item_id: str,
    relative_path: str,
    metadata_json: str | None,
    *,
    size_bytes: int | None = None,
) -> str:
    """Store the server-only track of an item (or refresh it); return its ``track_id``.

    ``size_bytes`` defaults to the size the item row keeps.
    """
    metadata = _metadata_of(metadata_json)
    if size_bytes is None:
        row = (
            store.connection()
            .execute("SELECT size_bytes FROM remote_server_items WHERE item_id = ?", (item_id,))
            .fetchone()
        )
        size_bytes = int(row["size_bytes"]) if row is not None else None
    track = source_track_of(item_id, relative_path, metadata, size_bytes=size_bytes)
    keys = context.track_sources.upsert([track])
    track_id = keys[item_id]
    with store.transaction() as conn:
        conn.execute(
            "UPDATE remote_server_items SET source_track_id = ? WHERE item_id = ?",
            (track_id, item_id),
        )
    return track_id


def hide_server_only(context: PluginContext, store: RemoteStore, item_id: str) -> None:
    """Make the server-only track of an item unavailable (its row and track id stay).

    The track is stored first when it is not yet, so the row records that it is a track source
    and the refresh of server-only tracks does not show it again.
    """
    row = (
        store.connection()
        .execute(
            "SELECT relative_path, metadata_json, source_track_id FROM remote_server_items"
            " WHERE item_id = ?",
            (item_id,),
        )
        .fetchone()
    )
    if row is None:
        return
    if row["source_track_id"] is None:
        show_as_server_only(
            context, store, item_id, str(row["relative_path"]), row["metadata_json"]
        )
    context.track_sources.remove([item_id])


def unlink_server_only(context: PluginContext, store: RemoteStore, item_id: str) -> None:
    """Remove the server-only track of an item that now has a local file (the link keeps it)."""
    context.track_sources.remove([item_id])
    with store.transaction() as conn:
        conn.execute(
            "UPDATE remote_server_items SET source_track_id = NULL WHERE item_id = ?", (item_id,)
        )


def refresh_server_only(context: PluginContext, store: RemoteStore) -> int:
    """Give every server item with no local file its server-only track; return how many were new.

    Items that the first match registered, and items fetched without a download, get their track
    here. A linked item loses its server-only track. Runs on any thread; one transaction per step.
    """
    conn = store.connection()
    linked = "SELECT item_id FROM remote_links"
    stale = conn.execute(
        f"SELECT item_id FROM remote_server_items WHERE source_track_id IS NOT NULL"
        f" AND item_id IN ({linked})"
    ).fetchall()
    for row in stale:
        unlink_server_only(context, store, str(row["item_id"]))
    pending = conn.execute(
        f"SELECT item_id, relative_path, size_bytes, metadata_json FROM remote_server_items"
        f" WHERE source_track_id IS NULL AND item_id NOT IN ({linked})"
    ).fetchall()
    if not pending:
        return 0
    tracks = [
        source_track_of(
            str(row["item_id"]),
            str(row["relative_path"]),
            _metadata_of(row["metadata_json"]),
            size_bytes=int(row["size_bytes"]),
        )
        for row in pending
    ]
    keys = context.track_sources.upsert(tracks)
    with store.transaction() as tx:
        for key, track_id in keys.items():
            tx.execute(
                "UPDATE remote_server_items SET source_track_id = ? WHERE item_id = ?",
                (track_id, key),
            )
    return len(pending)


def server_item_row(conn: sqlite3.Connection, item_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT item_id, root_id, relative_path, sha256, size_bytes, revision, metadata_json,"
        " source_track_id"
        " FROM remote_server_items WHERE item_id = ?",
        (item_id,),
    ).fetchone()


def stream_level(context: PluginContext) -> str:
    """The level of a server track played on this computer; *original* unless the setting says."""
    value = context.settings.get(STREAM_LEVEL_SETTING, "original") or "original"
    return value if value in STREAM_LEVELS else "original"


def set_stream_level(context: PluginContext, value: str) -> None:
    """Store the level of a server track played here; another value raises ``ValueError``."""
    if value not in STREAM_LEVELS:
        raise ValueError("The streaming quality must be Original, Lossless, 320 kbps or 128 kbps.")
    context.settings.set(STREAM_LEVEL_SETTING, value)


class ServerTracks:
    """The ``TrackSource`` of the plugin: opens a server-only track for playback (plan 127.5).

    ``open`` runs on a job thread and keeps nothing it returns:

    - a copy in the stream cache whose SHA-256 is the one the server reports is played from this
      computer, also offline;
    - otherwise, with no connection, the track is *not available offline*;
    - at the *Original* level the server's stream is played, and a background job keeps a verified
      copy in the cache, so the next play is local;
    - at the other levels the stream URL is returned at once: the server streams the transcode as
      it makes it. Transcodes are not kept on this computer.

    The device token goes only in the ``Authorization`` header of the player's request: never in a
    URL, a log line or a message.
    """

    def __init__(
        self,
        context: PluginContext,
        store: RemoteStore,
        connection: ConnectionManager,
        covers: CoverStore | None = None,
    ) -> None:
        self._context = context
        self._store = store
        self._connection = connection
        self._covers = covers or CoverStore(context.data_dir)
        self._keeping: set[tuple[str, str]] = set()
        self._waving: set[str] = set()
        self._guard = threading.Lock()

    def open(self, source_key: str) -> PlayableSource:
        row = server_item_row(self._store.connection(), source_key)
        if row is None or row["sha256"] is None:
            raise ServerTrackError(_UNKNOWN)
        item_id = str(row["item_id"])
        sha256 = str(row["sha256"])
        ext = ext_of(str(row["relative_path"]))
        cache = open_cache(self._context)
        cached = cache.lookup(item_id, sha256, ext)
        if cached is not None:
            return PlayableSource(path=cached)
        client = self._connection.client()
        if client is None or self._connection.state == "offline":
            raise ServerTrackError(OFFLINE_TEXT)
        self._fetch_waveform_later(client, row["source_track_id"])
        level = stream_level(self._context)
        headers = client.authorization_headers()
        if level == "original":
            # One transfer when the network is fast: the copy comes first and plays from disk.
            local = self._fetch_quickly(client, cache, item_id, sha256, ext)
            if local is not None:
                return PlayableSource(path=local)
            # Slower: the stream plays now, and the copy goes on from the bytes it already has.
            self._keep_copy(client, cache, item_id, sha256, ext)
            return PlayableSource(url=client.stream_url(item_id, level), headers=headers)
        # No prepare step: the server streams a lossy or lossless transcode while it is made.
        return PlayableSource(url=client.stream_url(item_id, level, PLAY_CODECS), headers=headers)

    def open_seekable(self, source_key: str) -> PlayableSource:
        """A source the player can seek in, for a seek while the stream is still being written.

        At Original the server answers Range, so the stream URL (or the cached copy) is seekable.
        At another level the transcode is complete once the server reports it ready (a prepare
        call, polled up to ``PREPARE_WAIT_S``); then the same URL is served as a whole file with
        Range. The device token goes only in the request headers, as in ``open``.
        """
        row = server_item_row(self._store.connection(), source_key)
        if row is None or row["sha256"] is None:
            raise ServerTrackError(_UNKNOWN)
        item_id = str(row["item_id"])
        sha256 = str(row["sha256"])
        ext = ext_of(str(row["relative_path"]))
        cached = open_cache(self._context).lookup(item_id, sha256, ext)
        if cached is not None:
            return PlayableSource(path=cached)
        client = self._connection.client()
        if client is None or self._connection.state == "offline":
            raise ServerTrackError(OFFLINE_TEXT)
        level = stream_level(self._context)
        headers = client.authorization_headers()
        if level == "original":
            return PlayableSource(url=client.stream_url(item_id, level), headers=headers)
        self._wait_prepared(client, item_id, level)
        return PlayableSource(url=client.stream_url(item_id, level, PLAY_CODECS), headers=headers)

    def _wait_prepared(self, client: RemoteClient, item_id: str, level: str) -> None:
        """Poll the server's prepare call until the transcode is complete; else raise.

        The same level and codecs as ``open`` are asked for, so the transcode is the one that the
        stream URL serves. 202 means it is still being made; 429 (too many prepares) is retried.
        """
        query = f"level={level}&codecs={','.join(PLAY_CODECS)}"
        path = f"/api/v1/items/{quote(item_id, safe='')}/prepare?{query}"
        deadline = time.monotonic() + PREPARE_WAIT_S
        while True:
            try:
                status, _, data = client.request("POST", path)
            except ApiError as error:
                if error.status != 429:
                    raise ServerTrackError(error.message) from error
            except NetworkError as error:
                raise ServerTrackError(str(error)) from error
            else:
                if status == 200 and _is_ready(data):
                    return
            if time.monotonic() >= deadline:
                raise ServerTrackError(PREPARING_TEXT)
            time.sleep(PREPARE_POLL_S)

    def _fetch_waveform_later(self, client: RemoteClient, track_id: object) -> None:
        """Ask the server for the waveform of a track that starts playing, in a hidden job.

        The fullscreen view shows it once it is stored (plan 143). A track that has one is left
        alone by ``fetch_waveform``; one request per track runs at a time.
        """
        if not isinstance(track_id, str) or not track_id:
            return
        with self._guard:
            if track_id in self._waving:
                return
            self._waving.add(track_id)

        def fetch(job: JobContext) -> None:
            del job
            try:
                fetch_waveform(self._context, self._store, client, track_id)
            finally:
                with self._guard:
                    self._waving.discard(track_id)

        try:
            submit(
                self._context, "Reading a waveform from MTEE Remote", fetch, _nothing, visible=False
            )
        except BaseException:
            with self._guard:
                self._waving.discard(track_id)
            raise

    def cover(self, source_key: str) -> bytes | None:
        """The medium cover of the item, kept under ``covers``; None when it has none.

        A download in progress for the same item (a row, or the prefetch) is shared (``covers``).
        """
        row = server_item_row(self._store.connection(), source_key)
        if row is None:
            return None
        item_id = str(row["item_id"])
        client = self._connection.client()

        def fetch() -> bytes | None:
            if client is None or self._connection.state == "offline":
                return None
            return client.cover(item_id, COVER_SIZE)

        try:
            return self._covers.read(item_id, int(row["revision"]), fetch)
        except NetworkError:
            return None

    def write_tags(self, source_key: str, changes: Mapping[str, Any]) -> None:
        """Write ``changes`` into the tags of the item's file on the server (job thread).

        The server writes a new revision; the item and its server-only track are stored again, so
        the lists show the new tags. A refusal (a stale revision, a format the server cannot write)
        and an unreachable server raise ``ServerTrackError`` with a readable message, and nothing
        changes.
        """
        row = server_item_row(self._store.connection(), source_key)
        if row is None:
            raise ServerTrackError(_UNKNOWN)
        client = self._connection.client()
        if client is None or self._connection.state == "offline":
            raise ServerTrackError(OFFLINE_TEXT)
        try:
            item = client.put_tags(str(row["item_id"]), int(row["revision"]), changes)
        except ApiError as error:
            raise ServerTrackError(error.message) from None
        except NetworkError:
            raise ServerTrackError(_UNREACHABLE) from None
        self._refresh_item(item)

    def rename(self, source_key: str, new_name: str) -> None:
        """Rename the item's file on the server, in its folder, keeping its extension (job thread).

        ``new_name`` is the name without the extension; a name with a folder separator is refused.
        """
        row = server_item_row(self._store.connection(), source_key)
        if row is None:
            raise ServerTrackError(_UNKNOWN)
        client = self._connection.client()
        if client is None or self._connection.state == "offline":
            raise ServerTrackError(OFFLINE_TEXT)
        name = new_name.strip()
        if not name or "/" in name or "\\" in name:
            raise ServerTrackError("A new name must be a file name, without a folder.")
        current = PurePosixPath(str(row["relative_path"]))
        target = f"{name}{current.suffix}"
        folder = current.parent
        new_path = target if folder == PurePosixPath(".") else f"{folder.as_posix()}/{target}"
        try:
            item = client.move_item(str(row["item_id"]), new_path)
        except ApiError as error:
            raise ServerTrackError(error.message) from None
        except NetworkError:
            raise ServerTrackError(_UNREACHABLE) from None
        self._refresh_item(item)

    def _refresh_item(self, item: Mapping[str, Any]) -> None:
        """Store the server's view of an item and its server-only track again (lists update)."""
        remember_item(self._store, item)
        row = server_row(item)
        show_as_server_only(
            self._context, self._store, row.item_id, row.relative_path, row.metadata_json
        )

    def _fetch_quickly(
        self, client: RemoteClient, cache: StreamCache, item_id: str, sha256: str, ext: str
    ) -> Path | None:
        """Download the original for ``HEAD_START_S`` at most; its cached copy, or None.

        On a home network most originals arrive in that time, and the track then plays from the
        cache: one transfer instead of a stream and a download side by side. When the time runs
        out, the part already written stays, and ``_keep_copy`` resumes it with a Range request.
        Nothing is tried while a copy of the same item is already being kept.
        """
        if HEAD_START_S <= 0:
            return None
        key = (item_id, sha256)
        with self._guard:
            if key in self._keeping:
                return None
            self._keeping.add(key)
        try:
            incoming = cache.incoming_dir() / f"{item_id}-{sha256}{ext}"
            quick = client.with_timeout(HEAD_START_S)
            quick.download(
                item_id,
                incoming,
                expected_sha256=sha256,
                chunk=HEAD_START_CHUNK,
                job=_Deadline(HEAD_START_S),
            )
            kept = cache.add(item_id, sha256, incoming)
            if kept is not None:
                cache.evict(keep=kept)
            return kept
        except _TooSlowError:
            return None
        except (NetworkError, ApiError, DownloadError, OSError) as error:
            self._context.log.info("The quick copy of a server track did not finish: %s", error)
            return None
        finally:
            with self._guard:
                self._keeping.discard(key)

    def _keep_copy(
        self, client: RemoteClient, cache: StreamCache, item_id: str, sha256: str, ext: str
    ) -> None:
        """Start the download of the original into the cache, unless one is already running."""
        key = (item_id, sha256)
        with self._guard:
            if key in self._keeping:
                return
            self._keeping.add(key)

        def keep(job: JobContext) -> None:
            del job
            try:
                incoming = cache.incoming_dir() / f"{item_id}-{sha256}{ext}"
                client.download(item_id, incoming, expected_sha256=sha256)
                kept = cache.add(item_id, sha256, incoming)
                if kept is not None:
                    cache.evict(keep=kept)
            finally:
                with self._guard:
                    self._keeping.discard(key)

        try:
            submit(self._context, "Keeping a copy of a server track", keep, _nothing, visible=False)
        except BaseException:
            with self._guard:
                self._keeping.discard(key)
            raise


class _TooSlowError(Exception):
    """The quick copy of ``_fetch_quickly`` ran out of time."""


class _Deadline:
    """Stands in for a job in a download: it stops the download once the time is over."""

    def __init__(self, seconds: float) -> None:
        self._end = time.monotonic() + seconds

    def raise_if_cancelled(self) -> None:
        if time.monotonic() >= self._end:
            raise _TooSlowError

    def report_progress(self, progress: float) -> None:
        del progress


def _is_ready(data: bytes) -> bool:
    """Whether a prepare answer says the transcode is complete (``"ready": true``)."""
    try:
        body = json.loads(data)
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("ready") is True


def _nothing(result: object, error: BaseException | None) -> None:
    """The graphical-thread answer of a background job: nothing to show."""
    del result, error


def _metadata_of(text: str | None) -> dict[str, Any] | None:
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _first(value: Any) -> str:
    """The first text of a snapshot field (a list of texts), or ``""``."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        for part in value:
            if isinstance(part, str) and part.strip():
                return part.strip()
    return ""


def _strings(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(_clip(part.strip()) for part in value if isinstance(part, str) and part.strip())


def _clip(text: str) -> str:
    return text[:_MAX_TEXT]


_ISRC = re.compile(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}")


def _isrc_of(value: Any) -> str:
    """The ISRC as the core stores it (12 characters, no hyphens), or an empty text."""
    if not isinstance(value, str):
        return ""
    text = value.strip().upper().replace("-", "").replace(" ", "")
    return text if _ISRC.fullmatch(text) else ""


def _instant_of(value: Any) -> str:
    """The text when it is an ISO 8601 date and time, else an empty text."""
    if not isinstance(value, str) or not value.strip():
        return ""
    text = value.strip()
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return ""
    return _clip(text)


def _count(value: Any) -> int:
    return value if _is_count(value) else 0


def _is_count(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
