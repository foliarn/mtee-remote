"""`mtee-remote-admin`: the terminal interface, or a one-line status for scripts."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import __version__
from .compose import Compose, ComposeError, health
from .envfile import EnvFile
from .paths import layout
from .updater import UpdateError, install_archive

INSTALL = "see Install in server/README.md of the mtee-remote repository (archive + install.sh)"
HEALTH_WAIT_S = 90
HEALTH_STEP_S = 2


def print_status() -> int:
    """The state of the container and of `/health`, without the interface (for scripts)."""
    where = layout()
    if not where.installed:
        print(f"Not installed: no source in {where.source}. Run the install script.")
        return 1
    if not where.configured:
        print(f"Not set up: no {where.env_file}. Run mtee-remote-admin.")
        return 1
    values = EnvFile.read(where.env_file).values()
    try:
        state = Compose(where).state()
    except ComposeError as error:
        print(f"Docker: {error}")
        return 1
    reached, version = health(values.get("BIND_ADDRESS", ""), values.get("PORT", "8080"))
    answer = f"answers (version {version})" if reached else "does not answer"
    print(
        f"Container {state}; {values.get('BIND_ADDRESS', '127.0.0.1')}:"
        f"{values.get('PORT', '8080')} {answer}."
    )
    return 0 if state == "running" and reached else 1


def update_from(archive: Path) -> int:
    """`--update-from`: the same update as the interface's Update key, from a local archive.

    The archive replaces the source through `install_archive` (the code path of the Update key,
    which then rebuilds and restarts the same way). Then it waits for `/health`, and prints one
    line. Nothing is downloaded.
    """
    where = layout()
    if not archive.is_file():
        print(f"No archive {archive}.", file=sys.stderr)
        return 1
    if not where.configured:
        print(f"Not set up: no {where.env_file}. Run mtee-remote-admin first.", file=sys.stderr)
        return 1
    values = EnvFile.read(where.env_file).values()
    host, port = values.get("BIND_ADDRESS", ""), values.get("PORT", "8080")
    compose = Compose(where)
    try:
        install_archive(where, archive)
        compose.build()
        compose.up()
    except (UpdateError, ComposeError, OSError) as error:
        print(f"Update failed: {error}", file=sys.stderr)
        return 1
    waited = 0
    reached, version = health(host, port)
    while not reached and waited < HEALTH_WAIT_S:
        time.sleep(HEALTH_STEP_S)
        waited += HEALTH_STEP_S
        reached, version = health(host, port)
    if not reached:
        print(
            f"Update failed: the server does not answer on {host or '127.0.0.1'}:{port} "
            f"after {HEALTH_WAIT_S} s.",
            file=sys.stderr,
        )
        return 1
    print(f"Updated from {archive.name}: answers (version {version}) on port {port}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mtee-remote-admin", description="Set up and run a MTEE Remote server."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--status", action="store_true", help="print the state and exit")
    parser.add_argument(
        "--update-from",
        metavar="ARCHIVE",
        type=Path,
        help="update the server from a local source archive (.tar.gz), then wait for /health",
    )
    args = parser.parse_args(argv)
    if args.status:
        return print_status()
    if args.update_from is not None:
        return update_from(args.update_from)
    where = layout()
    if not where.installed:
        print(
            f"No server source in {where.source}. Run the install script first:\n  {INSTALL}",
            file=sys.stderr,
        )
        return 1
    from .app import AdminApp  # Textual is imported only for the interface

    AdminApp(where).run()
    return 0
