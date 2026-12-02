"""Backup by folder against a real server (plan 145): an empty one, a full one, and the tidy.

Computer A backs a folder up with the engine's own detection and queue; computer B (another
database, the same files) then ticks the same folder and must recognise what the server holds.
"""

from __future__ import annotations

import dataclasses
import time
from pathlib import Path

import pytest
from tests.plugins.remote.conftest import RemoteServer
from tests.plugins.remote.devices import MakeUser
from tests.plugins.remote.helpers import (
    FakeLibrary,
    copy_of,
    fake_job,
    make_context,
    make_sine,
    new_root,
    signed_in,
    track,
    upload_file,
)

from mtee.plugins.api import PluginContext
from mtee.plugins.remote.client import RemoteClient  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.first_match import (  # pyright: ignore[reportMissingImports]
    set_up_mappings,
)
from mtee.plugins.remote.folders import plan_ticks  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.preview import build_preview  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.push import (  # pyright: ignore[reportMissingImports]
    detect_changes,
    run_queue,
)
from mtee.plugins.remote.sources import server_row  # pyright: ignore[reportMissingImports]
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    RemoteStore,
    upsert_server_item,
)
from mtee.plugins.remote.tidy import (  # pyright: ignore[reportMissingImports]
    detect_loose,
    run_tidy,
)


@pytest.fixture(scope="module")
def sources(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    folder = tmp_path_factory.mktemp("backup-sources")
    return {
        "one": make_sine(folder / "one.flac", 440, seconds=2),
        "two": make_sine(folder / "two.flac", 660, seconds=2),
    }


@dataclasses.dataclass
class Computer:
    context: PluginContext
    store: RemoteStore
    library: FakeLibrary
    local: Path

    def add_file(self, relative: str, source: Path) -> None:
        path = copy_of(source, self.local / relative)
        self.library.add(track(f"track-{relative}", path))

    def read_catalog(self, client: RemoteClient, root_id: str) -> None:
        """Store the server's items as the catalog read does at each connection."""
        for item in client.all_items(root_id=root_id):
            with self.store.transaction() as conn:
                upsert_server_item(conn, server_row(item))


def computer(tmp_path: Path, name: str, root_id: str) -> Computer:
    """A computer with one library folder called ``Music`` and the server's root known."""
    local = tmp_path / name / "Music"
    local.mkdir(parents=True)
    library = FakeLibrary([local], [])
    context = make_context(tmp_path / f"{name}-plugin", library)
    context.settings.set_json("server_roots", {"roots": {root_id: "music"}})
    return Computer(context, RemoteStore(context), library, local)


def tick(machine: Computer, client: RemoteClient) -> tuple[int, int]:
    """Tick the folder (the match, then the mappings); return (linked, queued)."""
    plan = plan_ticks(machine.context, machine.store, [str(machine.local)])
    summary = set_up_mappings(machine.context, machine.store, client, plan, fake_job())
    return summary.linked, summary.queued


def send_all(machine: Computer, client: RemoteClient) -> None:
    detect_changes(machine.context, machine.store, idle_delay_s=0, now=time.time(), job=fake_job())
    run_queue(machine.context, machine.store, client, fake_job())


def server_paths(client: RemoteClient, root_id: str) -> list[str]:
    return sorted(str(item["relative_path"]) for item in client.all_items(root_id=root_id))


def wait_hashed(client: RemoteClient, root_id: str) -> None:
    deadline = time.monotonic() + 60
    while any(
        item.get("hash_state") not in ("done", "error")
        for item in client.all_items(root_id=root_id)
    ):
        if time.monotonic() > deadline:
            pytest.fail("The server did not hash the uploaded items in time.")
        time.sleep(0.2)


def test_ticking_on_an_empty_server_sends_everything_into_the_collection(
    tmp_path: Path, remote_server: RemoteServer, make_user: MakeUser, sources: dict[str, Path]
) -> None:
    username, password = make_user()
    with signed_in(remote_server, username, password) as client:
        root_id = new_root(client, "music")
        a = computer(tmp_path, "a", root_id)
        a.add_file("one.flac", sources["one"])
        a.add_file("sub/two.flac", sources["two"])

        (preview,) = build_preview(a.context, a.store, fake_job())
        assert (preview.songs, preview.already, preview.to_send) == (2, 0, 2)

        assert tick(a, client) == (0, 2)
        send_all(a, client)

        assert server_paths(client, root_id) == ["Music/one.flac", "Music/sub/two.flac"]


def test_ticking_on_a_full_server_recognises_what_it_holds_and_sends_the_rest(
    tmp_path: Path, remote_server: RemoteServer, make_user: MakeUser, sources: dict[str, Path]
) -> None:
    username, password = make_user()
    with signed_in(remote_server, username, password) as client:
        root_id = new_root(client, "music")
        a = computer(tmp_path, "a", root_id)
        a.add_file("one.flac", sources["one"])
        tick(a, client)
        send_all(a, client)
        wait_hashed(client, root_id)

        b = computer(tmp_path, "b", root_id)
        b.add_file("one.flac", sources["one"])
        b.add_file("two.flac", sources["two"])
        b.read_catalog(client, root_id)

        (preview,) = build_preview(b.context, b.store, fake_job())
        assert (preview.songs, preview.already, preview.to_send) == (2, 1, 1)

        assert tick(b, client) == (1, 1)
        send_all(b, client)

        assert server_paths(client, root_id) == ["Music/one.flac", "Music/two.flac"]


def test_the_tidy_moves_loose_items_on_the_server_without_an_upload(
    tmp_path: Path, remote_server: RemoteServer, make_user: MakeUser, sources: dict[str, Path]
) -> None:
    username, password = make_user()
    with signed_in(remote_server, username, password) as client:
        root_id = new_root(client, "music")
        upload_file(client, root_id, "d&b/one.flac", sources["one"])
        upload_file(client, root_id, "two.flac", sources["two"])
        wait_hashed(client, root_id)
        a = computer(tmp_path, "a", root_id)
        a.add_file("d&b/one.flac", sources["one"])
        a.add_file("two.flac", sources["two"])
        a.read_catalog(client, root_id)

        offer = detect_loose(a.context, a.store)
        assert offer is not None and (offer.name, offer.moves) == ("Music", 2)
        result = run_tidy(a.context, a.store, client, fake_job(), offer)

        assert (result.moved, result.skipped, result.linked) == (2, 0, 2)
        assert server_paths(client, root_id) == ["Music/d&b/one.flac", "Music/two.flac"]
        send_all(a, client)
        assert len(server_paths(client, root_id)) == 2, "nothing was uploaded a second time"
        queue = a.store.connection().execute("SELECT COUNT(*) AS n FROM remote_queue")
        assert queue.fetchone()["n"] == 0
