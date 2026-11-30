"""The "Analyse on the server" action of a server song (plan 144, W2a).

The server analyses the songs no device analysed, in the background. The action puts the selected
songs first in the server's queue; the results come back as track data, which the devices pull.
"""

from __future__ import annotations

from collections.abc import Sequence

from mtee.plugins.api import JobContext

from .client import ApiError, RemoteClient

ANALYSE_ACTION = "analyse_on_server"
ANALYSE_LABEL = "Analyse on the server"
ANALYSE_JOB_LABEL = "Analysing on MTEE Remote"


def request_analysis(client: RemoteClient, job: JobContext, item_ids: Sequence[str]) -> str:
    """Queue each item on the server, first in its analysis queue; return the sentence of the job.

    A song the server refuses (an unknown item, or the analysis switched off there) is counted, and
    the others are still queued. A network failure stops the job with its readable error.
    """
    queued = 0
    refused: list[str] = []
    for item_id in item_ids:
        job.raise_if_cancelled()
        try:
            client.analyse_item(item_id)
        except ApiError as error:
            refused.append(error.message)
            continue
        queued += 1
    noun = "song" if queued == 1 else "songs"
    if not refused:
        return f"{queued} {noun} queued for analysis on the server."
    reason = refused[0]
    return f"{queued} {noun} queued; {len(refused)} refused by the server: {reason}"
