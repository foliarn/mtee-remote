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
from dataclasses import dataclass
from typing import Any

from mtee.plugins.api import JobContext, PluginContext

from .client import ApiError, RemoteClient
from .connection import ConnectionManager
from .fetch import _FETCH_LOCK, JOURNAL_CURSOR, _refresh_views, _store_cursor
from .first_match import sync_is_set_up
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
    if not stored:
        return
    marks = ",".join("?" for _ in stored)
    pending = (
        store.connection()
        .execute(
            f"SELECT item_id, relative_path, metadata_json FROM remote_server_items"
            f" WHERE item_id IN ({marks}) AND item_id NOT IN (SELECT item_id FROM remote_links)",
            stored,
        )
        .fetchall()
    )
    if not pending:
        return
    tracks = [
        source_track_of(
            str(row["item_id"]), str(row["relative_path"]), _metadata_of(row["metadata_json"])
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


class CatalogReader:
    """Reads the catalog at each connection, and forgets it on a sign-out. Graphical thread only.

    ``add_listener`` functions run on the graphical thread after a read or a forget; none runs after
    ``shutdown``.
    """

    def __init__(
        self, context: PluginContext, store: RemoteStore, connection: ConnectionManager
    ) -> None:
        self._context = context
        self._store = store
        self._connection = connection
        self._listeners: list[Callable[[], None]] = []
        self._running = False
        self._forget_after_read = False
        self._closed = False

    def add_listener(self, listener: Callable[[], None]) -> None:
        self._listeners.append(listener)

    def shutdown(self) -> None:
        self._closed = True

    def on_state(self, state: str) -> None:
        """A connection was made: the catalog is read."""
        if state == "connected":
            self.start()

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
        self._notify()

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
