# mtee-remote-admin

A terminal interface to install, set up and run a [MTEE Remote](../README.md) server on a Linux
host with Docker.

## Install

On the server host (Linux, Docker Engine with the Compose plugin):

    tar -xzf mtee-remote-<commit>.tar.gz && MTEE_REMOTE_TARBALL=mtee-remote-<commit>.tar.gz sh mtee-remote/server/install.sh

(or `curl -fsSL https://raw.githubusercontent.com/foliarn/mtee-remote/v0.1.0/server/install.sh |
MTEE_REMOTE_REF=v0.1.0 sh` to install a release from GitHub)

The script:

1. checks that `docker compose` works;
2. installs [uv](https://docs.astral.sh/uv/) in `~/.local/bin` if it is missing;
3. downloads the server source into `~/.local/share/mtee-remote/source`;
4. installs this program with `uv tool install`, as `~/.local/bin/mtee-remote-admin`;
5. starts it when the terminal allows.

It never asks for root, and it never writes outside your home folder. Run it again to install a
newer version of this program; the server source is replaced the same way as **Update** does.

Options, as environment variables in front of `sh`:

| Variable | Default | What it changes |
| --- | --- | --- |
| `MTEE_REMOTE_REPO` | `foliarn/mtee-remote` | The GitHub repository of the source. |
| `MTEE_REMOTE_REF` | `main` | The branch or tag to install. |
| `MTEE_REMOTE_HOME` | `~/.local/share/mtee-remote` | Where the source and the data go. |
| `MTEE_REMOTE_CONFIG` | `~/.config/mtee-remote` | Where the settings go. |
| `MTEE_REMOTE_TARBALL` | | A local `.tar.gz` of the source, instead of the download. |
| `MTEE_REMOTE_NO_START` | | Set to 1 not to start the interface at the end. |

For example: `MTEE_REMOTE_TARBALL=<archive> MTEE_REMOTE_NO_START=1 sh install.sh`.

## Use

    mtee-remote-admin            # the interface
    mtee-remote-admin --status   # one line, exit code 0 when the server runs and answers

The first run asks for the admin account, the music folder, the data folder, the port and the
address to listen on, and the admin password. It then builds the image, starts the server, creates
the admin account and adopts the music folder as its library.

The left column lists the sections: status, libraries, users, devices, streaming, settings and
logs. The arrow keys open a section as the highlight moves on it; Enter (or a click) opens it again
and reads its data. The panels of the section fill the right side, and the hint line at the bottom
lists the keys of the focused panel. Tab moves between the panels.

The container state and `/health` are read every few seconds; the server's data is read on F5,
when a section opens, and every minute. A read never overlaps another read of the same kind.

- **Status**: a dashboard: the container, whether `/health` answers, the counts, hashing, the disk
  use of the music and data folders, and a live log of the container.
- **Libraries**: the roots of every account. `a` adopts a folder of the music volume, `n` scans
  every library again. Below them, the server trash: `Trash: N files · X GB · auto-empty after D
  days`. `t` empties the trash for good after a confirmation (it cannot be undone). Enter on the
  `Trash auto-empty (days)` row sets the days a trashed file is kept, from 0 (never) to 3650; the
  server empties older entries once a day. The default is 30 days.
- **Users**: `a` add (a name, then a password), `p` password (signs the devices out), `o` quota,
  `d` disable or enable, `m` admin on or off, `del` delete (the music folder is kept). The last
  active administrator cannot be removed.
- **Devices**: every device of every account; `del` signs the selected one out.
- **Streaming** and **Settings**: one row per value. Enter opens the value in a dialog, with its
  help; a value that would be refused keeps the dialog open with the reason, and a home-network
  address shows the plain-HTTP warning there too. The edited row shows the new value and a `•`
  until you save: `ctrl+s` saves the pending edits (settings ask to restart, or to rebuild for the
  files owner `UID`/`GID`); `esc` asks to discard them.
- **Logs**: the live container log, full height. `f` pauses or follows it, `l` reads the last 200
  lines again.

Keys that act on a section (`a`, `p`, `o`, `d`, `m`, `del`, `n`, `t`, `f`, `l`, `ctrl+s`, `esc`) work only
while the table of that section has the focus. Everywhere: `s` start, `x` stop, `r` restart, `u`
update, `F5` read again, `q` quit.

## Where things are

- `~/.config/mtee-remote/server.env`: the settings, the `.env` that Docker Compose reads (mode 600).
- `~/.config/mtee-remote/admin.json`: the repository and branch the source comes from.
- `~/.local/share/mtee-remote/source/`: the server source; `source.previous/` is the one before the
  last update.
- `~/.local/share/mtee-remote/data/`: the default data folder (database, backups, uploads).

Compose runs as project `mtee-remote`:

    docker compose -p mtee-remote -f ~/.local/share/mtee-remote/source/server/compose.yaml \
      --env-file ~/.config/mtee-remote/server.env logs -f

## How it talks to the server

Through `docker compose exec -T server mtee-remote admin <command>`, which answers in JSON and
opens the server database directly: it works while the HTTP side is down, and no admin password
or token is kept on the host. A password goes to the command on stdin, never on its command line.

## Development

    uv sync
    uv run pytest
    uv run ruff check .
    uv run ruff format --check .
    uv run pyright

## Licence

AGPL-3.0-or-later, as the server. Textual is MIT.
