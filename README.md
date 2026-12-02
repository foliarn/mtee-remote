# MTEE Remote

MTEE Remote is the optional, self-hosted server for [MTEE](https://github.com/foliarn/mtee), a
local music player and library manager, and the MTEE plugin that connects a desktop to it. MTEE
works without it.

## Install

- **Plugin:** in MTEE 0.3.1 or later, open Plugins, find MTEE Remote in the marketplace list and
  install it. The `.mteeplugin` file is also attached to each
  [release](https://github.com/foliarn/mtee-remote/releases).
- **Server:** on a Linux host with Docker, see [server/README.md](server/README.md). In short:

      curl -fsSL https://raw.githubusercontent.com/foliarn/mtee-remote/v0.1.0/server/install.sh | MTEE_REMOTE_REF=v0.1.0 sh

The admin terminal program is usable but not finished: its next version comes with the next
release.

## What it holds

| Folder | What it is | Licence |
| --- | --- | --- |
| `plugins/remote/` | The MTEE Remote plugin for MTEE (desktop). | GPL-3.0-or-later ([LICENSE](LICENSE)) |
| `server/` | The MTEE Remote server, a Python project, with `server/admin/`, its terminal admin program (a second project). | AGPL-3.0-or-later ([server/LICENSE](server/LICENSE)) |
| `tests/` | The tests of the plugin (`tests/plugins/remote/`); they start the real server from `server/`. | GPL-3.0-or-later |

The server reuses MTEE's Qt-free modules (`mtee.domain`, `mtee.services`), so it depends on the
`mtee` package. The plugin runs inside MTEE and imports only MTEE's public plugin interface.

## Develop

Check out MTEE next to this repository, so that the two folders are siblings:

    Desktop/dev/
        MTEE/            github.com/foliarn/mtee (branch dev)
        mtee-remote/     this repository

Then, in this repository:

    uv sync                 # the plugin's tests, with mtee from ../MTEE (editable)
    cd server && uv sync    # the server, with mtee from ../../MTEE (editable)

To run MTEE from its sources with this plugin, pass its folder:

    cd ../MTEE
    uv run python -m mtee --data-dir .local/dev --plugin-dir <this repo>/plugins

Quality gates, from this repository:

    uv run ruff check .
    uv run ruff format --check .
    uv run pyright plugins/remote
    uv run pytest tests -q

The plugin tests need `uv` on `PATH` and start the server from `server/` (its virtual
environment must exist: `cd server && uv sync`). They use the pinned ffmpeg of the MTEE checkout
(`../MTEE/vendor/ffmpeg`) unless this repository has its own `vendor/` folder.

The server has its own checks, run in `server/` and in `server/admin/`:

    cd server && uv run pytest -q
    cd server/admin && uv run pytest -q -o addopts=""

Docker is needed only to run the server (see [server/README.md](server/README.md)). The image
installs `mtee` from GitHub at a pinned commit (`MTEE_REF` in `server/Dockerfile`), not from the
checkout next to this repository.

## Deploy

A server can also be updated from a development PC, with a local archive of one commit:

    pwsh -File scripts/deploy_server.ps1              # the commit HEAD (a clean working tree)
    pwsh -File scripts/deploy_server.ps1 -DryRun      # print the remote commands, send nothing

The script refuses a working tree with uncommitted changes unless `-Ref <commit>` is given. It
copies `git archive` of the commit to the server, backs up the database inside the container
(`-SkipBackup` to skip), reinstalls the admin program (`-SkipAdmin` to skip), runs
`mtee-remote-admin --update-from`, which rebuilds and restarts the server and waits for `/health`,
and records the commit in the admin program's `admin.json`. It stops at the first failing step and
names it. The host comes from `-Host user@address` or the `MTEE_REMOTE_DEPLOY_HOST` environment
variable. The first install is
in [server/README.md](server/README.md).

## Licences

- The plugin in `plugins/remote/` and its tests in `tests/` are under the GNU General Public
  License, version 3 or later. See [LICENSE](LICENSE).
- The server in `server/`, including `server/admin/`, is under the GNU Affero General Public
  License, version 3 or later. See [server/LICENSE](server/LICENSE).
- MTEE itself stays under the GPL-3.0-or-later.
