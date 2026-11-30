"""The server's catalog (plan 140): read on connect, with no mapping, and forgotten at a sign-out.

The first tests run against the real server with an empty library and no folder mapping. The last
two need no server: they fill the plugin's tables by hand (``make_context`` and the fake library).
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import mutagen.flac
import pytest
from mtee.plugins.remote.cache import open_cache  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.catalog import (  # pyright: ignore[reportMissingImports]
    CatalogReader,
    forget_catalog,
    hide_uncached,
    read_catalog,
)
from mtee.plugins.remote.client import RemoteClient  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.fetch import (  # pyright: ignore[reportMissingImports]
    JOURNAL_CURSOR,
    _store_cursor,
)
from mtee.plugins.remote.first_match import DONE_SETTING  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.sources import (  # pyright: ignore[reportMissingImports]
    ServerTracks,
    show_as_server_only,
    unlink_server_only,
)
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    RemoteStore,
    ServerRow,
    insert_link,
    upsert_server_item,
)
from tests.plugins.remote.conftest import RemoteServer
from tests.plugins.remote.devices import MakeUser, source_files, wait_hashed
from tests.plugins.remote.helpers import (
    FakeLibrary,
    ThreadJobs,
    copy_of,
    fake_job,
    make_context,
    new_root,
    signed_in,
    upload_file,
)
from tests.plugins.remote.stream_helpers import StaticLink

from mtee.domain.source_tracks import PlayableSource  # pyright: ignore[reportMissingImports]
from mtee.plugins.api import PluginContext


@dataclass
class Library:
    """A signed-in client with a new root, and this computer with no folder mapped."""

    context: PluginContext
    store: RemoteStore
    library: FakeLibrary
    client: RemoteClient
    root_id: str


@pytest.fixture(scope="module")
def sources(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Source audio, never written by a test: each test copies what it needs."""
    return source_files(tmp_path_factory.mktemp("catalog-sources"))


@pytest.fixture
def server_library(
    tmp_path: Path, remote_server: RemoteServer, make_user: MakeUser
) -> Iterator[Library]:
    username, password = make_user()
    with signed_in(remote_server, username, password) as client:
        root_id = new_root(client)
        local = tmp_path / "Music"
        local.mkdir()
        library = FakeLibrary([local], [])
        # The tests run on one thread: a call to the graphical thread happens at once here.
        context = dataclasses.replace(
            make_context(tmp_path, library), run_on_gui=lambda call: call()
        )
        yield Library(context, RemoteStore(context), library, client, root_id)


def tagged_upload(
    lib: Library, sources: dict[str, Path], tmp_path: Path, relative: str, title: str
) -> str:
    """Upload a tagged copy of the short source at ``relative``; return its item id."""
    copied = copy_of(sources["short"], tmp_path / relative.replace("/", "_"))
    audio = mutagen.flac.FLAC(copied)
    audio["title"] = title
    audio["artist"] = "Catalog Artist"
    audio.save()
    item = upload_file(lib.client, lib.root_id, relative, copied)
    return str(item["item_id"])


def _row_exists(store: RemoteStore, item_id: str) -> bool:
    row = (
        store.connection()
        .execute("SELECT 1 FROM remote_server_items WHERE item_id = ?", (item_id,))
        .fetchone()
    )
    return row is not None


def _cursor_value(store: RemoteStore) -> str | None:
    row = (
        store.connection()
        .execute("SELECT value FROM remote_cursors WHERE name = ?", (JOURNAL_CURSOR,))
        .fetchone()
    )
    return None if row is None else str(row["value"])


def _available_keys(context: PluginContext) -> list[str]:
    return sorted(entry.source_key for entry in context.track_sources.list(available_only=True))


def test_the_whole_catalog_is_listed_without_a_mapping(
    server_library: Library, sources: dict[str, Path], tmp_path: Path
) -> None:
    lib = server_library
    first = tagged_upload(lib, sources, tmp_path, "Album/one.flac", "One")
    second = tagged_upload(lib, sources, tmp_path, "Album/two.flac", "Two")
    third = tagged_upload(lib, sources, tmp_path, "Singles/three.flac", "Three")
    wait_hashed(lib.client, lib.root_id)
    assert lib.store.mappings() == []

    result = read_catalog(lib.context, lib.store, lib.client, fake_job())

    assert result.count == 3
    assert result.removed == 0
    assert lib.store.mappings() == []
    assert _available_keys(lib.context) == sorted([first, second, third])
    titles = sorted(
        entry.track.title for entry in lib.context.track_sources.list(available_only=True)
    )
    assert titles == ["One", "Three", "Two"]
    played = ServerTracks(lib.context, lib.store, cast(Any, StaticLink(lib.client))).open(first)
    assert isinstance(played, PlayableSource)


def test_a_read_in_pages_lists_every_item(
    server_library: Library, sources: dict[str, Path], tmp_path: Path
) -> None:
    lib = server_library
    keys = [
        tagged_upload(lib, sources, tmp_path, f"Pages/item-{index}.flac", f"Page {index}")
        for index in range(5)
    ]
    wait_hashed(lib.client, lib.root_id)

    result = read_catalog(lib.context, lib.store, lib.client, fake_job(), page_size=2)

    assert result.count == 5
    assert _available_keys(lib.context) == sorted(keys)


def test_an_item_gone_from_the_server_leaves_on_the_next_read(
    server_library: Library, sources: dict[str, Path], tmp_path: Path
) -> None:
    lib = server_library
    kept = tagged_upload(lib, sources, tmp_path, "Keep/kept.flac", "Kept")
    gone = tagged_upload(lib, sources, tmp_path, "Keep/gone.flac", "Gone")
    wait_hashed(lib.client, lib.root_id)
    read_catalog(lib.context, lib.store, lib.client, fake_job())
    lib.client.trash_item(gone)

    result = read_catalog(lib.context, lib.store, lib.client, fake_job())

    assert result.removed == 1
    assert _available_keys(lib.context) == [kept]
    assert not _row_exists(lib.store, gone)
    entries = {entry.source_key: entry for entry in lib.context.track_sources.list()}
    assert entries[gone].available is False


def test_a_linked_item_is_left_alone_when_it_is_not_on_the_server(
    server_library: Library, sources: dict[str, Path], tmp_path: Path
) -> None:
    lib = server_library
    linked = tagged_upload(lib, sources, tmp_path, "Link/linked.flac", "Linked")
    wait_hashed(lib.client, lib.root_id)
    read_catalog(lib.context, lib.store, lib.client, fake_job())
    # The item now has a local file: its server only track goes, and the link keeps the row.
    unlink_server_only(lib.context, lib.store, linked)
    with lib.store.transaction() as conn:
        insert_link(
            conn,
            track_id="local-linked",
            item_id=linked,
            item_revision=1,
            local_sha256="local",
            audio_hash=None,
        )
    lib.client.trash_item(linked)

    result = read_catalog(lib.context, lib.store, lib.client, fake_job())

    assert result.removed == 0
    assert _row_exists(lib.store, linked)


def test_the_cursor_is_stored_from_the_first_page_only_when_missing(
    server_library: Library, sources: dict[str, Path], tmp_path: Path
) -> None:
    lib = server_library
    tagged_upload(lib, sources, tmp_path, "Cursor/one.flac", "Cursor one")
    wait_hashed(lib.client, lib.root_id)
    first_seq = lib.client.items_page(None, 1000).seq
    assert first_seq is not None

    read_catalog(lib.context, lib.store, lib.client, fake_job())

    assert _cursor_value(lib.store) == str(first_seq)
    assert lib.client.get_cursor() == first_seq

    _store_cursor(lib.store, 3)
    read_catalog(lib.context, lib.store, lib.client, fake_job())

    assert _cursor_value(lib.store) == "3", "an existing cursor is kept"


def test_forget_removes_the_unlinked_tracks_and_keeps_the_linked_row(
    server_library: Library, sources: dict[str, Path], tmp_path: Path
) -> None:
    lib = server_library
    linked = tagged_upload(lib, sources, tmp_path, "Forget/linked.flac", "Linked")
    unlinked = tagged_upload(lib, sources, tmp_path, "Forget/unlinked.flac", "Unlinked")
    wait_hashed(lib.client, lib.root_id)
    read_catalog(lib.context, lib.store, lib.client, fake_job())
    unlink_server_only(lib.context, lib.store, linked)
    with lib.store.transaction() as conn:
        insert_link(
            conn,
            track_id="local-forget",
            item_id=linked,
            item_revision=1,
            local_sha256="local",
            audio_hash=None,
        )
    _store_cursor(lib.store, 5)
    lib.context.settings.set_json("server_roots", {"roots": {lib.root_id: "Music"}})

    forget_catalog(lib.context, lib.store)

    assert _available_keys(lib.context) == []
    assert _row_exists(lib.store, linked)
    assert not _row_exists(lib.store, unlinked)
    assert _cursor_value(lib.store) is None, "the cursor goes when sync is not set up"
    assert lib.context.settings.get_json("server_roots", None) is None

    # With sync set up, the cursor is kept.
    lib.context.settings.set(DONE_SETTING, "true")
    _store_cursor(lib.store, 9)
    forget_catalog(lib.context, lib.store)
    assert _cursor_value(lib.store) == "9"


class _NoClient:
    """A connection with no held device: nothing can be read."""

    state = "offline"

    def client(self) -> None:
        return None


def test_the_reader_starts_nothing_while_offline_or_without_a_device(tmp_path: Path) -> None:
    library = FakeLibrary([tmp_path / "Music"], [])
    jobs = ThreadJobs()
    context = dataclasses.replace(make_context(tmp_path, library), jobs=jobs)
    reader = CatalogReader(context, RemoteStore(context), cast(Any, _NoClient()))

    # Offline hides the uncached songs in one hidden job; it never starts the catalog read.
    reader.on_state("offline")
    assert len(jobs.threads) == 1, "offline submits the hide job only"
    reader.on_state("connected")
    reader.start()

    assert len(jobs.threads) == 1, "no read is submitted without a connection"


def test_forget_keeps_linked_rows_and_removes_the_others_without_a_server(tmp_path: Path) -> None:
    library = FakeLibrary([tmp_path / "Music"], [])
    context = make_context(tmp_path, library)
    store = RemoteStore(context)
    row_fields: dict[str, Any] = {
        "root_id": "root-x",
        "size_bytes": 10,
        "sha256": "sha",
        "audio_hash": None,
        "revision": 1,
        "metadata_json": None,
        "updated_at_utc": "2026-11-12T10:00:00+00:00",
    }
    with store.transaction() as conn:
        for item_id in ("linked-item", "server-item"):
            upsert_server_item(
                conn,
                ServerRow(item_id=item_id, relative_path=f"{item_id}.flac", **row_fields),
            )
        insert_link(
            conn,
            track_id="local-linked",
            item_id="linked-item",
            item_revision=1,
            local_sha256="local",
            audio_hash=None,
        )
    show_as_server_only(context, store, "server-item", "server-item.flac", None)
    assert _available_keys(context) == ["server-item"]

    forget_catalog(context, store)

    assert _available_keys(context) == []
    assert _row_exists(store, "linked-item")
    assert not _row_exists(store, "server-item")


def test_a_sign_out_during_a_read_forgets_once_the_read_has_ended(tmp_path: Path) -> None:
    library = FakeLibrary([tmp_path / "Music"], [])
    jobs = ThreadJobs()
    context = dataclasses.replace(
        make_context(tmp_path, library), jobs=jobs, run_on_gui=lambda call: call()
    )
    reader = CatalogReader(context, RemoteStore(context), cast(Any, _NoClient()))
    calls: list[str] = []
    reader.add_listener(lambda: calls.append("refresh"))
    reader._running = True  # pyright: ignore[reportPrivateUsage]  # a read is under way

    reader.forget()
    assert jobs.threads == [], "the forget waits for the read"

    reader._on_read(None, None)  # pyright: ignore[reportPrivateUsage]  # the read ends
    jobs.wait()

    assert len(jobs.threads) == 1, "the forget runs once the read has ended"
    assert calls == ["refresh"], "the views are refreshed after the forget, not after the read"


def test_a_catalog_read_gives_each_server_song_its_duration_and_size(
    server_library: Library, sources: dict[str, Path], tmp_path: Path
) -> None:
    lib = server_library
    item = tagged_upload(lib, sources, tmp_path, "Details/detail.flac", "Detail")
    wait_hashed(lib.client, lib.root_id)

    read_catalog(lib.context, lib.store, lib.client, fake_job())

    entry = next(
        entry
        for entry in lib.context.track_sources.list(available_only=True)
        if entry.source_key == item
    )
    row = (
        lib.store.connection()
        .execute("SELECT size_bytes FROM remote_server_items WHERE item_id = ?", (item,))
        .fetchone()
    )
    assert row is not None and int(row["size_bytes"]) > 0
    assert entry.track.size_bytes == int(row["size_bytes"])
    assert entry.track.duration_us > 0
    assert entry.track.format == "flac"


def _server_song(store: RemoteStore, item_id: str, sha256: str) -> None:
    with store.transaction() as conn:
        upsert_server_item(
            conn,
            ServerRow(
                item_id=item_id,
                root_id="root-1",
                relative_path=f"House/{item_id}.flac",
                size_bytes=10,
                sha256=sha256,
                audio_hash=None,
                revision=1,
                metadata_json=None,
                updated_at_utc="2026-11-12T10:00:00+00:00",
            ),
        )


def test_hide_uncached_hides_a_song_without_a_cached_copy_and_keeps_a_cached_one(
    tmp_path: Path,
) -> None:
    library = FakeLibrary([tmp_path / "Music"], [])
    context = make_context(tmp_path, library)
    store = RemoteStore(context)
    content = b"a cached original"
    digest = hashlib.sha256(content).hexdigest()
    _server_song(store, "cached-song", digest)
    _server_song(store, "bare-song", "f" * 64)
    show_as_server_only(context, store, "cached-song", "House/cached-song.flac", None)
    show_as_server_only(context, store, "bare-song", "House/bare-song.flac", None)
    cache = open_cache(context)
    copy = cache.path_for("cached-song", digest, ".flac")
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(content)
    assert _available_keys(context) == ["bare-song", "cached-song"]

    hidden = hide_uncached(context, store)

    assert hidden == 1
    assert _available_keys(context) == ["cached-song"]
    # The row and its track id stay: the playlists still refer to the song.
    assert _row_exists(store, "bare-song")


def test_hide_uncached_does_nothing_while_connected(tmp_path: Path) -> None:
    library = FakeLibrary([tmp_path / "Music"], [])
    context = make_context(tmp_path, library)
    store = RemoteStore(context)
    _server_song(store, "bare-song", "f" * 64)
    show_as_server_only(context, store, "bare-song", "House/bare-song.flac", None)

    assert hide_uncached(context, store, is_connected=lambda: True) == 0
    assert _available_keys(context) == ["bare-song"]


def test_going_offline_hides_the_uncached_songs_in_a_job(tmp_path: Path) -> None:
    library = FakeLibrary([tmp_path / "Music"], [])
    jobs = ThreadJobs()
    context = dataclasses.replace(
        make_context(tmp_path, library), jobs=jobs, run_on_gui=lambda call: call()
    )
    store = RemoteStore(context)
    _server_song(store, "bare-song", "f" * 64)
    show_as_server_only(context, store, "bare-song", "House/bare-song.flac", None)
    reader = CatalogReader(context, store, cast(Any, _NoClient()))

    reader.on_state("offline")
    jobs.wait()

    assert _available_keys(context) == []
