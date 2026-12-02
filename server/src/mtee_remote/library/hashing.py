"""Hashes and tags of one file, computed outside any database transaction."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import subprocess
from pathlib import Path

from mtee_remote import tools
from mtee_remote.library.mpeg_audio import MpegAudioError, mpeg_audio_hash

log = logging.getLogger(__name__)

_CHUNK = 1024 * 1024
_FFMPEG_TIMEOUT_S = 600
_FFPROBE_TIMEOUT_S = 60
_STREAMHASH = re.compile(r"SHA256=([0-9A-Fa-f]{64})")


def file_sha256(path: Path) -> str:
    """Return the SHA-256 (lowercase hex) of the whole file, read in 1 MiB chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def audio_hash(path: Path) -> str | None:
    """Return the SHA-256 of the audio only (tags and cover art excluded), or None.

    An MP3 (extension `.mp3`, or a file that starts as a layer III stream) is hashed in Python
    from its MPEG frames (`mpeg_audio`): ffmpeg's copied stream of an MP3 also carries appended
    tag bytes. Every other format, and an MP3 with no findable frame or a free-format stream,
    uses ffmpeg's `streamhash` on the copied stream (study 124.1). The value stays the same when
    tags or cover art change. Any failure (no ffmpeg, unreadable or non-audio file, timeout)
    gives None; the file SHA-256 is then the only matching key.
    """
    try:
        return mpeg_audio_hash(path, anywhere=path.suffix.lower() == ".mp3")
    except (MpegAudioError, OSError):
        pass
    try:
        command = [
            tools.ffmpeg_path(),
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:a",
            "-c",
            "copy",
            "-f",
            "streamhash",
            "-hash",
            "sha256",
            "-",
        ]
        result = subprocess.run(
            command,
            capture_output=True,
            timeout=_FFMPEG_TIMEOUT_S,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, RuntimeError, subprocess.SubprocessError):
        log.warning("The audio hash could not be computed.", exc_info=True)
        return None
    if result.returncode != 0:
        return None
    lines = result.stdout.decode("ascii", errors="replace").splitlines()
    if not lines:
        return None
    found = _STREAMHASH.search(lines[0])
    return found.group(1).lower() if found else None


def probe_duration_us(path: Path) -> int | None:
    """Return the container duration of `path` in microseconds, as ffprobe reads it, or None.

    Used when MTEE's tag reader gives no duration. Any failure (no ffprobe, unreadable file,
    timeout, no duration) gives None.
    """
    try:
        command = [
            tools.ffprobe_path(),
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ]
        result = subprocess.run(
            command,
            capture_output=True,
            timeout=_FFPROBE_TIMEOUT_S,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, RuntimeError, subprocess.SubprocessError):
        log.warning("The duration could not be probed.", exc_info=True)
        return None
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout)
    except ValueError:
        return None
    format_info = data.get("format") if isinstance(data, dict) else None
    raw = format_info.get("duration") if isinstance(format_info, dict) else None
    if not isinstance(raw, (str, int, float)):
        return None
    try:
        seconds = float(raw)
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return round(seconds * 1_000_000)


def read_metadata(path: Path) -> tuple[str | None, int | None]:
    """Return `(metadata_json, duration_us)` read with MTEE's metadata reader.

    The JSON is the snapshot's dictionary with sorted keys. A file Mutagen cannot read still
    gives a snapshot (with `"status": "unreadable"`). When the tag reader gives no duration,
    ffprobe is asked and its value is stored in `technical.duration_us` too. Any exception
    gives `(None, None)`.
    """
    try:
        from mtee.services.metadata_reader import MetadataReader

        data = MetadataReader().read(path).to_dict()
        technical = data["technical"]
        if technical.get("duration_us") is None and path.is_file():
            probed = probe_duration_us(path)
            if probed is not None:
                technical["duration_us"] = probed
        text = json.dumps(data, ensure_ascii=False, sort_keys=True)
        return text, technical.get("duration_us")
    except Exception:
        log.warning("The tags could not be read.", exc_info=True)
        return None, None
