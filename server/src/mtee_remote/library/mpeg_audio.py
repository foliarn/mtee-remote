"""The audio hash of an MP3 file: the SHA-256 of its MPEG audio frames, and nothing else.

ffmpeg's ``streamhash`` of a copied MP3 stream also covers bytes that are not audio (it logs
"Header missing" and passes them on): a tag block appended after the last frame, for instance.
Two copies of one song that only differ in their tags then get two hashes. This module hashes the
frames only, so ID3v2 (at the start, repeated, or appended), APE, Lyrics3, ID3v1 and any junk
between or after the frames never change the value.

The same file lives in the plugin (``plugins/remote/mpeg_audio.py``) and in the server
(``server/src/mtee_remote/library/mpeg_audio.py``): neither can import the other, so a test keeps
them identical and checks that they give the same value. Change both together.

The rule:

1. Skip the ID3v2 tags at the start (repeated ones too; the footer flag adds 10 bytes).
2. Find the first frame header that is confirmed: the next two headers, found by walking the
   frame length, are valid and have the same version, layer and sample rate. A header at the very
   end of the data needs no further header (a file of one or two frames is confirmed by its end).
3. Walk the frames by their computed length (MPEG 1, 2 and 2.5, layers I, II and III, with the
   padding bit) and hash the bytes of each complete frame.
4. On an invalid header, search forward for the next confirmed header and go on from there. The
   end of the data ends the walk; a frame cut by the end of the data is left out.

``MpegAudioError`` means "this module cannot give the hash, use ffmpeg": the data holds no MPEG
frame (a file that is not an MP3, or is cut very short), or the stream is free-format (bitrate
index 0, whose frame length cannot be computed). ``mpeg_audio_hash`` reads the file through a
memory map, never copying it.
"""

from __future__ import annotations

import hashlib
import mmap
from pathlib import Path
from typing import Any

# Bitrates in kbit/s by bitrate index (1..14), keyed by (MPEG 1 or 2, layer): MPEG 2 and 2.5
# share their rows, and their layers II and III share one.
_BITRATES = {
    (1, 1): (32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (1, 2): (32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (1, 3): (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (2, 1): (32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (2, 2): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_SAMPLE_RATES = {1: (44100, 48000, 32000), 2: (22050, 24000, 16000), 3: (11025, 12000, 8000)}
# The version bits: 00 is MPEG 2.5, 10 is MPEG 2, 11 is MPEG 1 (01 is reserved).
_VERSIONS = {0: 3, 2: 2, 3: 1}
_LAYERS = {1: 3, 2: 2, 3: 1}
_CONFIRM = 2
_CHUNK = 1024 * 1024
_ID3_HEADER = 10

_Header = tuple[int, int, int, int]  # (version, layer, sample rate, frame length)


class MpegAudioError(ValueError):
    """The MPEG frames of a file cannot be hashed here: the caller falls back to ffmpeg."""


def mpeg_audio_hash(path: Path, *, anywhere: bool) -> str:
    """Return the SHA-256 (lowercase hex) of the MPEG audio frames of ``path``.

    With ``anywhere`` the first frame is searched for after the ID3v2 tags (a file known to be an
    MP3). Without it the first frame must follow the ID3v2 tags directly and be layer III: a file
    of another extension is treated as an MP3 only when it clearly starts as one. Raises
    ``MpegAudioError`` when no frame is found or the stream is free-format, and ``OSError`` when
    the file cannot be read.
    """
    with open(path, "rb") as handle:
        try:
            data = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError:  # an empty file cannot be mapped
            raise MpegAudioError("The file is empty.") from None
        with data:
            return _hash_frames(data, anywhere=anywhere)


def _hash_frames(data: mmap.mmap, *, anywhere: bool) -> str:
    size = len(data)
    pos = _first_frame(data, _skip_id3v2(data, size), size, anywhere=anywhere)
    digest = hashlib.sha256()
    while pos < size:
        header = _parse_header(data, pos, size)
        if header is None:
            found = _find_confirmed(data, pos + 1, size)
            if found is None:
                break
            pos = found
            continue
        end = pos + header[3]
        if end > size:
            break  # a frame cut by the end of the data
        _feed(digest, data, pos, end)
        pos = end
    return digest.hexdigest()


def _skip_id3v2(data: mmap.mmap, size: int) -> int:
    """The offset after the ID3v2 tags at the start (zero when there are none)."""
    pos = 0
    while pos + _ID3_HEADER <= size and data[pos : pos + 3] == b"ID3":
        major, flags = data[pos + 3], data[pos + 5]
        sizes = data[pos + 6 : pos + 10]
        if major == 0xFF or any(byte & 0x80 for byte in sizes):
            break
        length = (sizes[0] << 21) | (sizes[1] << 14) | (sizes[2] << 7) | sizes[3]
        pos += _ID3_HEADER + length + (_ID3_HEADER if flags & 0x10 else 0)
    return min(pos, size)


def _first_frame(data: mmap.mmap, pos: int, size: int, *, anywhere: bool) -> int:
    if anywhere:
        _reject_free_format(data, pos, size)
        found = _find_confirmed(data, pos, size)
        if found is None:
            raise MpegAudioError("No MPEG audio frame was found.")
        return found
    header = _parse_header(data, pos, size)
    if header is None or header[1] != 3 or not _confirmed(data, pos, header, size):
        raise MpegAudioError("The file does not start as an MP3.")
    return pos


def _reject_free_format(data: mmap.mmap, pos: int, size: int) -> None:
    """A free-format frame right at ``pos`` (bitrate index 0) cannot be walked: use ffmpeg."""
    if pos + 4 <= size and data[pos] == 0xFF and (data[pos + 1] & 0xE0) == 0xE0:
        version = _VERSIONS.get((data[pos + 1] >> 3) & 3)
        layer = _LAYERS.get((data[pos + 1] >> 1) & 3)
        if version and layer and (data[pos + 2] >> 4) == 0 and ((data[pos + 2] >> 2) & 3) != 3:
            raise MpegAudioError("The stream is free-format.")


def _find_confirmed(data: mmap.mmap, pos: int, size: int) -> int | None:
    """The offset of the first confirmed frame header at or after ``pos``, or None."""
    while pos + 4 <= size:
        pos = data.find(b"\xff", pos, size - 3)
        if pos < 0:
            return None
        header = _parse_header(data, pos, size)
        if header is not None and _confirmed(data, pos, header, size):
            return pos
        pos += 1
    return None


def _confirmed(data: mmap.mmap, pos: int, header: _Header, size: int) -> bool:
    """True when the next ``_CONFIRM`` headers follow, with the same version, layer and rate."""
    current = header
    for _ in range(_CONFIRM):
        pos += current[3]
        if pos == size:
            return True  # the data ends exactly after a frame
        following = _parse_header(data, pos, size)
        if following is None or following[:3] != header[:3]:
            return False
        current = following
    return True


def _parse_header(data: mmap.mmap, pos: int, size: int) -> _Header | None:
    """The (version, layer, sample rate, frame length) of the header at ``pos``, or None."""
    if pos + 4 > size or data[pos] != 0xFF or (data[pos + 1] & 0xE0) != 0xE0:
        return None
    version = _VERSIONS.get((data[pos + 1] >> 3) & 3)
    layer = _LAYERS.get((data[pos + 1] >> 1) & 3)
    rate_index, bitrate_index = (data[pos + 2] >> 2) & 3, data[pos + 2] >> 4
    if version is None or layer is None or rate_index == 3 or bitrate_index in (0, 15):
        return None
    rates = _BITRATES[(1, layer) if version == 1 else (2, 1 if layer == 1 else 2)]
    bitrate = rates[bitrate_index - 1] * 1000
    sample_rate = _SAMPLE_RATES[version][rate_index]
    padding = (data[pos + 2] >> 1) & 1
    if layer == 1:
        length = (12 * bitrate // sample_rate + padding) * 4
    elif layer == 3 and version != 1:
        length = 72 * bitrate // sample_rate + padding
    else:
        length = 144 * bitrate // sample_rate + padding
    return version, layer, sample_rate, length


def _feed(digest: Any, data: mmap.mmap, start: int, end: int) -> None:
    while start < end:
        stop = min(start + _CHUNK, end)
        digest.update(data[start:stop])
        start = stop
