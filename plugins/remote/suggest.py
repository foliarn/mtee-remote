"""Folder suggestions (plan 141): which server folder a watched folder probably syncs with.

No hashing. For each watched folder, up to ``sample_size`` of its tracks are compared with the
server rows (``remote_server_items``): a local ``a/b/x.flac`` and a server ``<prefix>/a/b/x.flac``
(same file name, case-insensitive) vote for ``(root_id, prefix)``. The best pair wins when it has
enough votes and a large enough share of the sample. Reads only; runs on any thread.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import PurePosixPath

from mtee.plugins.api import PluginContext

from .first_match import _relative_to  # pyright: ignore[reportPrivateUsage]
from .store import RemoteStore


@dataclass(frozen=True)
class Suggestion:
    """A watched folder and the server folder it probably matches, with the evidence."""

    local_root: str
    local_name: str
    root_id: str
    server_subpath: str
    votes: int
    sample: int
    share: float


def suggest_mappings(
    context: PluginContext,
    store: RemoteStore,
    *,
    sample_size: int = 500,
    min_votes: int = 10,
    min_share: float = 0.2,
) -> list[Suggestion]:
    """One suggestion per watched folder that has a clear match, the strongest first."""
    by_name = _server_index(store)
    if not by_name:
        return []
    library_tracks = context.library.tracks(context.library.track_ids())
    suggestions: list[Suggestion] = []
    for root in context.library.roots():
        folder = str(root.path)
        relatives = sorted(
            relative
            for relative in (_relative_to(track.path, root.path) for track in library_tracks)
            if relative is not None
        )[:sample_size]
        sample = len(relatives)
        if sample == 0:
            continue
        votes = _votes(relatives, by_name)
        if not votes:
            continue
        # Most votes first; then the shorter prefix, then the root identifier, so a tie is stable.
        (root_id, prefix), count = min(
            votes.items(), key=lambda item: (-item[1], len(item[0][1]), item[0][0])
        )
        share = count / sample
        if count < min_votes or share < min_share:
            continue
        suggestions.append(
            Suggestion(
                local_root=folder,
                local_name=PurePosixPath(folder.replace("\\", "/")).name,
                root_id=root_id,
                server_subpath=prefix,
                votes=count,
                sample=sample,
                share=share,
            )
        )
    return sorted(suggestions, key=lambda item: item.share, reverse=True)


def strong(suggestions: list[Suggestion], threshold: float = 0.5) -> list[Suggestion]:
    """The suggestions whose share reaches ``threshold``."""
    return [suggestion for suggestion in suggestions if suggestion.share >= threshold]


def _server_index(store: RemoteStore) -> dict[str, list[tuple[str, str]]]:
    """The server rows by lower-cased file name: ``(root_id, relative_path)`` of each."""
    index: dict[str, list[tuple[str, str]]] = {}
    rows = store.connection().execute("SELECT root_id, relative_path FROM remote_server_items")
    for row in rows.fetchall():
        relative = str(row["relative_path"])
        name = PurePosixPath(relative).name.lower()
        index.setdefault(name, []).append((str(row["root_id"]), relative))
    return index


def _votes(
    relatives: list[str], by_name: dict[str, list[tuple[str, str]]]
) -> Counter[tuple[str, str]]:
    """The votes of the sample: one per local track and ``(root_id, prefix)`` pair."""
    votes: Counter[tuple[str, str]] = Counter()
    for local in relatives:
        name = PurePosixPath(local).name.lower()
        wanted = local.lower()
        pairs: set[tuple[str, str]] = set()
        for root_id, server in by_name.get(name, []):
            prefix = _prefix_of(server, local, wanted)
            if prefix is not None:
                pairs.add((root_id, prefix))
        votes.update(pairs)
    return votes


def _prefix_of(server: str, local: str, wanted: str) -> str | None:
    """The server's folder before ``local``, when ``server`` ends with it (any case), else None."""
    if server.lower() == wanted:
        return ""
    tail = len(local)
    # The server path is "<prefix>/<local>": the separator sits just before the local part.
    if len(server) > tail and server[-tail - 1] == "/" and server[-tail:].lower() == wanted:
        return server[: len(server) - tail - 1].rstrip("/")
    return None
