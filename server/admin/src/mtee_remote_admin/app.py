"""The terminal interface of a MTEE Remote server: status, settings, accounts, devices, libraries.

It runs on the server host. Everything that touches Docker or the server runs in a worker thread
(`_background`), so the screen never freezes; the result comes back on the interface thread.
Without a settings file, the setup screen comes first (`SetupScreen`).

The look is in `admin.tcss` and the theme `mtee`: a header line, the sections on the left, the
section's panel on the right, and a hint line at the bottom for the keys of the focused section.
A key acts only while the table of its section has the focus (`check_action`). Settings and
streaming values are rows: Enter edits one in a dialog, and ctrl+s saves the pending edits.
The status section is a dashboard; its live log, and the logs section, follow `compose logs -f`.
"""

from __future__ import annotations

import getpass
import json
import queue
import shutil
import socket
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, ClassVar

from rich.markup import escape
from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult, ScreenStackError
from textual.binding import Binding, BindingType
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.dom import DOMNode
from textual.screen import ModalScreen, Screen
from textual.theme import Theme
from textual.widgets import (
    ContentSwitcher,
    DataTable,
    Input,
    Label,
    OptionList,
    RichLog,
    Static,
)
from textual.widgets.option_list import Option
from textual.worker import Worker, WorkerState

from . import __version__
from .compose import Compose, ComposeError, docker_available, health
from .envfile import BUILD_KEYS, FIELD_BY_KEY, FIELDS, EnvFile, problems
from .paths import Layout, read_origin
from .screens import (
    ConfirmScreen,
    EditScreen,
    PasswordScreen,
    TextScreen,
    check_password,
    show,
)
from .updater import PrivateSourceError, UpdateError, update

GIB = 1024**3
HEALTH_WAIT_S = 90
REFRESH_S = 5  # the light read: the container state and /health
FULL_S = 60  # the full read, in the background
LOG_TICK_S = 0.1
LOG_LINES = 500
TAIL_LINES = 200
SECTIONS = ("status", "libraries", "users", "devices", "streaming", "settings", "logs")
# The parts of the full read, each one admin command (`streaming` is the `settings` command).
ALL_PARTS = frozenset({"status", "users", "devices", "roots", "streaming", "trash"})
# The server data each section shows: opening a section reads only that data.
SECTION_DATA: dict[str, frozenset[str]] = {
    "status": frozenset({"status", "users", "devices", "roots"}),
    "libraries": frozenset({"roots", "trash"}),
    "users": frozenset({"users"}),
    "devices": frozenset({"devices"}),
    "streaming": frozenset({"streaming"}),
    "settings": frozenset(),
    "logs": frozenset(),
}
NOTES = {
    "status": "dashboard",
    "libraries": "",
    "users": "",
    "devices": "",
    "streaming": "transcodes",
    "settings": "server.env",
    "logs": "live",
}
ACCENT = "#C6FF1A"
MUTED = "#6B6B73"
GLOBAL_KEYS = "s start   x stop   r restart   u update   F5 read again   q quit"
TAIL = "tab next panel   q quit"
# The keys of each section's panel: active only while its table has the focus.
SECTION_KEYS = {
    "libraries": "a adopt   n scan all   t empty trash   enter edit days",
    "users": "a add   p password   o quota   d disable   m admin   del delete",
    "devices": "del sign out",
    "streaming": "enter edit   ctrl+s save   esc discard",
    "settings": "enter edit   ctrl+s save   esc discard",
}
HINTS = {
    "sections": "↑↓ section   enter open   tab next panel   " + GLOBAL_KEYS,
    "status": "tab next panel   " + GLOBAL_KEYS,
}
STREAM_KEYS = ("max_transcodes", "cache_limit_gb", "wav_to_flac", "lossless_cap")
STREAM_LABELS = {
    "max_transcodes": "Transcodes at once",
    "cache_limit_gb": "Transcode cache (GB)",
    "wav_to_flac": "Send WAV as FLAC",
    "lossless_cap": "Lossless cap",
}
STREAM_HELP = {
    "max_transcodes": "Streams transcoded at once, from 1 to 8.",
    "cache_limit_gb": "The transcode cache in GB, from 1 to 1000.",
    "wav_to_flac": "yes or no: send WAV files as FLAC.",
    "lossless_cap": 'none, or JSON such as {"sample_rate": 48000}.',
}
STREAM_NOTES = {
    "max_transcodes": "1 to 8",
    "cache_limit_gb": "1 to 1000",
    "wav_to_flac": "yes or no",
    "lossless_cap": "none or JSON",
}

MTEE = Theme(
    name="mtee",
    primary="#C6FF1A",
    secondary="#FF2E88",
    accent="#C6FF1A",
    warning="#FFB020",
    error="#FF4D4D",
    success="#C6FF1A",
    foreground="#FFFFFF",
    background="#111113",
    surface="#18181B",
    panel="#212125",
    dark=True,
)


def size_text(value: int | None) -> str:
    if value is None:
        return "no limit"
    if value >= GIB:
        return f"{value / GIB:.1f} GB"
    return f"{value / 1024**2:.0f} MB"


def count(n: int, one: str, many: str) -> str:
    return f"{n:,} {one if n == 1 else many}"


def dot(ok: bool) -> str:
    return "[#C6FF1A]●[/]" if ok else "[#FF4D4D]●[/]"


def disk_line(label: str, used: int, total: int) -> str:
    """A 20-cell bar: used in accent, free in the border colour, then the sizes in GB."""
    cells = 20
    filled = min(cells, round(cells * used / total)) if total else 0
    bar = f"[#C6FF1A]{'█' * filled}[/][#2E2E33]{'█' * (cells - filled)}[/]"
    return f"[#6B6B73]{label:<5}[/] {bar}  {used / GIB:.0f} / {total / GIB:.0f} GB"


def disk_usages(env: dict[str, str]) -> list[dict[str, Any]]:
    """The used and total space of the music and data folders; a missing folder is skipped."""
    found: list[dict[str, Any]] = []
    for label, key in (("music", "MUSIC_DIR"), ("data", "DATA_DIR")):
        if not env.get(key):
            continue
        path = Path(env[key]).expanduser()
        if not path.exists():
            continue
        usage = shutil.disk_usage(path)
        found.append({"label": label, "used": usage.used, "total": usage.total})
    return found


def trash_line(summary: dict[str, Any]) -> str:
    """`Trash: N files · X GB · auto-empty after D days` (`trash` command of the server)."""
    days = int(summary["auto_empty_days"])
    schedule = f"auto-empty after {days} days" if days else "auto-empty off"
    files = count(int(summary["entries"]), "file", "files")
    return f"Trash: {files} · {size_text(int(summary['bytes']))} · {schedule}"


def who() -> str:
    try:
        user = getpass.getuser()
    except (OSError, KeyError):
        user = "user"
    return f"{user}@{socket.gethostname()}"


Rows = list[tuple[str, tuple[Any, ...]]]


def fill_rows(table: DataTable, rows: Rows) -> None:
    """Replace the rows of `table`; the cursor stays on the same row key, else the same number."""
    cursor = max(table.cursor_row, 0)
    current = None
    if 0 <= table.cursor_row < table.row_count:
        current = table.ordered_rows[table.cursor_row].key.value
    table.clear()
    for key, cells in rows:
        table.add_row(*cells, key=key)
    if rows:
        keys = [key for key, _ in rows]
        target = keys.index(current) if current in keys else min(cursor, len(rows) - 1)
        table.move_cursor(row=target, animate=False)


def _between(low: int, high: int) -> Callable[[str], str | None]:
    def check(value: str) -> str | None:
        if not value.isdigit() or not low <= int(value) <= high:
            return f"A whole number from {low} to {high}."
        return None

    return check


def _yes_no(value: str) -> str | None:
    return None if value.lower() in ("yes", "no") else "Yes or no."


def _lossless(value: str) -> str | None:
    if value.lower() in ("", "none"):
        return None
    try:
        json.loads(value)
    except ValueError:
        return 'None, or JSON such as {"sample_rate": 48000}.'
    return None


STREAM_CHECKS: dict[str, Callable[[str], str | None]] = {
    "max_transcodes": _between(1, 8),
    "cache_limit_gb": _between(1, 1000),
    "wav_to_flac": _yes_no,
    "lossless_cap": _lossless,
}


class AdminApp(App[None]):
    """`mtee-remote-admin`."""

    TITLE = "MTEE Remote"
    SUB_TITLE = f"server admin {__version__}"
    CSS_PATH = "admin.tcss"
    # One binding per key; `check_action` decides, from the focused section, whether it acts.
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("s", "start", "Start"),
        Binding("x", "stop", "Stop"),
        Binding("r", "restart", "Restart"),
        Binding("u", "update", "Update"),
        Binding("f5", "refresh", "Refresh"),
        Binding("f", "toggle_follow", "Follow"),
        Binding("l", "read_logs", "Read logs"),
        Binding("a", "add", "Add"),
        Binding("p", "password", "Password"),
        Binding("o", "quota", "Quota"),
        Binding("d", "disable", "Disable"),
        Binding("m", "admin_flag", "Admin"),
        Binding("delete", "delete", "Delete"),
        Binding("n", "scan", "Scan"),
        Binding("t", "empty_trash", "Empty trash"),
        Binding("ctrl+s", "save", "Save"),
        Binding("escape", "discard", "Discard"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, where: Layout, compose: Compose | None = None) -> None:
        super().__init__()
        self.where = where
        self.docker = compose or Compose(where)
        self.users: list[dict[str, Any]] = []
        self.devices: list[dict[str, Any]] = []
        self.section = "status"
        self._highlight = "status"
        self._notes = dict(NOTES)
        self._painted: dict[str, str] = {}  # the prompt each section row shows now
        self._shown: dict[str, str] = {}  # the text each Static shows now
        self._shown_rows: dict[str, Rows] = {}  # the rows each table shows now
        self._following = True
        self._follower: subprocess.Popen[str] | None = None
        self._pending: queue.Queue[str] = queue.Queue()
        self._version = ""
        self._who = ""
        # The light read (state, health) and the full read (admin data), one of each at a time.
        self._light: dict[str, Any] = {}  # the last light read
        self._data: dict[str, Any] = {}  # the admin parts of the last full reads
        self._light_busy = False
        self._light_again = False
        self._full_busy = False
        self._full_queued: set[str] = set()
        self._announce = False  # say "Up to date." once the reads asked by F5 are done
        # The saved values, and the edits not saved yet (the rows show both).
        self._env_saved: dict[str, str] = {}
        self._env_edits: dict[str, str] = {}
        self._stream_saved: dict[str, str] = {}
        self._stream_edits: dict[str, str] = {}

    # -- layout -------------------------------------------------------------------------
    def compose(self) -> ComposeResult:
        with Horizontal(id="head"):
            yield Static("", id="crumb")
            yield Static("", id="who")
        with Horizontal(id="body"):
            yield OptionList(
                *(Option("", id=name) for name in SECTIONS), id="sections", classes="panel"
            )
            with ContentSwitcher(initial="status", id="switcher"):
                with Vertical(id="status"), Grid(id="dashboard"):
                    yield self._stat("dash-server", "server")
                    yield self._stat("dash-library", "library")
                    yield self._stat("dash-disk", "disk")
                    yield self._stat("dash-accounts", "accounts")
                    with Vertical(id="dash-live", classes="panel") as live:
                        live.border_title = "live log"
                        yield RichLog(id="dash-log", max_lines=LOG_LINES, wrap=True)
                with Vertical(id="libraries", classes="panel") as panel:
                    panel.border_title = "libraries"
                    yield DataTable(id="root-table", cursor_type="row")
                    yield Static("", id="trash-line", classes="help")
                    yield DataTable(id="trash-table", cursor_type="row")
                with Vertical(id="users", classes="panel") as panel:
                    panel.border_title = "users"
                    yield DataTable(id="user-table", cursor_type="row")
                with Vertical(id="devices", classes="panel") as panel:
                    panel.border_title = "devices"
                    yield DataTable(id="device-table", cursor_type="row")
                with Vertical(id="streaming", classes="panel") as panel:
                    panel.border_title = "streaming"
                    yield DataTable(id="stream-table", cursor_type="row")
                    yield Static("Applied by the server when it restarts.", classes="help")
                with Vertical(id="settings", classes="panel") as panel:
                    panel.border_title = "settings"
                    yield DataTable(id="settings-table", cursor_type="row")
                with Vertical(id="logs", classes="panel") as panel:
                    panel.border_title = "logs"
                    yield RichLog(id="log-view", max_lines=LOG_LINES, wrap=True)
        yield Static("", id="message")
        yield Static("", id="hints")

    @staticmethod
    def _stat(widget_id: str, title: str) -> Static:
        panel = Static("", id=widget_id, classes="panel")
        panel.border_title = title
        return panel

    def on_mount(self) -> None:
        self.register_theme(MTEE)
        self.theme = "mtee"
        self._who = who()
        self._set("#who", f"{self._who} · server —")
        self.query_one("#root-table", DataTable).add_columns(
            "Owner", "Library", "Folder", "Tracks", "Size", "To hash"
        )
        self.query_one("#user-table", DataTable).add_columns(
            "Name", "Admin", "Disabled", "Quota", "Used", "Devices"
        )
        self.query_one("#device-table", DataTable).add_columns(
            "Owner", "Device", "Kind", "Last seen", "Active"
        )
        self.query_one("#trash-table", DataTable).add_columns("setting", "value", "note")
        self.query_one("#stream-table", DataTable).add_columns("setting", "value", "note")
        self.query_one("#settings-table", DataTable).add_columns("setting", "value", "note")
        options = self.query_one("#sections", OptionList)
        if options.highlighted is not None and 0 <= options.highlighted < len(SECTIONS):
            self._highlight = SECTIONS[options.highlighted]
        for name in SECTIONS:
            self._paint_section(name)
        self._set_crumb()
        self._update_hints()
        self.set_interval(REFRESH_S, self._tick)
        self.set_interval(FULL_S, self._tick_full)
        self.set_interval(LOG_TICK_S, self._drain_log)
        if not self.where.configured:
            self.push_screen(SetupScreen(self.where, self.docker), self._after_setup)
            return
        self.load_settings()
        self.action_refresh()

    def _after_setup(self, done: bool | None) -> None:
        if not done:
            self.exit()
            return
        self.load_settings()
        self.action_refresh()

    def on_unmount(self) -> None:
        self._stop_follow()

    def say(self, text: str) -> None:
        self.query_one("#message", Static).update(text)

    # -- the shell: sections, breadcrumb, hints -----------------------------------------
    def _paint_section(self, name: str) -> None:
        """A section row: `▶ name` in accent when highlighted, then its note."""
        active = name == self._highlight
        head = f"[#C6FF1A]▶ {name:<10}[/]" if active else f"  {name:<10}"
        text = f"{head} [#6B6B73]{self._notes.get(name, '')}[/]"
        if self._painted.get(name) != text:
            self._painted[name] = text
            self.query_one("#sections", OptionList).replace_option_prompt(name, text)

    def _set_note(self, name: str, note: str) -> None:
        if self._notes.get(name) != note:
            self._notes[name] = note
            self._paint_section(name)

    @on(OptionList.OptionHighlighted, "#sections")
    def _highlight_section(self, event: OptionList.OptionHighlighted) -> None:
        """The section opens as the highlight moves on it: arrows need no Enter."""
        name = str(event.option_id)
        if name not in SECTIONS or name == self._highlight:
            return
        old, self._highlight = self._highlight, name
        self._paint_section(old)
        self._paint_section(name)
        self._show_section(name, refresh=False)

    @on(OptionList.OptionSelected, "#sections")
    def _open_section(self, event: OptionList.OptionSelected) -> None:
        """Enter (or a click) opens the section and reads its data again."""
        self._show_section(str(event.option_id), refresh=True)

    def _show_section(self, name: str, refresh: bool) -> None:
        """Show the section at once with the data held; read its own data when it was not shown."""
        if name not in SECTIONS:
            return
        changed = name != self.section
        self.section = name
        if changed:
            self.query_one("#switcher", ContentSwitcher).current = name
            self._set_crumb()
            self._update_hints()
        if (changed or refresh) and SECTION_DATA[name]:
            self._request_full(SECTION_DATA[name])

    def _set_crumb(self) -> None:
        self._set("#crumb", f"[b #C6FF1A]mtee remote[/][#6B6B73] / [/][b]{self.section}[/]")

    def _focus_section(self) -> str:
        """The section the focused widget belongs to; the sections list has its own hints."""
        try:
            node: DOMNode | None = self.focused
        except ScreenStackError:  # the app is closing: no screen is left
            return self.section
        while node is not None:
            if node.id == "sections":
                return "sections"
            if node.id in SECTIONS:
                return str(node.id)
            node = node.parent
        return self.section

    def _panel_focused(self) -> str | None:
        """The section whose panel holds the focus on the main screen; None in a dialog or setup."""
        try:
            if isinstance(self.screen, (ModalScreen, SetupScreen)):
                return None
            node: DOMNode | None = self.focused
        except ScreenStackError:
            return None
        while node is not None:
            if node.id in SECTIONS:
                return str(node.id)
            node = node.parent
        return None

    def _update_hints(self) -> None:
        key = self._focus_section()
        if key == "logs":
            keys = ("f pause" if self._following else "f follow") + "   l read again"
            text = f"{keys}   ·   {TAIL}"
        elif key in SECTION_KEYS:
            text = f"{SECTION_KEYS[key]}   ·   {TAIL}"
        else:
            text = HINTS.get(key, HINTS["status"])
        # Focus can move while the app closes, after its screen is gone: then there is no hint line.
        with suppress(NoMatches):
            self.query_one("#hints", Static).update(text)

    @on(events.DescendantFocus)
    def _focus_moved(self) -> None:
        self._update_hints()

    @on(events.DescendantBlur)
    def _focus_left(self) -> None:
        self._update_hints()

    # -- work in the background ---------------------------------------------------------
    @work(thread=True, exclusive=False)
    def _background(
        self,
        label: str,
        task: Callable[[], Any],
        done: Callable[[Any], None] | None = None,
        quiet: bool = False,
    ) -> None:
        if not quiet:
            self._on_interface(self.say, f"{label}…")
        try:
            result = task()
        except PrivateSourceError as error:
            self._on_interface(self.say, str(error))
            return
        except (ComposeError, UpdateError, OSError) as error:
            self._on_interface(self.say, f"{label} failed: {error}")
            return
        if done is not None:
            self._on_interface(done, result)

    def _on_interface(self, callback: Callable[..., Any], *args: Any) -> None:
        """Run `callback` on the interface thread from a worker; nothing if the app is closing."""
        with suppress(NoMatches, RuntimeError):
            self.call_from_thread(callback, *args)

    # -- status: the dashboard ----------------------------------------------------------
    def action_refresh(self) -> None:
        """F5 and every action: the light read and the full read, then "Up to date."."""
        self.say("Reading the server…")
        self._announce = True
        self._read_light(queue=True)
        self._request_full(ALL_PARTS)

    def _tick(self) -> None:
        """Every few seconds: the container state and /health only, without a message."""
        if self.where.configured and not isinstance(self.screen, SetupScreen):
            self._read_light(queue=False)

    def _tick_full(self) -> None:
        """Every minute: the admin data too, in the background."""
        if self.where.configured and not isinstance(self.screen, SetupScreen):
            self._request_full(ALL_PARTS)

    def _read_light(self, queue: bool) -> None:
        """Start the light read unless one runs. A `queue` request runs once more after it."""
        if self._light_busy:
            if queue:
                self._light_again = True
            return
        self._light_busy = True
        self._light_worker()

    @work(thread=True, exclusive=False, name="read-light")
    def _light_worker(self) -> None:
        result: dict[str, Any] | None = None
        error: Exception | None = None
        try:
            result = self._light_read()
        except (ComposeError, OSError) as failure:
            error = failure
        self._on_interface(self._light_done, result, error)

    def _light_read(self) -> dict[str, Any]:
        env = EnvFile.read(self.where.env_file).values() if self.where.configured else {}
        state = self.docker.state()
        reached, version = health(env.get("BIND_ADDRESS", ""), env.get("PORT", "8080"))
        return {
            "state": state,
            "reached": reached,
            "version": version,
            "disks": disk_usages(env),
            "env": env,
            "origin": read_origin(self.where),
        }

    def _light_done(self, result: dict[str, Any] | None, error: Exception | None) -> None:
        self._light_busy = False
        if error is not None or result is None:
            self._announce = False
            self.say(f"Reading the server failed: {error}")
        else:
            self._apply_light(result)
        if self._light_again:
            self._light_again = False
            self._read_light(queue=True)
        self._settle()

    def _apply_light(self, light: dict[str, Any]) -> None:
        previous = self._light.get("state")
        self._light = light
        self._version = light["version"] or self._version
        if light["state"] != previous:
            # The follower and the admin data follow the container state, and nothing else.
            if light["state"] == "running":
                self._ensure_follow()
                self._request_full(ALL_PARTS)
            else:
                self._data = {}
                self._stop_follow()
        self._render_data()

    def _request_full(self, parts: frozenset[str]) -> None:
        """Start the full read of `parts`; while one runs, its parts wait for one more read."""
        if self._full_busy:
            self._full_queued |= parts
            return
        self._full_busy = True
        self._full_worker(parts, self._light.get("state") == "running")

    @work(thread=True, exclusive=False, name="read-full")
    def _full_worker(self, parts: frozenset[str], running: bool) -> None:
        result: dict[str, Any] = {}
        error: Exception | None = None
        try:
            if running:
                result = self._admin_read(parts)
        except (ComposeError, OSError) as failure:
            error = failure
        self._on_interface(self._full_done, result, error)

    def _admin_read(self, parts: frozenset[str]) -> dict[str, Any]:
        found: dict[str, Any] = {}
        if "status" in parts:
            found["status"] = self.docker.admin("status")
        if "users" in parts:
            found["users"] = self.docker.admin("users")["users"]
        if "devices" in parts:
            found["devices"] = self.docker.admin("devices")["devices"]
        if "roots" in parts:
            found["roots"] = self.docker.admin("roots")["roots"]
        if "streaming" in parts:
            found["streaming"] = self.docker.admin("settings")["streaming"]
        if "trash" in parts:
            found["trash"] = self.docker.admin("trash")
        return found

    def _full_done(self, result: dict[str, Any], error: Exception | None) -> None:
        self._full_busy = False
        if error is not None:
            self._announce = False
            self.say(f"Reading the server failed: {error}")
        self._data.update(result)
        self._render_data()
        if self._light.get("state") == "running":
            self._ensure_follow()  # restarts the follower only when it died; a no-op otherwise
        if self._full_queued:
            parts, self._full_queued = frozenset(self._full_queued), set()
            self._request_full(parts)
        self._settle()

    def _settle(self) -> None:
        """Say "Up to date." once the reads asked by F5 have all finished."""
        if not self._announce or self._light_busy or self._light_again:
            return
        if self._full_busy or self._full_queued:
            return
        self._announce = False
        running = self._light.get("state") == "running"
        self.say("Up to date." if running else "The server is not running.")

    def _render_data(self) -> None:
        """Show the held data. Each widget is touched only when its text or rows changed."""
        if not self._light:
            return
        view = {**self._light, **self._data}
        self._set("#who", f"{self._who} · server {self._version or '—'}")
        self._render_dashboard(view)
        self.users = view.get("users", [])
        self.devices = view.get("devices", [])
        self._fill_users()
        self._fill_devices()
        roots = view.get("roots", [])
        self._sync_rows(
            "root-table",
            [
                (
                    root["root_id"],
                    (
                        root["username"],
                        root["name"],
                        root["relative_dir"] or "(whole folder)",
                        f"{root['items']:,}",
                        size_text(root["bytes"]),
                        f"{root['pending']:,}",
                    ),
                )
                for root in roots
            ],
        )
        if "streaming" in view:
            self._fill_streaming(view["streaming"])
        self._fill_trash(view.get("trash"))
        self._set_note("libraries", count(len(roots), "root", "roots") if "roots" in view else "")
        self._set_note(
            "users", count(len(self.users), "account", "accounts") if "users" in view else ""
        )
        active = sum(1 for device in self.devices if device["active"])
        self._set_note("devices", f"{active} signed in" if "devices" in view else "")
        self._set_note("streaming", "transcodes")

    def _render_dashboard(self, view: dict[str, Any]) -> None:
        running = view["state"] == "running"
        env: dict[str, str] = view["env"]
        origin = view["origin"]
        port = env.get("PORT", "8080")
        server = [
            f"{dot(running)} container [b]{escape(view['state'])}[/]",
            f"{dot(view['reached'])} "
            + (f"answers on port {port}" if view["reached"] else "not answering")
            + (f" · version {escape(view['version'])}" if view["version"] else ""),
            f"[#6B6B73]listens[/] {escape(env.get('BIND_ADDRESS', '127.0.0.1'))}:{escape(port)}",
        ]
        if env.get("PUBLIC_URL"):
            server.append(f"[#6B6B73]public[/] {escape(env['PUBLIC_URL'])}")
        server.append(f"[#6B6B73]source[/] {escape(origin.repo)} ({escape(origin.ref)})")
        if not running:
            server.append("[#6B6B73]press s to start the server[/]")
        self._set("#dash-server", "\n".join(server))

        status = view.get("status")
        if status:
            hashes = status["hashes"]
            library = [
                f"[b]{status['items']:,}[/] tracks · {size_text(status['library_bytes'])}",
                f"hashing {hashes['pending']:,} waiting · {hashes['error']:,} errors",
                f"{count(len(view.get('roots', [])), 'library', 'libraries')} · database"
                f" {size_text(status['database_bytes'])}",
            ]
            admins = [user["username"] for user in view.get("users", []) if user["is_admin"]]
            accounts = [
                f"[b]{count(status['users'], 'account', 'accounts')}[/]"
                f" · {count(status['devices'], 'device', 'devices')}",
                f"[#6B6B73]admin[/] {escape(', '.join(admins)) or 'none'}",
            ]
        else:
            library = ["[#6B6B73]no data while the server is down[/]"]
            accounts = ["[#6B6B73]no data while the server is down[/]"]
        self._set("#dash-library", "\n".join(library))
        self._set("#dash-accounts", "\n".join(accounts))

        disks = [disk_line(d["label"], d["used"], d["total"]) for d in view["disks"]]
        self._set("#dash-disk", "\n".join(disks) or "[#6B6B73]no folder to measure[/]")

    def _set(self, selector: str, text: str) -> None:
        """Set the text of a Static, only when the text is not the one it shows."""
        if self._shown.get(selector) == text:
            return
        self._shown[selector] = text
        self.query_one(selector, Static).update(text)

    def _sync_rows(self, table_id: str, rows: Rows) -> None:
        """Redraw a table only when its rows changed; same keys update their cells in place."""
        shown = self._shown_rows.get(table_id, [])
        if rows == shown:
            return
        self._shown_rows[table_id] = rows
        table = self.query_one(f"#{table_id}", DataTable)
        if [key for key, _ in rows] == [key for key, _ in shown]:
            columns = list(table.columns)
            for (key, before), (_, after) in zip(shown, rows, strict=True):
                for column, old, new in zip(columns, before, after, strict=True):
                    if old != new:
                        table.update_cell(key, column, new)
            return
        fill_rows(table, rows)

    # -- live log -----------------------------------------------------------------------
    def _ensure_follow(self) -> None:
        """Start `compose logs -f` when the server runs and no follower is alive."""
        if self._follower is not None and self._follower.poll() is None:
            return
        try:
            proc = self.docker.follow_logs(TAIL_LINES)
        except (ComposeError, OSError):
            self._follower = None
            return
        self._follower = proc
        self._read_follow(proc)

    def _stop_follow(self) -> None:
        proc, self._follower = self._follower, None
        if proc is not None and proc.poll() is None:
            proc.terminate()

    @work(thread=True, exclusive=False)
    def _read_follow(self, proc: subprocess.Popen[str]) -> None:
        """Read the lines of one follower until it ends, into a queue the interface empties.

        The thread never waits for the interface, so closing the app cannot block on it.
        """
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    self._pending.put(line.rstrip("\r\n"))
        except (OSError, ValueError):
            pass  # the stream was closed
        self._pending.put("(the log stream ended)")

    def _drain_log(self) -> None:
        """Write the lines the followers have read since the last tick, in one batch.

        An empty queue costs one check, so the tick is cheap while nothing is logged.
        """
        if self._pending.empty():
            return
        lines: list[str] = []
        while len(lines) < LOG_LINES:
            try:
                lines.append(self._pending.get_nowait())
            except queue.Empty:
                break
        # A line can arrive as the app closes, when its screen is gone: then it is dropped.
        with suppress(NoMatches), self.batch_update():
            dashboard = self.query_one("#dash-log", RichLog)
            view = self.query_one("#log-view", RichLog) if self._following else None
            for text in lines:
                dashboard.write(text)
                if view is not None:
                    view.write(text)

    def read_logs(self) -> None:
        self._following = False
        self._update_hints()

        def show_text(text: str) -> None:
            view = self.query_one("#log-view", RichLog)
            view.clear()
            for line in text.splitlines():
                view.write(line)
            self.say("Logs read. Press f to follow again.")

        self._background("Reading the logs", self.docker.logs, show_text)

    def action_toggle_follow(self) -> None:
        self._following = not self._following
        self._update_hints()
        self.say("Following the log." if self._following else "Paused: the logs stay as they are.")

    # -- settings -----------------------------------------------------------------------
    def load_settings(self) -> None:
        values = EnvFile.read(self.where.env_file).values()
        self._env_saved = {field.key: values.get(field.key, field.default()) for field in FIELDS}
        self._env_edits = {}
        self._render_settings()

    def _render_settings(self) -> None:
        rows = []
        for field in FIELDS:
            pending = field.key in self._env_edits
            value = self._env_edits.get(field.key, self._env_saved.get(field.key, ""))
            note = "•" if pending else ("rebuild" if field.key in BUILD_KEYS else "")
            rows.append(
                (
                    field.key,
                    (
                        Text.assemble(field.label, ("  " + field.key, MUTED)),
                        Text(value, style=ACCENT if pending else ""),
                        Text(note, style=ACCENT if pending else MUTED),
                    ),
                )
            )
        self._sync_rows("settings-table", rows)

    @on(DataTable.RowSelected, "#settings-table")
    def edit_setting(self, event: DataTable.RowSelected) -> None:
        key = str(event.row_key.value)
        field = FIELD_BY_KEY[key]
        current = self._env_edits.get(key, self._env_saved.get(key, field.default()))

        def done(value: str | None) -> None:
            if value is None:
                return
            if value == self._env_saved.get(key):
                self._env_edits.pop(key, None)
            else:
                self._env_edits[key] = value
            self._render_settings()
            self.say(f"{field.label} changed. ctrl+s saves it.")

        self.push_screen(
            EditScreen(field.label, field.help, current, field.check, field.warning), done
        )

    def save_settings(self) -> None:
        if not self._env_edits:
            self.say("Nothing changed.")
            return
        values = {
            f.key: self._env_edits.get(f.key, self._env_saved.get(f.key, "")).strip()
            for f in FIELDS
        }
        found = problems(values)
        if found:
            details = "; ".join(f"{FIELD_BY_KEY[key].label}: {text}" for key, text in found.items())
            self.say(f"{len(found)} settings need a change; nothing was saved. {details}")
            return
        env = EnvFile.read(self.where.env_file)
        before = env.values()
        changed = {key for key in self._env_edits if before.get(key, "") != values[key]}
        if not changed:
            self._env_edits = {}
            self._render_settings()
            self.say("Nothing changed.")
            return
        for key in changed:
            env.set(key, values[key])
        env.write(self.where.env_file)
        self._env_saved = dict(values)
        self._env_edits = {}
        self._render_settings()
        rebuild = bool(changed & BUILD_KEYS)

        def apply(answer: bool | None) -> None:
            if not answer:
                self.say("Saved. Restart the server (r) to apply.")
                return
            if rebuild:
                self._background(
                    "Rebuilding and restarting",
                    lambda: (self.docker.build(), self.docker.restart()),
                    lambda _r: self.action_refresh(),
                )
            else:
                self._background(
                    "Restarting", self.docker.restart, lambda _r: self.action_refresh()
                )

        what = "rebuild and restart" if rebuild else "restart"
        self.push_screen(
            ConfirmScreen(
                f"Saved {', '.join(sorted(changed))}. {what.capitalize()} the server now?",
                what.capitalize(),
            ),
            apply,
        )

    # -- streaming ----------------------------------------------------------------------
    def _fill_streaming(self, values: dict[str, Any]) -> None:
        cap = values.get("lossless_cap")
        self._stream_saved = {
            "max_transcodes": str(values["max_transcodes"]),
            "cache_limit_gb": str(values["cache_limit_gb"]),
            "wav_to_flac": "yes" if values["wav_to_flac"] else "no",
            "lossless_cap": "none" if cap is None else _json(cap),
        }
        self._render_streaming()

    def _stream_text(self, key: str) -> str:
        return self._stream_edits.get(key, self._stream_saved.get(key, ""))

    def _render_streaming(self) -> None:
        rows = []
        for key in STREAM_KEYS:
            pending = key in self._stream_edits
            rows.append(
                (
                    key,
                    (
                        Text(STREAM_LABELS[key]),
                        Text(self._stream_text(key), style=ACCENT if pending else ""),
                        Text(
                            "•" if pending else STREAM_NOTES[key],
                            style=ACCENT if pending else MUTED,
                        ),
                    ),
                )
            )
        self._sync_rows("stream-table", rows)

    @on(DataTable.RowSelected, "#stream-table")
    def edit_stream(self, event: DataTable.RowSelected) -> None:
        key = str(event.row_key.value)
        label = STREAM_LABELS[key]

        def done(value: str | None) -> None:
            if value is None:
                return
            if value == self._stream_saved.get(key):
                self._stream_edits.pop(key, None)
            else:
                self._stream_edits[key] = value
            self._render_streaming()
            self.say(f"{label} changed. ctrl+s saves it.")

        self.push_screen(
            EditScreen(label, STREAM_HELP[key], self._stream_text(key), STREAM_CHECKS[key]), done
        )

    def save_streaming(self) -> None:
        if not self._stream_edits:
            self.say("Nothing changed.")
            return
        values = {key: self._stream_text(key) for key in STREAM_KEYS}
        cap = values["lossless_cap"]
        wav = "true" if values["wav_to_flac"].lower() == "yes" else "false"
        pairs = [
            f"max_transcodes={values['max_transcodes']}",
            f"cache_limit_gb={values['cache_limit_gb']}",
            f"wav_to_flac={wav}",
            f"lossless_cap={'null' if cap.lower() in ('', 'none') else cap}",
        ]

        def done(answer: dict[str, Any]) -> None:
            self._stream_edits = {}
            self._render_streaming()
            self.say(str(answer.get("message", "Saved.")))
            self.action_refresh()

        self._background(
            "Saving the streaming settings",
            lambda: self.docker.admin("settings-set", *pairs),
            done,
        )

    # -- trash --------------------------------------------------------------------------
    def _fill_trash(self, summary: dict[str, Any] | None) -> None:
        """The trash line and the auto-empty row; blank while the server is down."""
        if summary is None:
            self._set("#trash-line", "")
            self._sync_rows("trash-table", [])
            return
        self._set("#trash-line", trash_line(summary))
        days = int(summary["auto_empty_days"])
        self._sync_rows(
            "trash-table",
            [
                (
                    "auto-empty",
                    (
                        Text("Trash auto-empty (days)"),
                        Text(str(days), style=""),
                        Text("0 = never · 0 to 3650", style=MUTED),
                    ),
                )
            ],
        )

    @on(DataTable.RowSelected, "#trash-table")
    def edit_trash_days(self, event: DataTable.RowSelected) -> None:
        del event
        summary = self._data.get("trash")
        if summary is None:
            self.say("Read the server first.")
            return

        def done(value: str | None) -> None:
            if value is None:
                return
            self._background(
                "Saving the trash setting",
                lambda: self.docker.admin("set-trash-days", value),
                self._trash_saved,
            )

        self.push_screen(
            EditScreen(
                "Trash auto-empty (days)",
                "Days a trashed file is kept before the server empties it. 0 means never.",
                str(summary["auto_empty_days"]),
                _between(0, 3650),
            ),
            done,
        )

    def action_empty_trash(self) -> None:
        summary = self._data.get("trash")
        if summary is None:
            self.say("Read the server first.")
            return
        entries = int(summary["entries"])
        if entries == 0:
            self.say("The trash is empty.")
            return

        def emptied(answer: bool | None) -> None:
            if answer:
                self._background(
                    "Emptying the trash",
                    lambda: self.docker.admin("empty-trash"),
                    self._trash_emptied,
                )

        self.push_screen(
            ConfirmScreen(
                f"Empty the server trash? {count(entries, 'file', 'files')}, "
                f"{size_text(int(summary['bytes']))} are deleted for good. "
                "This cannot be undone.",
                "Empty trash",
                danger=True,
            ),
            emptied,
        )

    def _trash_emptied(self, answer: dict[str, Any]) -> None:
        purged = count(int(answer["purged"]), "file", "files")
        self.say(f"Purged {purged}, {size_text(int(answer['bytes']))}.")
        self._reread_quietly()

    def _trash_saved(self, answer: dict[str, Any]) -> None:
        self.say(str(answer.get("message", "Saved.")))
        self._reread_quietly()

    def _reread_quietly(self) -> None:
        """Read the state and the data again without the "Up to date." message, which would
        replace the message just shown."""
        self._read_light(queue=False)
        self._request_full(ALL_PARTS)

    # -- the container ------------------------------------------------------------------
    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Each key acts only where its panel is; the container keys once the server is set up."""
        if action in ("start", "stop", "restart", "update", "refresh"):
            return self.where.configured and not isinstance(self.screen, SetupScreen)
        panel = self._panel_focused()
        if action == "add":
            return panel in ("users", "libraries")
        if action in ("password", "quota", "disable", "admin_flag"):
            return panel == "users"
        if action == "delete":
            return panel in ("users", "devices")
        if action in ("scan", "empty_trash"):
            return panel == "libraries"
        if action in ("toggle_follow", "read_logs"):
            return panel == "logs"
        if action == "save":
            return panel in ("settings", "streaming")
        if action == "discard":
            if panel == "settings":
                return bool(self._env_edits)
            if panel == "streaming":
                return bool(self._stream_edits)
            return False
        return True

    def action_start(self) -> None:
        self._background("Starting", self.docker.up, lambda _r: self.action_refresh())

    def action_stop(self) -> None:
        def stop(answer: bool | None) -> None:
            if answer:
                self._background("Stopping", self.docker.stop, lambda _r: self.action_refresh())

        self.push_screen(
            ConfirmScreen(
                "Stop the server? Your devices cannot sync until it runs again.",
                "Stop",
                danger=True,
            ),
            stop,
        )

    def action_restart(self) -> None:
        self._background("Restarting", self.docker.restart, lambda _r: self.action_refresh())

    def action_update(self) -> None:
        origin = read_origin(self.where)

        def run(answer: bool | None) -> None:
            if not answer:
                return

            def task() -> None:
                update(self.where, origin)
                self.docker.build()
                self.docker.up()

            self._background("Updating", task, lambda _r: self.action_refresh())

        self.push_screen(
            ConfirmScreen(
                f"Download {origin.repo} ({origin.ref}), rebuild the image and restart? "
                "Your settings and data stay; the current source is kept as source.previous.",
                "Update",
            ),
            run,
        )

    # -- the keys of the panels ---------------------------------------------------------
    def action_add(self) -> None:
        if self._panel_focused() == "users":
            self.add_user()
        else:
            self.adopt_root()

    def action_password(self) -> None:
        self.set_password()

    def action_quota(self) -> None:
        self.set_quota()

    def action_disable(self) -> None:
        self.toggle_disabled()

    def action_admin_flag(self) -> None:
        self.toggle_admin()

    def action_delete(self) -> None:
        if self._panel_focused() == "devices":
            self.revoke_device()
        else:
            self.delete_user()

    def action_scan(self) -> None:
        self.scan_all()

    def action_read_logs(self) -> None:
        self.read_logs()

    def action_save(self) -> None:
        if self._panel_focused() == "streaming":
            self.save_streaming()
        else:
            self.save_settings()

    def action_discard(self) -> None:
        panel = self._panel_focused()
        if panel not in ("settings", "streaming"):
            return

        def discard(answer: bool | None) -> None:
            if not answer:
                return
            if panel == "settings":
                self._env_edits = {}
                self._render_settings()
            else:
                self._stream_edits = {}
                self._render_streaming()
            self.say("Changes discarded.")

        self.push_screen(ConfirmScreen("Discard the changes?", "Discard", danger=True), discard)

    # -- users --------------------------------------------------------------------------
    def _fill_users(self) -> None:
        self._sync_rows(
            "user-table",
            [
                (
                    user["username"],
                    (
                        user["username"],
                        "yes" if user["is_admin"] else "",
                        "yes" if user["disabled"] else "",
                        size_text(user["quota_bytes"]),
                        size_text(user["used_bytes"]),
                        str(user["devices"]),
                    ),
                )
                for user in self.users
            ],
        )

    def selected_user(self) -> dict[str, Any] | None:
        table = self.query_one("#user-table", DataTable)
        if not self.users or table.cursor_row < 0 or table.cursor_row >= len(self.users):
            self.say("Choose an account in the list first.")
            return None
        return self.users[table.cursor_row]

    def _admin_then_refresh(self, label: str, *args: str, password: str | None = None) -> None:
        def done(answer: dict[str, Any]) -> None:
            self.say(str(answer.get("message", "Done.")))
            self.action_refresh()

        self._background(label, lambda: self.docker.admin(*args, password=password), done)

    def add_user(self) -> None:
        def named(name: str | None) -> None:
            if not name:
                return

            def with_password(password: str | None) -> None:
                if password:
                    self._admin_then_refresh(
                        "Creating the account", "user-create", "--username", name,
                        "--password-stdin", password=password,
                    )  # fmt: skip

            self.push_screen(PasswordScreen(f"Password of {name}"), with_password)

        self.push_screen(TextScreen("Name of the new account", placeholder="ana"), named)

    def set_password(self) -> None:
        user = self.selected_user()
        if user is None:
            return

        def chosen(password: str | None) -> None:
            if password:
                self._admin_then_refresh(
                    "Changing the password", "user-password", "--username", user["username"],
                    "--password-stdin", password=password,
                )  # fmt: skip

        self.push_screen(
            PasswordScreen(f"New password of {user['username']} (signs its devices out)"), chosen
        )

    def set_quota(self) -> None:
        user = self.selected_user()
        if user is None:
            return
        current = "none" if user["quota_bytes"] is None else f"{user['quota_bytes'] / GIB:g}"

        def chosen(value: str | None) -> None:
            if value is not None:
                self._admin_then_refresh(
                    "Changing the quota", "user-set", "--username", user["username"],
                    "--quota-gb", value.strip() or "none",
                )  # fmt: skip

        self.push_screen(TextScreen("Quota in GB, or none", current), chosen)

    def toggle_disabled(self) -> None:
        user = self.selected_user()
        if user is not None:
            self._admin_then_refresh(
                "Changing the account", "user-set", "--username", user["username"],
                "--disabled", "no" if user["disabled"] else "yes",
            )  # fmt: skip

    def toggle_admin(self) -> None:
        user = self.selected_user()
        if user is not None:
            self._admin_then_refresh(
                "Changing the account", "user-set", "--username", user["username"],
                "--admin", "no" if user["is_admin"] else "yes",
            )  # fmt: skip

    def delete_user(self) -> None:
        user = self.selected_user()
        if user is None:
            return
        name = user["username"]

        def typed(value: str | None) -> None:
            if value is None:
                return
            self._admin_then_refresh(
                "Deleting the account", "user-delete", "--username", name, "--confirm", value
            )

        self.push_screen(
            TextScreen(f"Delete {name}? Its music folder is kept. Type {name} to confirm."), typed
        )

    # -- devices ------------------------------------------------------------------------
    def _fill_devices(self) -> None:
        self._sync_rows(
            "device-table",
            [
                (
                    device["device_id"],
                    (
                        device["username"],
                        device["name"],
                        device["kind"],
                        (device["last_seen_utc"] or "never")[:16].replace("T", " "),
                        "yes" if device["active"] else "signed out",
                    ),
                )
                for device in self.devices
            ],
        )

    def revoke_device(self) -> None:
        table = self.query_one("#device-table", DataTable)
        if not self.devices or not 0 <= table.cursor_row < len(self.devices):
            self.say("Choose a device in the list first.")
            return
        device = self.devices[table.cursor_row]

        def answer(yes: bool | None) -> None:
            if yes:
                self._admin_then_refresh(
                    "Signing the device out", "device-revoke", "--device-id", device["device_id"]
                )

        self.push_screen(
            ConfirmScreen(
                f"Sign out {device['name']} of {device['username']}? It can sign in again with "
                "the account's password.",
                "Sign out",
                danger=True,
            ),
            answer,
        )

    # -- libraries ----------------------------------------------------------------------
    def adopt_root(self) -> None:
        env = EnvFile.read(self.where.env_file).values()
        owner = env.get("ADMIN_USER", "")

        def folder(path: str | None) -> None:
            if not path:
                return
            name = Path(path.rstrip("/")).name or "music"
            self._background(
                "Adopting the folder (the first scan can take a while)",
                lambda: self.docker.server_command(
                    "adopt-root", "--user", owner, "--path", path, "--name", name
                ),
                lambda text: (self.say(text or "Adopted."), self.action_refresh()),
            )

        self.push_screen(
            TextScreen(
                f"Folder to adopt, as the container sees it (inside /music/{owner})",
                f"/music/{owner}",
            ),
            folder,
        )

    def scan_all(self) -> None:
        owners = sorted({user["username"] for user in self.users})

        def task() -> str:
            return "\n".join(
                self.docker.server_command("scan", "--user", owner) for owner in owners
            )

        self._background(
            "Scanning", task, lambda text: (self.say(text or "Scanned."), self.action_refresh())
        )


def _json(value: Any) -> str:
    return json.dumps(value)


class SetupScreen(Screen[bool]):
    """The first run: the settings that matter, the admin password, then build and start.

    It has the look of the main screen: a breadcrumb, a `first run` panel of fields, an `install`
    panel with the steps, and a hint line. ctrl+s installs; the screen closes when it is done.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Quit"),
        Binding("ctrl+s", "go", "Install"),
    ]
    FIRST = ("ADMIN_USER", "MUSIC_DIR", "DATA_DIR", "PORT", "BIND_ADDRESS")

    def __init__(self, where: Layout, compose: Compose) -> None:
        super().__init__()
        self.where = where
        self.docker = compose
        self._busy = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="head"):
            yield Static("[b #C6FF1A]mtee remote[/][#6B6B73] / [/][b]setup[/]", id="setup-crumb")
        with Vertical(id="first-run", classes="panel") as panel:
            panel.border_title = "first run"
            with VerticalScroll():
                yield Static(
                    "The settings below go to "
                    f"{self.where.env_file}. Everything can be changed later in Settings.",
                    classes="help",
                )
                for key in self.FIRST:
                    field = FIELD_BY_KEY[key]
                    with Vertical(classes="field"):
                        yield Label(field.label)
                        default = str(self.where.default_data_dir) if key == "DATA_DIR" else ""
                        yield Input(default or field.default(), id=f"setup-{key}")
                        yield Static(field.help, classes="help")
                        yield Static("", id=f"setup-problem-{key}", classes="problem")
                        warning = field.warning(field.default()) or ""
                        yield Static(warning, classes="warning", id=f"setup-warning-{key}")
                yield Label("Password of the admin account")
                yield Input(password=True, id="setup-password", placeholder="8 characters or more")
                yield Input(password=True, id="setup-password-again", placeholder="The same again")
                yield Static("", id="setup-problem-password", classes="problem")
        with Vertical(id="install", classes="panel") as panel:
            panel.border_title = "install"
            yield RichLog(id="setup-log", wrap=True)
        yield Static("enter next field   ctrl+s install   esc quit", id="setup-hints")

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_go(self) -> None:
        self.go()

    @on(Input.Submitted)
    def _next_field(self) -> None:
        self.focus_next(Input)

    @on(Input.Changed)
    def _changed(self, event: Input.Changed) -> None:
        key = (event.input.id or "").removeprefix("setup-")
        if key in self.FIRST:
            warning = FIELD_BY_KEY[key].warning(event.value) or ""
            show(self.query_one(f"#setup-warning-{key}", Static), warning)

    def values(self) -> dict[str, str]:
        found = {f.key: f.default() for f in FIELDS}
        for key in self.FIRST:
            found[key] = self.query_one(f"#setup-{key}", Input).value.strip()
        return found

    def go(self) -> None:
        if self._busy:
            return
        values = self.values()
        found = {key: text for key, text in problems(values).items() if key in self.FIRST}
        data_dir = values["DATA_DIR"]
        if "DATA_DIR" not in found:
            try:
                Path(data_dir).expanduser().mkdir(parents=True, exist_ok=True)
            except OSError as error:
                found["DATA_DIR"] = f"Cannot create this folder: {error.strerror}."
        for key in self.FIRST:
            show(self.query_one(f"#setup-problem-{key}", Static), found.get(key, ""))
        password = self.query_one("#setup-password", Input).value
        problem = check_password(password, self.query_one("#setup-password-again", Input).value)
        show(self.query_one("#setup-problem-password", Static), problem)
        if found or problem:
            return
        missing = docker_available()
        if missing:
            show(self.query_one("#setup-problem-password", Static), missing)
            return
        self._busy = True
        self.install(values, password)

    @work(thread=True, name="install")
    def install(self, values: dict[str, str], password: str) -> bool:
        """Write the settings, build, start, create the admin, adopt the music; True when done.

        The screen closes when the worker has finished (``on_worker_state_changed``): closing it
        from inside the worker would cancel the worker.
        """
        log = self.query_one("#setup-log", RichLog)

        def say(text: str) -> None:
            self.app.call_from_thread(log.write, text)

        try:
            env = EnvFile.read(self.where.env_file) if self.where.configured else EnvFile()
            for key, value in values.items():
                env.set(key, value)
            env.write(self.where.env_file)
            say(f"Settings written to {self.where.env_file}.")
            say("Building the image (a few minutes the first time)…")
            self.docker.build()
            say("Starting the server…")
            self.docker.up()
            if not self._wait_healthy(values):
                say("The server did not answer in time. See the logs: docker compose logs.")
                self.app.call_from_thread(self._enable)
                return False
            user = values["ADMIN_USER"]
            try:
                self.docker.admin(
                    "user-create", "--username", user, "--admin", "--password-stdin",
                    password=password,
                )  # fmt: skip
                say(f"Admin account {user} created.")
            except ComposeError as error:
                if "already" not in str(error).lower():
                    raise
                say(f"The account {user} exists already; it is kept as it is.")
            say("Adopting your music folder (the first scan can take a while)…")
            try:
                say(self.docker.server_command(
                    "adopt-root", "--user", user, "--path", f"/music/{user}", "--name", "music"
                ))  # fmt: skip
            except ComposeError as error:
                if "already" not in str(error).lower():
                    raise
                say("This folder is a library already; it is kept as it is.")
            say("Done. The tracks are hashed in the background; see Status.")
        except (ComposeError, OSError) as error:
            say(f"Stopped: {error}")
            self.app.call_from_thread(self._enable)
            return False
        return True

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if (
            event.worker.name == "install"
            and event.state == WorkerState.SUCCESS
            and event.worker.result is True
        ):
            self.dismiss(True)

    def _wait_healthy(self, values: dict[str, str]) -> bool:
        deadline = time.monotonic() + HEALTH_WAIT_S
        while time.monotonic() < deadline:
            if health(values["BIND_ADDRESS"], values["PORT"])[0]:
                return True
            time.sleep(1)
        return False

    def _enable(self) -> None:
        self._busy = False
