"""The sync direction (plan 141): both ways, or only from the server to this computer.

``download_only`` links the downloads and pulls, but nothing is queued and nothing is sent. It lives
here, not in ``engine``, because ``first_match`` (which ``engine`` imports) also reads it.
"""

from __future__ import annotations

from mtee.plugins.api import PluginContext

DIRECTION_KEY = "sync_direction"
BOTH = "both"
DOWNLOAD_ONLY = "download_only"
DIRECTIONS = (BOTH, DOWNLOAD_ONLY)


def sync_direction(context: PluginContext) -> str:
    """Both ways unless the setting says exactly ``download_only``."""
    value = context.settings.get(DIRECTION_KEY, BOTH)
    return DOWNLOAD_ONLY if value == DOWNLOAD_ONLY else BOTH


def set_sync_direction(context: PluginContext, value: str) -> None:
    if value not in DIRECTIONS:
        raise ValueError('The sync direction must be "both" or "download_only".')
    context.settings.set(DIRECTION_KEY, value)
