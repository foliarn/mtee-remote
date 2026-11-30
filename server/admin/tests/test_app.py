"""The interface, driven by Textual's pilot, with a fake Docker that records every call."""

from __future__ import annotations

import io
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from textual.widgets import Button, ContentSwitcher, DataTable, Input, OptionList, RichLog, Static

from mtee_remote_admin import app as app_module
from mtee_remote_admin.app import AdminApp, SetupScreen
from mtee_remote_admin.compose import Compose
from mtee_remote_admin.envfile import EnvFile
from mtee_remote_admin.paths import Layout
from mtee_remote_admin.screens import ConfirmScreen, EditScreen, PasswordScreen, TextScreen
from mtee_remote_admin.updater import PRIVATE_SOURCE_MESSAGE, PrivateSourceError

GIB = 1024**3

USERS = [
    {
        "username": "ana",
        "is_admin": True,
        "disabled": False,
        "quota_bytes": None,
        "used_bytes": 3 * 1024**3,
        "devices": 2,
    }
]


class FakeFollow:
    """A `logs -f` that printed two lines and then has no more: its stdout ends."""

    def __init__(self) -> None:
        self.stdout = io.StringIO("compose line one\ncompose line two\n")
        self.terminated = False

    def poll(self) -> int | None:
        return None  # still running, as far as the interface can tell

    def terminate(self) -> None:
        self.terminated = True


class FakeDocker:
    """The calls the interface makes, with the answers of a running server."""

    def __init__(self, state: str = "running") -> None:
        self.calls: list[tuple[str, ...]] = []
        self.passwords: list[str | None] = []
        self.follow: FakeFollow | None = None
        self.follows: list[int] = []
        self.device_rows: list[dict[str, Any]] = []
        self.trash_days = 30
        self._state = state
        self.state_calls = 0
        # While set, state and admin calls wait on it: a read stays in progress until it is set.
        self.gate: threading.Event | None = None

    def follow_logs(self, lines: int = 200) -> Any:
        self.follows.append(lines)
        self.follow = FakeFollow()
        return self.follow

    def state(self) -> str:
        self.state_calls += 1
        if self.gate is not None:
            self.gate.wait(10)
        return self._state

    def build(self) -> str:
        self.calls.append(("build",))
        return ""

    def up(self) -> str:
        self.calls.append(("up",))
        self._state = "running"
        return ""

    def stop(self) -> str:
        self.calls.append(("stop",))
        return ""

    def restart(self) -> str:
        self.calls.append(("restart",))
        return ""

    def logs(self, lines: int = 200) -> str:
        return "server started\n"

    def server_command(self, *args: str) -> str:
        self.calls.append(("server", *args))
        return "Adopted."

    def admin(self, *args: str, password: str | None = None) -> dict[str, Any]:
        self.calls.append(("admin", *args))
        if args[0] == "set-trash-days":
            self.trash_days = int(args[1])
        if self.gate is not None:
            self.gate.wait(10)
        self.passwords.append(password)
        answers: dict[str, dict[str, Any]] = {
            "status": {
                "users": 1, "devices": 2, "items": 1200, "library_bytes": 5 * 1024**3,
                "hashes": {"pending": 10, "done": 1190, "error": 0}, "database_bytes": 2 * 1024**2,
            },
            "users": {"users": USERS},
            "devices": {"devices": self.device_rows},
            "roots": {"roots": [
                {"root_id": "r1", "username": "ana", "name": "music", "relative_dir": "",
                 "items": 1200, "bytes": 5 * 1024**3, "pending": 10},
            ]},
            "settings": {"streaming": {
                "max_transcodes": 2, "cache_limit_gb": 20, "wav_to_flac": True,
                "lossless_cap": None,
            }},
            "trash": {
                "entries": 3, "bytes": 2 * GIB, "oldest_utc": "2026-10-01T00:00:00.000000Z",
                "auto_empty_days": self.trash_days,
            },
            "empty-trash": {"purged": 3, "bytes": 2 * GIB},
        }  # fmt: skip
        if args[0] == "set-trash-days":
            return {"auto_empty_days": int(args[1]), "message": "Saved."}
        return answers.get(args[0], {"message": "Done."})


@pytest.fixture
def where(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Layout:
    monkeypatch.setattr(app_module, "health", lambda host, port: (True, "0.1.0"))
    monkeypatch.setattr(app_module, "docker_available", lambda: None)
    # The defaults of UID and GID need os.getuid, which Windows does not have.
    monkeypatch.setattr(os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(os, "getgid", lambda: 1000, raising=False)
    return Layout(tmp_path / "home", tmp_path / "config")


def configured(where: Layout, tmp_path: Path) -> None:
    music = tmp_path / "music"
    music.mkdir(exist_ok=True)
    env = EnvFile()
    for key, value in {
        "ADMIN_USER": "ana", "MUSIC_DIR": str(music), "DATA_DIR": str(tmp_path / "data"),
        "PORT": "8080", "BIND_ADDRESS": "127.0.0.1", "UID": "1000", "GID": "1000",
        "SCAN_INTERVAL": "0",
    }.items():  # fmt: skip
        env.set(key, value)
    env.write(where.env_file)


def text_of(app: AdminApp, selector: str) -> str:
    return str(app.query_one(selector, Static).render())


async def test_the_status_and_the_tables_show_what_the_server_says(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "running" in text_of(app, "#dash-server")
        assert "version 0.1.0" in text_of(app, "#dash-server")
        assert "1,200 tracks" in text_of(app, "#dash-library")
        assert "10 waiting" in text_of(app, "#dash-library")
        assert "2 devices" in text_of(app, "#dash-accounts")
        users = app.query_one("#user-table", DataTable)
        assert users.row_count == 1
        assert users.get_row_at(0)[:4] == ["ana", "yes", "", "no limit"]
        assert app.query_one("#root-table", DataTable).row_count == 1
        streaming = app.query_one("#stream-table", DataTable)
        assert str(streaming.get_row_at(0)[1]) == "2"
        assert str(streaming.get_row_at(2)[1]) == "yes"


async def test_without_settings_the_setup_comes_first_and_installs(
    where: Layout, tmp_path: Path
) -> None:
    music = tmp_path / "music"
    music.mkdir()
    docker = FakeDocker(state="absent")
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 60)) as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, SetupScreen)
        screen.query_one("#setup-ADMIN_USER", Input).value = "ana"
        screen.query_one("#setup-MUSIC_DIR", Input).value = str(music)
        screen.query_one("#setup-password", Input).value = "a long password"
        screen.query_one("#setup-password-again", Input).value = "a long password"
        screen.go()
        await app.workers.wait_for_complete()
        await pilot.pause()

        values = EnvFile.read(where.env_file).values()
        assert values["ADMIN_USER"] == "ana"
        assert values["DATA_DIR"] == str(where.default_data_dir)
        assert where.default_data_dir.is_dir()
        assert docker.calls[:3] == [
            ("build",),
            ("up",),
            ("admin", "user-create", "--username", "ana", "--admin", "--password-stdin"),
        ]
        assert ("server", "adopt-root", "--user", "ana", "--path", "/music/ana", "--name",
                "music") in docker.calls  # fmt: skip
        assert "a long password" in docker.passwords
        assert not isinstance(app.screen, SetupScreen)


async def test_the_setup_refuses_bad_values_and_runs_nothing(where: Layout, tmp_path: Path) -> None:
    docker = FakeDocker(state="absent")
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 60)) as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, SetupScreen)
        screen.query_one("#setup-ADMIN_USER", Input).value = "A"
        screen.query_one("#setup-MUSIC_DIR", Input).value = str(tmp_path / "nowhere")
        screen.query_one("#setup-password", Input).value = "short"
        screen.go()
        await pilot.pause()
        assert "2 to 32 characters" in str(
            screen.query_one("#setup-problem-ADMIN_USER", Static).render()
        )
        assert "does not exist" in str(
            screen.query_one("#setup-problem-MUSIC_DIR", Static).render()
        )
        assert "At least 8" in str(screen.query_one("#setup-problem-password", Static).render())
        assert docker.calls == []
        assert not where.env_file.exists()


async def edit_row(pilot: Any, app: AdminApp, table: str, rows_down: int) -> None:
    """Focus a settings table, move to a row and press Enter on it: its edit dialog opens."""
    app.query_one(table, DataTable).focus()
    await pilot.press(*["down"] * rows_down, "enter")
    await pilot.pause()


async def test_a_setting_is_edited_in_a_dialog_then_saved_with_ctrl_s(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        await edit_row(pilot, app, "#settings-table", 3)  # PORT is the fourth field
        assert isinstance(app.screen, EditScreen)
        field = app.screen.query_one("#text", Input)
        field.focus()
        field.value = "not a port"
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, EditScreen), "a problem keeps the dialog open"
        assert "1 to 65535" in str(app.screen.query_one("#problem", Static).render())
        assert EnvFile.read(where.env_file).get("PORT") == "8080", "nothing saved yet"

        field.value = "9000"
        await pilot.press("enter")
        await pilot.pause()
        assert not isinstance(app.screen, EditScreen)
        assert app._env_edits == {"PORT": "9000"}  # type: ignore[attr-defined]
        assert EnvFile.read(where.env_file).get("PORT") == "8080", "pending, not saved"

        await edit_row(pilot, app, "#settings-table", 1)  # BIND_ADDRESS, one row down
        assert isinstance(app.screen, EditScreen)
        address = app.screen.query_one("#text", Input)
        address.focus()
        address.value = "192.168.1.29"
        await pilot.pause()
        assert "unencrypted" in str(app.screen.query_one("#warning", Static).render())
        await pilot.press("enter")
        await pilot.pause()

        app.query_one("#settings-table", DataTable).focus()
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.click("#yes")  # Restart now
        await app.workers.wait_for_complete()
        values = EnvFile.read(where.env_file).values()
        assert values["PORT"] == "9000" and values["BIND_ADDRESS"] == "192.168.1.29"
        assert ("restart",) in docker.calls
        assert ("build",) not in docker.calls, "only UID and GID need a rebuild"
        assert app._env_edits == {}  # type: ignore[attr-defined]


async def test_escape_with_pending_settings_asks_before_discarding(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    app = AdminApp(where, cast(Compose, FakeDocker()))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        await edit_row(pilot, app, "#settings-table", 3)
        app.screen.query_one("#text", Input).value = "9000"
        await pilot.press("enter")
        await pilot.pause()
        app.query_one("#settings-table", DataTable).focus()
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.click("#no")
        await pilot.pause()
        assert app._env_edits == {"PORT": "9000"}  # type: ignore[attr-defined]
        app.query_one("#settings-table", DataTable).focus()
        await pilot.press("escape")
        await pilot.pause()
        await pilot.click("#yes")
        await pilot.pause()
        assert app._env_edits == {}  # type: ignore[attr-defined]
        assert "9000" not in str(app.query_one("#settings-table", DataTable).get_row_at(3)[1])


async def test_ctrl_s_with_nothing_pending_changes_nothing(where: Layout, tmp_path: Path) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        app.save_settings()  # nothing pending: nothing to do
        await pilot.pause()
        assert "Nothing changed" in text_of(app, "#message")
        assert ("restart",) not in docker.calls
        assert not any(call[:2] == ("admin", "settings-set") for call in docker.calls)


async def test_streaming_rows_are_edited_and_saved_with_ctrl_s(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        await edit_row(pilot, app, "#stream-table", 0)  # transcodes at once
        field = app.screen.query_one("#text", Input)
        field.focus()
        field.value = "9"
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, EditScreen), "9 is above the limit of 8"
        field.value = "4"
        await pilot.press("enter")
        await pilot.pause()
        app.query_one("#stream-table", DataTable).focus()
        await pilot.press("ctrl+s")
        await app.workers.wait_for_complete()
        await pilot.pause()
        saved = [call for call in docker.calls if call[:2] == ("admin", "settings-set")]
        assert len(saved) == 1
        assert "max_transcodes=4" in saved[0] and "wav_to_flac=true" in saved[0]
        assert app._stream_edits == {}  # type: ignore[attr-defined]


async def test_a_new_account_asks_for_a_name_then_a_password_on_stdin(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        app.query_one("#user-table", DataTable).focus()
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, TextScreen), "a asks for the name"
        app.screen.query_one("#text", Input).value = "bob"
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, PasswordScreen)
        app.screen.query_one("#first", Input).value = "a long password"
        app.screen.query_one("#second", Input).value = "a long password"
        await pilot.click("#yes")
        await app.workers.wait_for_complete()
        index = docker.calls.index(
            ("admin", "user-create", "--username", "bob", "--password-stdin")
        )
        assert docker.passwords[index] == "a long password"
        assert all("a long password" not in part for call in docker.calls for part in call)


async def test_the_user_keys_only_act_while_the_table_has_the_focus(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    app = AdminApp(where, cast(Compose, FakeDocker()))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        app.query_one("#sections", OptionList).focus()
        await pilot.press("a")  # the sections list has no `a`
        await pilot.pause()
        assert not isinstance(app.screen, TextScreen)
        app.query_one("#user-table", DataTable).focus()
        await pilot.press("o")  # quota: a dialog with the current quota
        await pilot.pause()
        assert isinstance(app.screen, TextScreen)
        await pilot.press("escape")
        await pilot.pause()


async def test_the_device_delete_key_asks_then_signs_the_device_out(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    docker.device_rows = [
        {
            "device_id": "d1", "username": "ana", "name": "phone", "kind": "app",
            "last_seen_utc": "2026-11-10T10:00:00", "active": True,
        }
    ]  # fmt: skip
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        app.query_one("#device-table", DataTable).focus()
        await pilot.press("delete")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.click("#yes")
        await app.workers.wait_for_complete()
        assert ("admin", "device-revoke", "--device-id", "d1") in docker.calls


async def test_the_scan_key_scans_every_owner_of_the_libraries(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        app.query_one("#root-table", DataTable).focus()
        await pilot.press("n")
        await app.workers.wait_for_complete()
        assert ("server", "scan", "--user", "ana") in docker.calls


async def test_the_l_key_reads_the_last_lines_again(where: Layout, tmp_path: Path) -> None:
    configured(where, tmp_path)
    app = AdminApp(where, cast(Compose, FakeDocker()))
    async with app.run_test(size=(120, 32)) as pilot:
        await app.workers.wait_for_complete()
        app.query_one("#sections", OptionList).focus()
        await pilot.press(*["down"] * 6, "enter")
        await pilot.pause()
        app.query_one("#log-view", RichLog).focus()
        await pilot.press("f")  # pause
        await pilot.press("l")
        await app.workers.wait_for_complete()
        await pilot.pause()
        lines = [line.text for line in app.query_one("#log-view", RichLog).lines]
        assert "server started" in lines
        assert app._following is False  # type: ignore[attr-defined]


async def test_the_setup_warns_about_plain_http_while_typing(where: Layout) -> None:
    app = AdminApp(where, cast(Compose, FakeDocker(state="absent")))
    async with app.run_test(size=(140, 60)) as pilot:
        await pilot.pause()
        screen = app.screen
        warning = screen.query_one("#setup-warning-BIND_ADDRESS", Static)
        assert warning.display is False
        screen.query_one("#setup-BIND_ADDRESS", Input).value = "192.168.1.29"
        await pilot.pause()
        await pilot.pause()  # the change message reaches the screen one tick later
        assert warning.display is True
        assert "unencrypted" in str(warning.render())
        await pilot.press("s")  # Start does nothing before the setup is done
        await pilot.pause()
        assert app.docker.calls == []  # type: ignore[attr-defined]


async def test_the_theme_is_mtee(where: Layout, tmp_path: Path) -> None:
    configured(where, tmp_path)
    app = AdminApp(where, cast(Compose, FakeDocker()))
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        assert app.theme == "mtee"


async def test_a_section_opens_on_enter_and_moves_the_breadcrumb(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    app = AdminApp(where, cast(Compose, FakeDocker()))
    async with app.run_test(size=(120, 32)) as pilot:
        await app.workers.wait_for_complete()
        assert app.query_one(ContentSwitcher).current == "status"
        app.query_one("#sections", OptionList).focus()
        await pilot.press("down", "enter")
        await pilot.pause()
        assert app.query_one(ContentSwitcher).current == "libraries"
        assert "libraries" in text_of(app, "#crumb")
        assert "mtee remote" in text_of(app, "#crumb")
        assert "@" in text_of(app, "#who") and "server 0.1.0" in text_of(app, "#who")


async def test_the_hint_line_follows_the_focused_section(where: Layout, tmp_path: Path) -> None:
    configured(where, tmp_path)
    app = AdminApp(where, cast(Compose, FakeDocker()))
    async with app.run_test(size=(120, 32)) as pilot:
        await app.workers.wait_for_complete()
        sections = app.query_one("#sections", OptionList)
        sections.focus()
        await pilot.pause()
        assert "↑↓ section" in text_of(app, "#hints")
        await pilot.press("down", "enter")  # open libraries
        app.query_one("#root-table").focus()
        await pilot.pause()
        assert "a adopt" in text_of(app, "#hints") and "n scan all" in text_of(app, "#hints")
        sections.focus()
        await pilot.press(*["down"] * 5, "enter")  # open logs
        app.query_one("#log-view").focus()
        await pilot.pause()
        assert "f pause" in text_of(app, "#hints")
        await pilot.press("f")
        await pilot.pause()
        assert "f follow" in text_of(app, "#hints")


async def test_the_dashboard_shows_the_disk_bars(
    where: Layout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured(where, tmp_path)
    where.default_data_dir.mkdir(parents=True)  # the data folder of the settings
    env = EnvFile.read(where.env_file)
    env.set("DATA_DIR", str(where.default_data_dir))
    env.write(where.env_file)
    monkeypatch.setattr(
        app_module.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(total=600 * GIB, used=412 * GIB, free=188 * GIB),
    )
    app = AdminApp(where, cast(Compose, FakeDocker()))
    async with app.run_test(size=(120, 32)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        disk = text_of(app, "#dash-disk")
        assert "music" in disk and "data" in disk
        assert disk.count("412 / 600 GB") == 2
        assert disk.count("█") == 40  # two bars of 20 cells, 14 of them used


async def test_a_missing_folder_has_no_disk_bar(
    where: Layout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured(where, tmp_path)  # the data folder is not created: it is skipped
    monkeypatch.setattr(
        app_module.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(total=600 * GIB, used=412 * GIB, free=188 * GIB),
    )
    app = AdminApp(where, cast(Compose, FakeDocker()))
    async with app.run_test(size=(120, 32)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        disk = text_of(app, "#dash-disk")
        assert "music" in disk and "data" not in disk


async def test_the_live_log_shows_the_follower_lines_and_stops_on_exit(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(120, 32)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause(0.5)  # the interface empties the lines it was sent on its next tick
        assert docker.follows == [200]
        dashboard = [line.text for line in app.query_one("#dash-log", RichLog).lines]
        assert "compose line one" in dashboard and "compose line two" in dashboard
    assert docker.follow is not None and docker.follow.terminated


async def test_the_logs_section_pauses_with_f(where: Layout, tmp_path: Path) -> None:
    configured(where, tmp_path)
    app = AdminApp(where, cast(Compose, FakeDocker()))
    async with app.run_test(size=(120, 32)) as pilot:
        await app.workers.wait_for_complete()
        app.query_one("#sections", OptionList).focus()
        await pilot.press(*["down"] * 6, "enter")
        await pilot.pause()
        assert app.query_one(ContentSwitcher).current == "logs"
        app.query_one("#log-view").focus()
        await pilot.press("f")
        await pilot.pause()
        assert app.section == "logs" and app._following is False  # type: ignore[attr-defined]


async def until(pilot: Any, condition: Callable[[], bool], timeout: float = 5.0) -> None:
    """Let the interface and its workers run until `condition` holds, or the timeout ends."""
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        await pilot.pause(0.02)


async def test_an_arrow_in_the_sections_list_opens_the_section_without_enter(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    app = AdminApp(where, cast(Compose, FakeDocker()))
    async with app.run_test(size=(120, 32)) as pilot:
        await app.workers.wait_for_complete()
        app.query_one("#sections", OptionList).focus()
        await pilot.press("down")  # no Enter
        await pilot.pause()
        assert app.query_one(ContentSwitcher).current == "libraries"
        assert "libraries" in text_of(app, "#crumb")
        await pilot.press("down")
        await pilot.pause()
        assert app.query_one(ContentSwitcher).current == "users"
        assert app._painted["users"].startswith("[#C6FF1A]▶")  # type: ignore[attr-defined]
        assert not app._painted["libraries"].startswith("[#C6FF1A]▶")  # type: ignore[attr-defined]


async def test_two_ticks_while_a_read_runs_start_only_one_read(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(120, 32)) as pilot:
        await app.workers.wait_for_complete()
        docker.gate = threading.Event()  # the state read now waits
        before = docker.state_calls
        app._tick()  # starts the light read, which waits on the gate
        app._tick()  # a read runs: this one starts nothing
        await until(pilot, lambda: docker.state_calls > before)
        await pilot.pause(0.2)
        assert docker.state_calls == before + 1
        docker.gate.set()
        await app.workers.wait_for_complete()
        assert docker.state_calls == before + 1


async def test_f5_while_the_full_read_runs_queues_one_read_and_never_overlaps(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(120, 32)) as pilot:
        await app.workers.wait_for_complete()
        docker.gate = threading.Event()  # the admin calls now wait
        started = docker.calls.count(("admin", "status"))
        await pilot.press("f5")
        await until(pilot, lambda: docker.calls.count(("admin", "status")) > started)
        await pilot.press("f5")  # the full read runs: this one waits for it
        await pilot.pause(0.2)
        assert docker.calls.count(("admin", "status")) == started + 1, "no overlap"
        docker.gate.set()
        await app.workers.wait_for_complete()
        assert docker.calls.count(("admin", "status")) == started + 2, "one queued read ran"


async def test_a_refresh_with_unchanged_data_does_not_clear_the_users_table(
    where: Layout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        table = app.query_one("#user-table", DataTable)
        assert table.row_count == 1
        clears: list[int] = []
        original: Any = table.clear

        def spy(*args: Any, **kwargs: Any) -> Any:
            clears.append(1)
            return original(*args, **kwargs)

        monkeypatch.setattr(table, "clear", spy)
        admin_before = len(docker.calls)
        app.action_refresh()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert len(docker.calls) > admin_before, "the full read did run"
        assert clears == [], "unchanged rows are not redrawn"
        assert table.row_count == 1


async def test_the_five_second_tick_reads_only_the_state_and_health(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(120, 32)) as pilot:
        await app.workers.wait_for_complete()
        admin_before = len(docker.calls)
        state_before = docker.state_calls
        app._tick()
        await until(pilot, lambda: docker.state_calls > state_before)
        await app.workers.wait_for_complete()
        assert docker.state_calls == state_before + 1
        assert len(docker.calls) == admin_before, "no admin command on the 5 s tick"


# -- the trash (milestone 144 W1c) ------------------------------------------------------


async def test_the_libraries_show_the_trash_and_its_auto_empty_days(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert ("admin", "trash") in docker.calls
        assert text_of(app, "#trash-line") == ("Trash: 3 files · 2.0 GB · auto-empty after 30 days")
        assert str(app.query_one("#trash-table", DataTable).get_row_at(0)[1]) == "30"


async def test_the_trash_is_read_only_in_the_full_read(where: Layout, tmp_path: Path) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(120, 32)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        before = docker.calls.count(("admin", "trash"))
        app._tick()  # the five second tick: state and health only
        await pilot.pause(0.1)
        await app.workers.wait_for_complete()
        assert docker.calls.count(("admin", "trash")) == before


async def test_the_t_key_asks_then_empties_the_trash(where: Layout, tmp_path: Path) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        app.query_one("#sections", OptionList).focus()
        await pilot.press("t")
        await pilot.pause()
        assert not isinstance(app.screen, ConfirmScreen), "t acts only in the libraries"

        app.query_one("#root-table", DataTable).focus()
        await pilot.press("t")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        question = str(app.screen.query_one(".question", Static).render())
        assert question == (
            "Empty the server trash? 3 files, 2.0 GB are deleted for good. This cannot be undone."
        )
        await pilot.press("escape")
        await pilot.pause()
        assert not any(call[:2] == ("admin", "empty-trash") for call in docker.calls)

        await pilot.press("t")
        await pilot.pause()
        app.screen.query_one("#yes", Button).press()
        await until(pilot, lambda: ("admin", "empty-trash") in docker.calls)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert text_of(app, "#message") == "Purged 3 files, 2.0 GB."


async def test_the_auto_empty_row_is_edited_and_saved_with_set_trash_days(
    where: Layout, tmp_path: Path
) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        await edit_row(pilot, app, "#trash-table", 0)
        assert isinstance(app.screen, EditScreen)
        field = app.screen.query_one("#text", Input)
        field.focus()
        field.value = "3651"
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, EditScreen), "3651 is above the limit of 3650"
        field.value = "7"
        await pilot.press("enter")
        await until(pilot, lambda: ("admin", "set-trash-days", "7") in docker.calls)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert text_of(app, "#message") == "Saved."
        assert text_of(app, "#trash-line") == ("Trash: 3 files · 2.0 GB · auto-empty after 7 days")
        assert [call for call in docker.calls if call[1] == "set-trash-days"] == [
            ("admin", "set-trash-days", "7")
        ]


async def test_zero_days_shows_auto_empty_off(where: Layout, tmp_path: Path) -> None:
    configured(where, tmp_path)
    docker = FakeDocker()
    docker.trash_days = 0
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert text_of(app, "#trash-line").endswith("auto-empty off")


async def test_u_says_to_update_from_the_pc_when_the_source_is_private(
    where: Layout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured(where, tmp_path)

    def refused(where_: Layout, origin: object) -> None:
        raise PrivateSourceError(PRIVATE_SOURCE_MESSAGE)

    monkeypatch.setattr(app_module, "update", refused)
    docker = FakeDocker()
    app = AdminApp(where, cast(Compose, docker))
    async with app.run_test(size=(140, 45)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.press("u")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        app.screen.query_one("#yes", Button).press()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert text_of(app, "#message") == (
            "This server is updated from your PC: run scripts/deploy_server.ps1 there."
        )
        assert not any("build" in call or "up" in call for call in docker.calls)
