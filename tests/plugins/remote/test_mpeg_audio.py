"""The audio hash of an MP3: the frames only, the same on the plugin and on the server.

The files are built here: raw MPEG frames made by the pinned ffmpeg (no tags, no Xing frame), then
wrapped in tags of other sizes, at the start and at the end, by hand. Both copies of
``mpeg_audio.py`` are run on every file.
"""

from __future__ import annotations

import hashlib
import importlib.util
import random
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, cast

import pytest
from tests.plugins.remote.conftest import PLUGIN_DIR, ROOT
from tests.plugins.remote.helpers import make_sine, pinned_ffmpeg

from mtee.persistence.database import Database, discover_migrations
from mtee.plugins.api import PluginContext
from mtee.plugins.remote import (  # pyright: ignore[reportMissingImports]
    fetch,
    hashing,
    mpeg_audio,
)
from mtee.plugins.remote.store import (  # pyright: ignore[reportMissingImports]
    RemoteStore,
    insert_link,
)

SERVER_FILE = ROOT / "server" / "src" / "mtee_remote" / "library" / "mpeg_audio.py"
PLUGIN_FILE = ROOT / "plugins" / "remote" / "mpeg_audio.py"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

Hasher = Callable[[Path], str]


def _load_server_copy() -> ModuleType:
    spec = importlib.util.spec_from_file_location("server_mpeg_audio_copy", SERVER_FILE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=["plugin", "server"])
def frames_hash(request: pytest.FixtureRequest) -> Hasher:
    """The frames hash of one of the two copies of the module."""
    module: ModuleType = mpeg_audio if request.param == "plugin" else _load_server_copy()
    return lambda path: module.mpeg_audio_hash(path, anywhere=True)


def raw_mp3(path: Path, *, frequency: int = 440, seconds: float = 2.0) -> bytes:
    """The bytes of a tagless MP3 (frames only), made by ffmpeg."""
    subprocess.run(
        [
            str(pinned_ffmpeg()),
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={frequency}:duration={seconds}",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "128k",
            "-write_id3v2",
            "0",
            "-write_xing",
            "0",
            "-f",
            "mp3",
            str(path),
        ],
        check=True,
        capture_output=True,
        creationflags=_NO_WINDOW,
    )
    data = path.read_bytes()
    if data[:3] == b"ID3":  # ffmpeg writes a small ID3v2 tag whatever the flags: cut it off
        size = (data[6] << 21) | (data[7] << 14) | (data[8] << 7) | data[9]
        data = data[10 + size :]
        path.write_bytes(data)
    return data


def syncsafe(value: int) -> bytes:
    return bytes([(value >> 21) & 0x7F, (value >> 14) & 0x7F, (value >> 7) & 0x7F, value & 0x7F])


def id3v2(size: int, *, footer: bool = False, seed: int = 1) -> bytes:
    """An ID3v2.4 tag with ``size`` body bytes (0xFF bytes included: they are not frames)."""
    body = random.Random(seed).randbytes(size)
    flags = 0x10 if footer else 0
    head = b"ID3\x04\x00" + bytes([flags]) + syncsafe(size)
    return head + body + (b"3DI\x04\x00" + bytes([flags]) + syncsafe(size) if footer else b"")


def ape(size: int, seed: int = 2) -> bytes:
    return b"APETAGEX" + random.Random(seed).randbytes(size)


def id3v1(seed: int = 3) -> bytes:
    return b"TAG" + random.Random(seed).randbytes(125)


@pytest.fixture(scope="module")
def frames(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    return raw_mp3(tmp_path_factory.mktemp("frames") / "a.mp3")


def write(path: Path, *parts: bytes) -> Path:
    path.write_bytes(b"".join(parts))
    return path


def test_the_hash_is_the_sha256_of_the_frames(
    tmp_path: Path, frames: bytes, frames_hash: Hasher
) -> None:
    plain = write(tmp_path / "plain.mp3", frames)
    assert frames_hash(plain) == hashlib.sha256(frames).hexdigest()


@pytest.mark.parametrize("size", [0, 1, 1000, 418_000])
def test_the_id3v2_size_at_the_start_does_not_matter(
    tmp_path: Path, frames: bytes, frames_hash: Hasher, size: int
) -> None:
    plain = frames_hash(write(tmp_path / "plain.mp3", frames))
    assert frames_hash(write(tmp_path / "tagged.mp3", id3v2(size), frames)) == plain


def test_repeated_and_footer_id3v2_tags_are_skipped(
    tmp_path: Path, frames: bytes, frames_hash: Hasher
) -> None:
    plain = frames_hash(write(tmp_path / "plain.mp3", frames))
    two = write(tmp_path / "two.mp3", id3v2(300, seed=4), id3v2(5000, footer=True, seed=5), frames)
    assert frames_hash(two) == plain


@pytest.mark.parametrize("tail", ["id3v2", "ape", "id3v1", "all", "junk"])
@pytest.mark.parametrize("size", [100, 400_000])
def test_a_tail_of_any_size_does_not_matter(
    tmp_path: Path, frames: bytes, frames_hash: Hasher, tail: str, size: int
) -> None:
    plain = frames_hash(write(tmp_path / "plain.mp3", frames))
    tails = {
        "id3v2": id3v2(size, seed=6),
        "ape": ape(size),
        "id3v1": id3v1(),
        "all": ape(size) + id3v2(size, seed=7) + id3v1(),
        "junk": random.Random(8).randbytes(size),
    }
    path = write(tmp_path / "tail.mp3", id3v2(2000), frames, tails[tail])
    assert frames_hash(path) == plain


def test_a_cover_in_the_tag_does_not_matter(
    tmp_path: Path, frames: bytes, frames_hash: Hasher
) -> None:
    cover = b"\xff\xd8\xff\xe0" + random.Random(9).randbytes(200_000)
    apic = b"APIC" + syncsafe(len(cover)) + b"\x00\x00" + cover
    tag = b"ID3\x04\x00\x00" + syncsafe(len(apic)) + apic
    plain = frames_hash(write(tmp_path / "plain.mp3", frames))
    assert frames_hash(write(tmp_path / "cover.mp3", tag, frames)) == plain


def test_other_audio_gives_another_hash(tmp_path: Path, frames: bytes, frames_hash: Hasher) -> None:
    other = raw_mp3(tmp_path / "other_src.mp3", frequency=880)
    first = frames_hash(write(tmp_path / "a.mp3", id3v2(10), frames))
    second = frames_hash(write(tmp_path / "b.mp3", id3v2(10), other))
    assert first != second


def test_a_cut_file_hashes_the_whole_frames_before_the_cut(
    tmp_path: Path, frames: bytes, frames_hash: Hasher
) -> None:
    cut = write(tmp_path / "cut.mp3", frames[:-7])
    assert frames_hash(cut) != frames_hash(write(tmp_path / "full.mp3", frames))
    assert len(frames_hash(cut)) == 64


def test_a_file_without_frames_raises_so_the_caller_uses_ffmpeg(
    tmp_path: Path, frames_hash: Hasher
) -> None:
    for name, content in (
        ("empty.mp3", b""),
        ("text.mp3", b"this is not audio at all\n" * 50),
        ("tiny.mp3", b"\xff\xfb"),
    ):
        with pytest.raises(ValueError):
            frames_hash(write(tmp_path / name, content))


def test_the_signature_decides_for_a_file_without_the_mp3_extension(
    tmp_path: Path, frames: bytes
) -> None:
    named = write(tmp_path / "song.bin", id3v2(500), frames)
    assert mpeg_audio.mpeg_audio_hash(named, anywhere=False) == hashlib.sha256(frames).hexdigest()
    flac = make_sine(tmp_path / "tone.flac")
    with pytest.raises(mpeg_audio.MpegAudioError):
        mpeg_audio.mpeg_audio_hash(flac, anywhere=False)


def test_the_two_copies_of_the_module_are_the_same_file() -> None:
    assert PLUGIN_FILE.read_bytes() == SERVER_FILE.read_bytes()


def test_audio_hash_of_an_mp3_ignores_a_tag_tail(tmp_path: Path, frames: bytes) -> None:
    """The bug of the real server: same frames, other tag blocks, and ffmpeg disagreed."""
    ffmpeg = pinned_ffmpeg()
    first = write(tmp_path / "a.mp3", id3v2(418_430 - 10), frames, id3v2(400_000, seed=10))
    second = write(tmp_path / "b.mp3", id3v2(3000), frames, ape(80_000) + id3v1())
    assert hashing.audio_hash(ffmpeg, first) == hashing.audio_hash(ffmpeg, second)
    assert hashing.audio_hash(ffmpeg, first) == hashlib.sha256(frames).hexdigest()


def test_other_formats_keep_the_ffmpeg_hash(tmp_path: Path) -> None:
    ffmpeg = pinned_ffmpeg()
    flac = make_sine(tmp_path / "tone.flac")
    value = hashing.audio_hash(ffmpeg, flac)
    assert value is not None and len(value) == 64
    garbage = write(tmp_path / "garbage.mp3", b"nothing here\n" * 30)
    assert hashing.audio_hash(ffmpeg, garbage) is None
    assert hashing.audio_hash(ffmpeg, tmp_path / "missing.mp3") is None


def _migrated_database(tmp_path: Path, *, before: str | None) -> Database:
    migrations = discover_migrations(PLUGIN_DIR / "remote" / "migrations")
    database = Database(tmp_path / "mtee.sqlite3")
    database.migrate()
    if before is not None:
        names = [migration.file_name for migration in migrations]
        (index,) = [at for at, name in enumerate(names) if name.startswith(before)]
        migrations = migrations[:index]
    database.migrate_plugin("remote", migrations)
    return database


def test_the_migration_drops_the_cached_mp3_hashes_only(tmp_path: Path) -> None:
    database = _migrated_database(tmp_path, before="009_rehash_mp3")
    rows = ["/music/a.mp3", "/music/b.MP3", "/music/c.flac", "/music/d.mp3.flac"]
    with database.transaction() as conn:
        for path in rows:
            conn.execute(
                "INSERT INTO remote_hash_cache"
                " (path, size_bytes, mtime_ns, sha256, audio_hash, hashed_at_ns)"
                " VALUES (?, 1, 1, 'a', 'b', 1)",
                (path,),
            )
    database.migrate_plugin("remote", discover_migrations(PLUGIN_DIR / "remote" / "migrations"))
    with database.transaction() as conn:
        kept = [str(row[0]) for row in conn.execute("SELECT path FROM remote_hash_cache")]
    assert sorted(kept) == ["/music/c.flac", "/music/d.mp3.flac"]
    database.close()


def test_a_metadata_entry_refreshes_the_audio_hash_of_a_linked_item(tmp_path: Path) -> None:
    database = _migrated_database(tmp_path, before=None)
    store = RemoteStore(cast(PluginContext, SimpleNamespace(database=database)))
    with store.transaction() as conn:
        insert_link(
            conn,
            track_id="t1",
            item_id="i1",
            item_revision=1,
            local_sha256="s1",
            audio_hash="ffmpeg-era",
            server_path="a.mp3",
        )
    item = {
        "item_id": "i1",
        "root_id": "r1",
        "relative_path": "a.mp3",
        "size_bytes": 5,
        "sha256": "s1",
        "audio_hash": "frames-hash",
        "revision": 1,
    }
    state = SimpleNamespace(store=store, client=SimpleNamespace(get_item=lambda _id: item))
    link = store.connection().execute("SELECT * FROM remote_links").fetchone()

    fetch._refresh_link_audio(cast(Any, state), link)  # pyright: ignore[reportPrivateUsage]

    connection = store.connection()
    assert connection.execute("SELECT audio_hash FROM remote_links").fetchone()[0] == "frames-hash"
    assert (
        connection.execute("SELECT audio_hash FROM remote_server_items").fetchone()[0]
        == "frames-hash"
    )
    database.close()
