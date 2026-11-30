"""The account of MTEE Remote in the Profile, and the avatar that travels (plan 143 G).

One MTEE profile is one account. The display name travels already (a synced setting); this module
moves the avatar. The avatar is three-way synced with the sha256 both sides last agreed on, kept in
the plugin setting ``avatar_synced_sha256``:

- the local picture differs from it: it is sent (PUT) and the sha256 the server answers is kept;
- the server picture differs from it (a fetch reads the journal ``avatar`` entry, then GET): it is
  stored as the avatar and kept;
- both changed: the local picture wins, as the simpler rule.

A pass checks only the local side, so an unchanged avatar costs no request. Only PNG, JPEG and WebP
travel (the server keeps no other type), at most 5 MB. ``context.profile`` raises
``CapabilityUnavailableError`` when the core has no profile: then nothing happens.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable

from mtee.domain.jobs import JobCancelledError
from mtee.plugins.api import CapabilityUnavailableError, JobId, PluginContext

from .client import RemoteClient
from .connection import ConnectionManager
from .direction import DOWNLOAD_ONLY, sync_direction
from .first_match import sync_is_set_up
from .tasks import submit

AVATAR_SETTING = "avatar_synced_sha256"
MAX_AVATAR_BYTES = 5 * 1024 * 1024
_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
# One avatar sync at a time: a fetch and a pass never send or store the picture together.
_LOCK = threading.Lock()


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def content_type_of(data: bytes) -> str | None:
    """The content type of a picture the server keeps (PNG, JPEG, WebP), or None for another."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def state_word(state: str) -> str:
    """The one word the Profile section shows for the connection state."""
    if state == "connected":
        return "Connected"
    if state == "offline":
        return "Offline"
    if state == "connecting":
        return "Connecting"
    return "Not connected"


def sync_avatar(context: PluginContext, client: RemoteClient, *, check_server: bool) -> bool:
    """Run the three-way check of the avatar; return True when a picture was sent or stored.

    ``check_server`` asks the server (one GET, or none when it confirms the known picture); a pass
    passes False and so makes no request when the local picture is unchanged. Job thread only.
    """
    with _LOCK:
        local = context.profile.avatar()
        synced = context.settings.get(AVATAR_SETTING, "") or ""
        if local is not None and sha256_of(local) != synced and _can_send(context, local):
            sent = client.put_avatar(local, content_type_of(local) or "")
            context.settings.set(AVATAR_SETTING, sent)
            return True
        if not check_server:
            return False
        remote = client.avatar(known_sha256=synced)
        if remote is None or remote.sha256 == synced:
            return False
        extension = _EXTENSIONS.get(remote.content_type)
        if extension is None:
            return False
        context.profile.set_avatar(remote.data, extension)
        context.settings.set(AVATAR_SETTING, remote.sha256)
        return True


def _can_send(context: PluginContext, local: bytes) -> bool:
    if sync_direction(context) == DOWNLOAD_ONLY:
        return False  # this computer's changes are not sent (plan 141)
    return content_type_of(local) is not None and len(local) <= MAX_AVATAR_BYTES


def _sync_guarded(context: PluginContext, client: RemoteClient, *, check_server: bool) -> bool:
    """``sync_avatar`` for the jobs: a failure is logged and the other parts still run."""
    try:
        return sync_avatar(context, client, check_server=check_server)
    except JobCancelledError:
        raise
    except CapabilityUnavailableError:
        return False
    except Exception as error:
        context.log.warning("The avatar was not synced: %s", error)
        return False


def pull_avatar(context: PluginContext, client: RemoteClient) -> None:
    """The avatar part of a fetch: called by ``fetch_once`` when the journal reported ``avatar``."""
    _sync_guarded(context, client, check_server=True)


def watch_profile(
    context: PluginContext, on_change: Callable[[], None]
) -> Callable[[], None] | None:
    """Call ``on_change`` after the avatar or the name changed; None without a profile."""
    try:
        return context.profile.subscribe(on_change)
    except CapabilityUnavailableError:
        return None


class AvatarSync:
    """Runs the local check of the avatar in a hidden job, one at a time (GUI thread).

    A pass (``engine.changed``) asks for it; a request that comes while one runs makes one more
    check after it. Nothing runs unless the connection is up and the sync is set up.
    """

    def __init__(self, context: PluginContext, connection: ConnectionManager) -> None:
        self._context = context
        self._connection = connection
        self._busy = False
        self._again = False
        self._closed = False
        self._job: JobId | None = None

    def request(self) -> None:
        if self._closed or self._connection.state != "connected":
            return
        if not sync_is_set_up(self._context):
            return
        if self._busy:
            self._again = True
            return
        client = self._connection.client()
        if client is None:
            return
        self._busy = True
        context = self._context
        self._job = submit(
            context,
            "Syncing the avatar",
            lambda _job: _sync_guarded(context, client, check_server=False),
            self._on_done,
            visible=False,
        )

    def shutdown(self) -> None:
        self._closed = True
        if self._job is not None:
            self._context.jobs.cancel(self._job)
            self._job = None

    def _on_done(self, _result: bool | None, _error: BaseException | None) -> None:
        self._busy = False
        self._job = None
        if self._again and not self._closed:
            self._again = False
            self.request()
