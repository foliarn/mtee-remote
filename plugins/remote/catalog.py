"""The server's catalog, read on connect: every server item is listed, with no mapping (plan 140).

``read_catalog`` pages through the server's items and stores each one as a server row. An item with
no link to a local track becomes a *server only* track (``context.track_sources``, the same tracks
as ``sources.show_as_server_only``), so the library lists the server's songs at once. Items that the
server still hashes (no ``sha256`` yet) are skipped and counted; the next read takes them. A row of
an item that left the server is removed unless a local track is linked to it.

``CatalogReader`` runs the read in a job at each connection and keeps the server roots in the
plugin settings (``server_roots``) for the Explorer. ``forget_catalog`` is the other side: on a
sign-out the unlinked tracks become unavailable and their rows go; the journal cursor goes too when
sync is not set up, so the next connection reads the whole journal again.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from mtee.domain.jobs import JobCancelledError
from mtee.plugins.api import JobContext, PluginContext

from .cache import StreamCache, ext_of, open_cache
from .client import ApiError, RemoteClient
from .connection import ConnectionManager
from .covers import CoverStore, PrefetchResult, prefetch_covers
from .fetch import _FETCH_LOCK, JOURNAL_CURSOR, _refresh_views, _store_cursor
from .first_match import sync_is_set_up
from .records import TRACK_DATA_PULLED_SETTING, backfill_track_data
from .sources import server_row, source_track_of
from .store import RemoteStore, upsert_server_item
from .tasks import submit

READ_SETTING = "catalog_read"
ROOTS_KEY = "server_roots"
PAGE_SIZE = 1000
LABEL = "Reading the server library"


@dataclass
class CatalogResult:
    """What one read did: the items stored, the rows added and removed, and those still hashing."""

    count: int = 0
    added: int = 0
    removed: int = 0
    skipped: int = 0
    new_ids: list[str] = field(default_factory=list)

    def summary(self) -> str:
        noun = "song" if self.count == 1 else "songs"
        text = f"{self.count:,} {noun} on the server."
        if self.skipped:
            text += f" {self.skipped:,} still being read by the server."
        return text


def read_catalog(
    context: PluginContext,
    store: RemoteStore,
    client: RemoteClient,
    job: JobContext,
    *,
    page_size: int = PAGE_SIZE,
) -> CatalogResult:
    """Read every server item, list the unlinked ones as server only tracks; return what was done.

    Runs on a job thread. Each page is one transaction for the rows and one for the tracks; the
    views are refreshed after each page, so the songs appear while the read goes on. The read holds
    the lock of the fetch: an item a fetch adds between two pages would otherwise be removed as
    missing at the end, after the journal cursor has passed it.
    """
    with _FETCH_LOCK:
        return _read(context, store, client, job, page_size)


def _read(
    context: PluginContext,
    store: RemoteStore,
    client: RemoteClient,
    job: JobContext,
    page_size: int,
) -> CatalogResult:
    result = CatalogResult()
    known = {
        str(row["item_id"])
        for row in store.connection().execute("SELECT item_id FROM remote_server_items")
    }
    seen: set[str] = set()
    cursors: set[str] = set()
    first_seq: int | None = None
    cursor: str | None = None
    first = True
    while True:
        job.raise_if_cancelled()
        page = client.items_page(cursor, page_size)
        if first:
            first_seq = page.seq
            first = False
        _store_page(context, store, page.items, seen, known, result)
        context.run_on_gui(lambda: _refresh_views(context))
        cursor = page.next
        if cursor is None:
            break
        if cursor in cursors:
            # A server that repeats its cursor would loop forever: refuse it.
            raise ApiError(200, "bad_response", "The server repeated a page of its library.")
        cursors.add(cursor)
    result.removed = _drop_missing(context, store, seen)
    _store_roots(context, client)
    if _cursor_row(store) is None:
        value = first_seq if first_seq is not None else client.get_cursor()
        _store_cursor(store, value)
        client.put_cursor(value)
    return result


def _store_page(
    context: PluginContext,
    store: RemoteStore,
    items: list[dict[str, Any]],
    seen: set[str],
    known: set[str],
    result: CatalogResult,
) -> None:
    """Store the rows of one page, then give the unlinked ones their server only tracks."""
    stored: list[str] = []
    with store.transaction() as conn:
        for item in items:
            item_id = str(item["item_id"])
            seen.add(item_id)
            if not isinstance(item.get("sha256"), str):
                result.skipped += 1
                continue
            upsert_server_item(conn, server_row(item))
            stored.append(item_id)
            result.count += 1
            if item_id not in known:
                known.add(item_id)
                result.added += 1
                result.new_ids.append(item_id)
    if not stored:
        return
    marks = ",".join("?" for _ in stored)
    pending = (
        store.connection()
        .execute(
            f"SELECT item_id, relative_path, size_bytes, metadata_json FROM remote_server_items"
            f" WHERE item_id IN ({marks}) AND item_id NOT IN (SELECT item_id FROM remote_links)",
            stored,
        )
        .fetchall()
    )
    if not pending:
        return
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


def _drop_missing(context: PluginContext, store: RemoteStore, seen: set[str]) -> int:
    """Remove the unlinked rows whose item the server no longer has; return how many."""
    rows = (
        store.connection()
        .execute(
            "SELECT item_id FROM remote_server_items WHERE item_id NOT IN"
            " (SELECT item_id FROM remote_links)"
        )
        .fetchall()
    )
    gone = [str(row["item_id"]) for row in rows if str(row["item_id"]) not in seen]
    if not gone:
        return 0
    context.track_sources.remove(gone)
    with store.transaction() as conn:
        conn.executemany("DELETE FROM remote_server_items WHERE item_id = ?", [(g,) for g in gone])
    return len(gone)


def _store_roots(context: PluginContext, client: RemoteClient) -> None:
    names = {
        str(root["root_id"]): str(root["name"])
        for root in client.roots()
        if isinstance(root, dict) and root.get("root_id") and root.get("name")
    }
    context.settings.set_json(ROOTS_KEY, {"roots": names})


def _cursor_row(store: RemoteStore) -> Any:
    return (
        store.connection()
        .execute("SELECT value FROM remote_cursors WHERE name = ?", (JOURNAL_CURSOR,))
        .fetchone()
    )


def forget_catalog(context: PluginContext, store: RemoteStore) -> None:
    """Forget the server's catalog here: the unlinked tracks go, and their rows with them.

    Linked rows stay (their tracks are local files). The journal cursor goes only when the sync is
    not set up, so the next connection reads the journal again. Runs on a job thread.
    """
    unlinked = (
        store.connection()
        .execute(
            "SELECT item_id, source_track_id FROM remote_server_items WHERE item_id NOT IN"
            " (SELECT item_id FROM remote_links)"
        )
        .fetchall()
    )
    keys = [str(row["item_id"]) for row in unlinked if row["source_track_id"] is not None]
    if keys:
        context.track_sources.remove(keys)
    with store.transaction() as conn:
        conn.execute(
            "DELETE FROM remote_server_items WHERE item_id NOT IN"
            " (SELECT item_id FROM remote_links)"
        )
        if not sync_is_set_up(context):
            conn.execute("DELETE FROM remote_cursors WHERE name = ?", (JOURNAL_CURSOR,))
    context.settings.delete(ROOTS_KEY)
    context.settings.delete(READ_SETTING)


def hide_uncached(
    context: PluginContext, store: RemoteStore, is_connected: Callable[[], bool] = lambda: False
) -> int:
    """Make the server-only songs without a verified cached copy unavailable; return how many.

    A song with a copy in the stream cache whose SHA-256 is the server's stays available, so it
    plays offline. The others are removed from the track sources: their ids and playlist entries
    stay, and the views grey them at once. The removal holds the fetch lock and checks
    ``is_connected`` inside
    it, so a catalog read that lists the songs again is never undone by a late hide. Runs on a job
    thread.
    """
    cache = open_cache(context)
    rows = (
        store.connection()
        .execute(
            "SELECT item_id, relative_path, sha256 FROM remote_server_items WHERE item_id NOT IN"
            " (SELECT item_id FROM remote_links)"
        )
        .fetchall()
    )
    gone = [str(row["item_id"]) for row in rows if not _has_verified_copy(cache, row)]
    if not gone:
        return 0
    with _FETCH_LOCK:
        if is_connected():
            return 0
        return context.track_sources.remove(gone)


def _has_verified_copy(cache: StreamCache, row: Any) -> bool:
    """Whether the cache holds the item's copy at its SHA-256 (checked as it is read)."""
    sha256 = row["sha256"]
    if not isinstance(sha256, str):
        return False
    try:
        path = cache.lookup(str(row["item_id"]), sha256, ext_of(str(row["relative_path"])))
        return path is not None
    except ValueError:
        # A row whose identifier or hash the cache does not accept has no copy.
        return False


class CatalogReader:
    """Reads the catalog at each connection, and forgets it on a sign-out. Graphical thread only.

    ``add_listener`` functions run on the graphical thread after a read or a forget; none runs after
    ``shutdown``. Any state but connected hides the server songs without a cached copy (a job).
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
        self._listeners: list[Callable[[], None]] = []
        self._running = False
        self._forget_after_read = False
        self._closed = False

    def add_listener(self, listener: Callable[[], None]) -> None:
        self._listeners.append(listener)

    def shutdown(self) -> None:
        self._closed = True

    def on_state(self, state: str) -> None:
        """Connected: the catalog is read. Offline (or an error) hides the uncached songs.

        ``connecting`` and ``disconnected`` hide nothing: at start the songs stay as they were until
        the check answers, so they do not grey out for the few seconds of every start, and a
        sign-out forgets them anyway (``forget``).
        """
        if state == "connected":
            self.start()
        elif state in ("offline", "error"):
            self._hide()

    def _hide(self) -> None:
        """Hide the server songs with no cached copy, in a hidden job (see ``hide_uncached``)."""
        if self._closed:
            return
        context = self._context
        store = self._store
        connection = self._connection
        submit(
            context,
            "Hiding the server songs that are not kept here",
            lambda _job: hide_uncached(
                context, store, is_connected=lambda: connection.state == "connected"
            ),
            self._on_hidden,
            visible=False,
        )

    def _on_hidden(self, _result: int | None, error: BaseException | None) -> None:
        if error is not None and not self._closed:
            self._context.log.warning("Hiding the server songs failed: %s", error)

    def start(self) -> None:
        """Read the catalog in a job, unless a read runs or there is no connection."""
        if self._closed or self._running:
            return
        client = self._connection.client()
        if client is None:
            return
        self._running = True
        visible = (self._context.settings.get(READ_SETTING, "") or "") != "true"
        submit(
            self._context,
            LABEL,
            lambda job: read_catalog(self._context, self._store, client, job),
            self._on_read,
            visible=visible,
            summary=CatalogResult.summary,
        )

    def forget(self) -> None:
        """Forget the catalog of this computer, in a hidden job; the views are refreshed after."""
        if self._closed:
            return
        if self._running:
            # The read would store rows after the forget: forget once it has ended.
            self._forget_after_read = True
            return
        submit(
            self._context,
            "Forgetting the server library",
            lambda _job: forget_catalog(self._context, self._store),
            self._on_forgotten,
            visible=False,
        )

    def _on_read(self, result: CatalogResult | None, error: BaseException | None) -> None:
        self._running = False
        if self._closed:
            return
        if self._forget_after_read:
            self._forget_after_read = False
            self.forget()
            return
        if error is None and result is not None:
            self._context.settings.set(READ_SETTING, "true")
            self._start_covers()
            self._start_track_data(result.new_ids)
        self._notify()

    def _start_covers(self) -> None:
        """Download the missing covers in a hidden job (see ``prefetch_covers``).

        It runs while the connection stays up and the plugin is loaded; a sign-out or an error ends
        it.
        """
        client = self._connection.client()
        if client is None or self._closed:
            return
        context = self._context
        store = self._store
        covers = self._covers
        connection = self._connection

        def still_connected() -> bool:
            return not self._closed and connection.state == "connected"

        submit(
            context,
            "Downloading the covers of the server songs",
            lambda job: prefetch_covers(
                context, store, covers, client, job, is_connected=still_connected
            ),
            self._on_covers,
            visible=False,
        )

    def _on_covers(self, _result: PrefetchResult | None, error: BaseException | None) -> None:
        if error is not None and not self._closed:
            self._context.log.warning("Downloading the covers failed: %s", error)

    def _start_track_data(self, new_ids: list[str]) -> None:
        """Pull the analysis and loudness of the server songs in a hidden job (plan 144, W2a).

        The first pass covers every server song, resumable (see ``backfill_track_data``); after it,
        a read pulls only the songs it just listed. The job stops when the connection leaves
        ``connected`` or the plugin unloads, and it leaves the fetch lock free.
        """
        done = self._context.settings.get(TRACK_DATA_PULLED_SETTING, "") == "true"
        if done and not new_ids:
            return
        client = self._connection.client()
        if client is None or self._closed:
            return
        context = self._context
        store = self._store
        connection = self._connection
        item_ids = list(new_ids) if done else None

        def still_connected() -> bool:
            return not self._closed and connection.state == "connected"

        submit(
            context,
            "Pulling the analysis of the server songs",
            lambda job: backfill_track_data(
                context,
                store,
                client,
                job,
                item_ids=item_ids,
                is_connected=still_connected,
            ),
            self._on_track_data,
            visible=False,
        )

    def _on_track_data(self, _result: int | None, error: BaseException | None) -> None:
        # A cancelled pass (sign-out, offline, unload) is not an error: it resumes next time.
        if error is not None and not isinstance(error, JobCancelledError) and not self._closed:
            self._context.log.warning("Pulling the analysis of the server songs failed: %s", error)

    def _on_forgotten(self, _result: object, error: BaseException | None) -> None:
        if error is not None:
            self._context.log.warning("Forgetting the server library failed: %s", error)
        self._notify()

    def _notify(self) -> None:
        if self._closed:
            return
        for listener in list(self._listeners):
            listener()


def _metadata_of(text: str | None) -> Mapping[str, Any] | None:
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None
