# MTEE Remote

MTEE Remote is the optional, self-hosted server for [MTEE](https://github.com/foliarn/mtee). It keeps a copy of
each user's music library and change journal, and lets several MTEE desktops (and later a phone
app) sync with it. MTEE works without it.

This folder is a separate Python project with its own `pyproject.toml`, `uv.lock` and licence.
It reuses MTEE's Qt-free modules (`mtee.domain.metadata`, `mtee.services.metadata_reader`) and
never imports PySide6.

**Status:** the server runs in Docker (plan 124). This README covers installing and running it.

## Licence

MTEE Remote is licensed under the GNU Affero General Public License version 3 or later
(`AGPL-3.0-or-later`); see [LICENSE](LICENSE). The MTEE desktop application stays under
`GPL-3.0-or-later`.

## Requirements

- Docker with Compose v2 (`docker compose version` must work).
- A Linux host.
- A Linux user that owns the music files. The container runs as that user's ids, so it can
  read and write the library.

## Quick install with the admin program

On the server host (Linux, Docker Engine with the Compose plugin), as a normal user that may use
Docker, install a release (here v0.1.0):

    curl -fsSL https://raw.githubusercontent.com/foliarn/mtee-remote/v0.1.0/server/install.sh | MTEE_REMOTE_REF=v0.1.0 sh

To install a commit that is not on GitHub, use an archive of it, made on your PC and copied to
the server.

On your PC, in the repository root, make the archive of the commit (here `HEAD`, or the commit you
want), and copy it to the server, for example with `scp`:

    git archive --format=tar.gz --prefix=mtee-remote/ -o mtee-remote.tar.gz <commit>

On the server, unpack it and run the install script from it, with the archive and the commit
(`MTEE_REMOTE_REF` is the name the admin program shows as the source it came from):

    tar -xzf mtee-remote.tar.gz
    MTEE_REMOTE_TARBALL="$HOME/mtee-remote.tar.gz" MTEE_REMOTE_REF=<commit> sh mtee-remote/server/install.sh

Later updates are made from your PC, with `scripts/deploy_server.ps1` (see the
[Deploy section](../README.md#deploy) of the root README). The admin program's Update key says so
too when the server was installed from an archive.

The script installs the server source and `mtee-remote-admin`, a terminal program that asks the
settings, builds and starts the server, creates the admin account and adopts the music folder.
It then shows the state of the server and lets you change the settings, the accounts, the
devices, the libraries and the streaming settings, read the logs, and update the server. See
[admin/README.md](admin/README.md). The steps below do the same by hand.

## Install

1. Clone the repository on the server and go to the server folder:

       cd mtee-remote/server

2. Copy the example settings and fill them in:

       cp .env.example .env

3. Find the ids of the user that owns the music files. Put them in `UID` and `GID` in `.env`:

       id -u
       id -g

4. Create the data folder (`DATA_DIR`, `./data` by default). Docker does not create it with the
   right owner for you. Make sure the user with `UID` and `GID` owns it. If it is missing or not
   writable, the server does not start.

5. Build the image and start the server:

       docker compose build
       docker compose up -d

6. Check that the server answers:

       curl http://127.0.0.1:8080/health

   The answer is a short JSON status. The port is `PORT` from `.env`.

Build again after you change `UID` or `GID`, because they are set when the image is built.

## Create the admin

Run this once. It asks for a password:

    docker compose exec server mtee-remote create-admin --username NAME

`NAME` is the MTEE account name. Use the same name as `ADMIN_USER` in `.env`, so that the
library path below matches.

## Adopt the existing music folder

Adoption makes the existing folder a library of the server. The server scans the folder and
computes hashes. It does not copy or change any file in it.

1. Before you adopt, save a SHA-256 list of the music folder. Keep the list outside the folder.
   `MUSIC_DIR` must be set in your shell to the same path as in `.env`:

       find "$MUSIC_DIR" -type f -print0 | sort -z | xargs -0 sha256sum > ~/music-before.sha256

2. Adopt the folder as the library `music`:

       docker compose exec server mtee-remote adopt-root --user NAME --path /music/NAME --name music

   `NAME` is the same as in the admin step. The path is the folder inside the container.

3. The hashes are computed in the background. To see the progress, call
   `GET /api/v1/library/status` with a device token. Only `/health` and the sign-in route
   answer without a token.

## Reverse proxy

Only the API and the health check may reach the server from the internet. Put a reverse proxy in
front of it, and let the proxy forward only these two paths. This is the Caddy example. It
assumes that Caddy runs in a container on the `proxy` network (see the commented block in
`compose.yaml`):

    remote.example.com {
        @remote path /api/* /health
        handle @remote {
            reverse_proxy mtee-remote:8080
        }
        handle {
            respond 404
        }
    }

Set `TRUSTED_PROXIES` in `.env` to the address that the proxy has when it connects to the
container. Otherwise the server uses the wrong client addresses.

**Warning:** never publish the container port directly to the internet. Never put MTEE Remote
behind a catch-all rule, such as one that forwards every path to the server. Any path the proxy
forwards that is not `/api/*` or `/health` is a path the server does not expect.

## Other commands

Run them with `docker compose exec server mtee-remote ...`:

- `create-user --username NAME [--admin] [--quota-gb N]` creates an account.
- `reset-password --username NAME` sets a new password for an account.
- `scan --user NAME [--root NAME]` scans a user's library again. Usually you do not need it: the server watches the library folders and rescans a root when files are added, moved or removed by hand (scp, mv). `MTEE_REMOTE_SCAN_INTERVAL` (seconds) adds a timed scan of every root.

### Folder watching

On Linux the server watches every folder of every library root (inotify, through the kernel; no extra package). When a root has been quiet for 5 seconds (at most 60 seconds after the first change) the server rescans that root. Unchanged files are skipped, so a rescan of a large root is cheap. Folders whose name starts with a dot, including the server's `.mtee-trash` and `.mtee-tmp`, are not watched.

- `MTEE_REMOTE_WATCH=0` (in `.env` as `WATCH=0`) turns the watcher off. It is on by default.
- Where inotify is not available (the server is not on Linux) or the kernel's watch limit is reached, the server logs one warning and rescans every root every 10 minutes instead.
- The limit is `fs.inotify.max_user_watches`. One watch is used per folder. If you hit it, raise it on the host, for example with `sysctl fs.inotify.max_user_watches=524288`; a large library needs about one watch per folder.
- A root whose folder is deleted and created again is watched again after a restart.
- The server does not rescan at start: a change made while it was stopped is found at the next change in that root, or by a scan on request (the Sync button, `scan`).

### Trash

The server empties its trash entries that were trashed more than 30 days ago. The check runs once a day, 60 seconds after start.
- `admin trash` prints the server trash as JSON: `entries`, `bytes`, `oldest_utc` and `auto_empty_days`.
- `admin empty-trash [--older-than DAYS]` permanently deletes the trash of every account, the entries trashed more than DAYS days ago (default 0: all). It prints `{"purged": n, "bytes": b}`. It cannot be undone.
- `admin set-trash-days N` sets how many days a trashed file is kept (0 to 3650; 0 means never). The default is 30.
- `admin reread-metadata [--all]` reads the tags and the duration again, from each item's current file, for the items whose stored tags are missing or unreadable (`--all`: every item). It does not change the file, its SHA-256 or its revision. Changed items get a `metadata` journal entry so the clients refresh them. It prints `{"checked": n, "updated": m, "still_unreadable": k}`. Run it once on a server whose items were tagged before the fix of plan 144.

## Streaming

The server streams an item at a level: `original`, `lossless`, `320` or `128`. Every response
supports HTTP Range. A file that already fits the level is sent as it is, and nothing is upscaled.

- `GET /api/v1/items/{id}/stream?level=&codecs=`: with the device token. `codecs` is the list of
  codecs the client takes (`flac`, `alac`, `aac`, `opus`, `mp3`); empty means `flac`, `aac`, `opus`.
  A FLAC or Opus transcode that is not cached yet is streamed while ffmpeg writes it (200, no
  Range, no Content-Length); the next request gets the complete file with Range. AAC is sent only
  once complete, because MP4 keeps its index at the end.
- `POST /api/v1/items/{id}/stream-url`: a signed path (`/api/v1/s/<token>`) for players that cannot
  send the token header. It lasts 6 hours by default (`ttl_seconds`, 60 to 86400). The token stops
  working when its device is revoked or its user is disabled. The secret is `DATA_DIR/stream-secret.bin`.
- `GET /api/v1/items/{id}/cover?size=s|m|l`: the album cover at 128, 512 or 1200 px.

The response headers `X-MTEE-Codec`, `X-MTEE-Sample-Rate`, `X-MTEE-Bit-Depth` and `X-MTEE-Bitrate`
give the delivered format (bitrate in bits per second).

Transcodes are kept in `DATA_DIR/cache/transcodes/` and covers in `DATA_DIR/cache/covers/`. The
cache is disposable: stop the server and delete `DATA_DIR/cache/`. The server never writes to the
music folder for streaming.

The server reads the streaming settings (`max_transcodes`, `cache_limit_gb`, `wav_to_flac`,
`lossless_cap`) when it starts. A changed setting applies after the next restart.

## Data and backups

Everything the server keeps in `DATA_DIR`:

- `mtee-remote.db`: the database.
- `db-backups/`: a copy of the database, made before each migration.
- `backups/`: database backups that you upload.
- `uploads/` and `trash/`: files the server is working on (`trash/` holds trashed backups).

Inside each music folder, two hidden folders belong to the server:

- `.mtee-tmp`: unfinished uploads.
- `.mtee-trash`: the server trash.

To back up, copy `DATA_DIR` and the music folder. Stop the server first, so that the database is
not copied while it is being written:

    docker compose stop

## Upgrade

From your PC, in the repository root:

    pwsh -File scripts/deploy_server.ps1

It backs up the database, updates the server and the admin program, and records the commit. The
database is copied before each migration too, in `db-backups/`.

## Development

Run these from this folder (`server/`):

    uv sync
    uv run pytest
    uv run ruff check .
    uv run ruff format --check .
    uv run pyright

The tests that create audio files need `ffmpeg`. If it is not on `PATH`, they use the one in the
repository's `vendor/ffmpeg/bin` (fetch it with `pwsh -File scripts/fetch_ffmpeg.ps1`, from the MTEE
checkout: that script is in the MTEE repository, not in this one), or the file named by
`MTEE_REMOTE_FFMPEG`.

To start a server by hand:

    MTEE_REMOTE_DATA=./.data MTEE_REMOTE_MUSIC=./.music uv run mtee-remote serve --port 8080
