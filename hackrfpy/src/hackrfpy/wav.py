#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy
#   'src/hackrfpy/wav.py'
#
#   I/Q recordings as WAV files, the way hackrf_transfer -w writes them and
#   SDR# and others read them: 8-bit stereo, I left and Q right. The samples are
#   those of an .iq file, except that WAV stores 8-bit values unsigned (0 is
#   128). Works on files; no device needed.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

from __future__ import annotations

import os
import struct
from datetime import datetime
from typing import Any

import numpy as np

from .exceptions import HackRFValueError
from .sigmf import read_sigmf_meta, write_sigmf_meta

HEADER_BYTES = 44
# sizes in a WAV header are 32 bits, and one counts the header's other 36 bytes
MAX_DATA_BYTES = (2**32 - 1 - 36) // 2 * 2
# hackrf_transfer -w reads its file size from ftell(): 31 bits on Windows
NATIVE_MAX_BYTES = 2**31 - 1 - HEADER_BYTES if os.name == "nt" else MAX_DATA_BYTES
_BLOCK = 1 << 22


def is_wav_name(path: str) -> bool:
    return str(path).lower().endswith(".wav")


def is_wav(path: str) -> bool:
    # by name AND content: before 1.4 capture(out="x.wav") wrote plain int8 there
    if not is_wav_name(path) or not os.path.isfile(path):
        return False
    with open(path, "rb") as f:
        head = f.read(12)
    return head[:4] == b"RIFF" and head[8:] == b"WAVE"


def check_wav_size(n_bytes: float, limit: int = MAX_DATA_BYTES) -> None:
    if n_bytes > limit:
        raise HackRFValueError(
            f"a WAV file holds at most {limit / 1e9:.1f} GB, this needs "
            f"{n_bytes / 1e9:.1f} GB: record an .iq file, or use segment_secs")


def _header(data_bytes: int, sample_rate: float) -> bytes:
    rate = int(round(sample_rate))
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + data_bytes, b"WAVE",
                       b"fmt ", 16, 1, 2, rate, 2 * rate, 2, 8,
                       b"data", data_bytes)


def wav_info(path: str) -> dict[str, Any]:
    """Read a WAV recording's header, without its samples.

    Returns {"sample_rate": Hz or None, "samples": n, "data_offset": bytes,
    "complete": bool}. complete is False if the header was never finished, which
    is what a killed `hackrf_transfer -w` leaves behind: the samples are there
    and counted, but the sample rate may be missing (None).
    """
    size = os.path.getsize(path)
    rate: int | None = None
    with open(path, "rb") as f:
        head = f.read(12)
        if head[:4] != b"RIFF" or head[8:] != b"WAVE":
            raise HackRFValueError(f"{path} is not a WAV file")
        while True:
            chunk = f.read(8)
            if len(chunk) < 8:
                raise HackRFValueError(f"{path} has no samples in it")
            name, n = chunk[:4], struct.unpack("<I", chunk[4:])[0]
            if name == b"data":
                break
            body = f.read(n + n % 2)
            if name == b"fmt ":
                kind, channels, rate, _, _, bits = struct.unpack("<HHIIHH", body[:16])
                if (kind, channels, bits) != (1, 2, 8):
                    raise HackRFValueError(
                        f"{path} is not an 8-bit stereo I/Q recording: format "
                        f"{kind}, {channels} channel(s), {bits} bits")
        offset = f.tell()
    there = size - offset
    complete = bool(n) and n <= there and bool(rate)
    return {"sample_rate": rate or None, "data_offset": offset,
            "samples": (n if 0 < n <= there else there) // 2, "complete": complete}


def _convert(src: str, dst: str, offset: int, n_bytes: int, header: bytes) -> None:
    # signed <-> unsigned is the same operation in both directions
    if os.path.exists(dst) and os.path.samefile(src, dst):
        raise HackRFValueError(f"{src} can't be converted onto itself")
    with open(src, "rb") as f, open(dst, "wb") as g:
        f.seek(offset)
        g.write(header)
        while n_bytes:
            block = f.read(min(n_bytes, _BLOCK))
            if not block:
                break
            g.write((np.frombuffer(block, np.uint8) ^ 0x80).tobytes())
            n_bytes -= len(block)


def raw_to_wav(src: str, dst: str, sample_rate: float) -> int:
    # int8 I/Q file -> WAV file; returns the number of samples
    n = os.path.getsize(src) // 2 * 2
    check_wav_size(n)
    _convert(src, dst, 0, n, _header(n, sample_rate))
    return n // 2


def _meta(path: str) -> dict[str, Any]:
    try:
        return read_sigmf_meta(path)
    except (OSError, ValueError):
        return {}


def _copy_meta(meta: dict[str, Any], dst: str, sample_rate: float, *,
               datatype: str, header_bytes: int) -> None:
    captures = meta.get("captures") or [{}]
    if "core:frequency" not in captures[0]:
        return                          # nothing worth a sidecar is known
    when = captures[0].get("core:datetime")
    # what describes the file and not the signal is written anew
    drop = ("core:datatype", "core:sample_rate", "core:dataset", "core:version",
            "core:sha512", "core:trailing_bytes", "hackrfpy:sha256")
    write_sigmf_meta(
        dst, captures[0]["core:frequency"], sample_rate, datatype=datatype,
        header_bytes=header_bytes,
        start_time=datetime.fromisoformat(when.replace("Z", "+00:00")) if when else None,
        extra={k: v for k, v in meta.get("global", {}).items() if k not in drop})


def iq_to_wav(src: str, dst: str | None = None, *,
              sample_rate: float | None = None) -> str:
    """Convert an int8 I/Q recording to a WAV file, e.g. for SDR#.

    dst defaults to src with .wav. The sample rate comes from the recording's
    SigMF sidecar unless given. If there is a sidecar the WAV file gets one too
    (name.wav.sigmf-meta). WAV files hold at most 4.3 GB. Returns dst.
    """
    meta = _meta(src)
    rate = sample_rate or meta.get("global", {}).get("core:sample_rate")
    if not rate:
        raise HackRFValueError(
            f"{src} has no sidecar with a sample rate: pass sample_rate")
    dst = dst or os.path.splitext(src)[0] + ".wav"
    raw_to_wav(src, dst, rate)
    if meta:
        _copy_meta(meta, dst, rate, datatype="cu8", header_bytes=HEADER_BYTES)
    return dst


def wav_to_iq(src: str, dst: str | None = None) -> str:
    """Convert an 8-bit stereo WAV recording to int8 I/Q, e.g. to transmit it.

    dst defaults to src with .iq. Also rescues the samples from a file whose
    header was never finished (see wav_info). Returns dst.
    """
    info = wav_info(src)
    dst = dst or os.path.splitext(src)[0] + ".iq"
    _convert(src, dst, info["data_offset"], info["samples"] * 2, b"")
    own = src + ".sigmf-meta"
    if os.path.exists(own):
        meta = _meta(own)
        rate = info["sample_rate"] or meta.get("global", {}).get("core:sample_rate")
        if rate:
            _copy_meta(meta, dst, rate, datatype="ci8", header_bytes=0)
    return dst
