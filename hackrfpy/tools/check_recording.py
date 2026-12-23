#! /usr/bin/python3
"""check_recording.py -- check IQ recordings and their SigMF sidecars. No board needed.

    uv run python tools/check_recording.py capture.iq
    uv run python tools/check_recording.py recordings/          # every .iq in it
    uv run python tools/check_recording.py big.iq --no-hash     # skip the sha256

For each recording it checks:
  * the sidecar is there and readable, and describes 8-bit IQ (ci8)
  * the size is a whole number of samples and matches what was requested
  * the sha256 matches the one in the sidecar, if there is one
  * overruns recorded at capture time (null means unknown)
  * signs of Windows newline translation (every 0x0A preceded by 0x0D), which
    happens when another program pipes hackrf_transfer's output on Windows
  * signal level, clipping and DC offset, from the start of the file

Exit code 1 if any recording fails a check.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys

import numpy as np

from hackrfpy import read_sigmf_meta

EXTS = (".iq", ".bin", ".cs8", ".sigmf-data")
STATS_BYTES = 20_000_000
HASH_KEYS = ("hackrfpy:sha256", "sdr_dsp:sha256", "core:sha512")


def scan(path: str, want_hash: bool) -> dict:
    sha = hashlib.sha256() if want_hash else None
    lf = lf_after_cr = 0
    prev = b""
    head = bytearray()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 22):
            if sha:
                sha.update(chunk)
            buf = prev + chunk
            a = np.frombuffer(buf, dtype=np.uint8)
            hits = np.flatnonzero(a[1:] == 0x0A) + 1
            hits = hits[hits >= len(prev)]
            lf += int(hits.size)
            lf_after_cr += int(np.count_nonzero(a[hits - 1] == 0x0D))
            if len(head) < STATS_BYTES:
                head += chunk[:STATS_BYTES - len(head)]
            prev = chunk[-1:]
    return {"sha256": sha.hexdigest() if sha else None, "lf": lf,
            "lf_after_cr": lf_after_cr, "head": bytes(head)}


def check(path: str, want_hash: bool) -> tuple[str, list[str]]:
    notes, status = [], "PASS"

    def bad(msg):
        nonlocal status
        status = "FAIL"
        notes.append("FAIL: " + msg)

    def warn(msg):
        nonlocal status
        status = "WARN" if status == "PASS" else status
        notes.append("WARN: " + msg)

    size = os.path.getsize(path)
    try:
        meta = read_sigmf_meta(path)
        g = meta.get("global", {})
    except Exception as e:                               # noqa: BLE001
        meta, g = None, {}
        warn(f"no readable sidecar ({type(e).__name__})")
    if g and g.get("core:datatype") not in ("ci8", None):
        bad(f"datatype is {g.get('core:datatype')}, these checks assume ci8")
    if size % 2:
        bad(f"odd size ({size} bytes): the last I/Q pair is cut off")
    samples = size // 2
    rate = g.get("core:sample_rate")
    notes.append(f"{samples} samples" + (f", {samples / rate:.3f} s at "
                                         f"{rate / 1e6:g} Msps" if rate else ""))
    want = g.get("hackrfpy:samples_requested")
    if want is not None and want != samples:
        bad(f"{want} samples were requested, the file holds {samples}")

    s = scan(path, want_hash)
    stored = next(((k, g[k]) for k in HASH_KEYS if k in g), None)
    if stored and s["sha256"]:
        if stored[0] == "core:sha512":
            notes.append("sidecar has a sha512; not checked")
        elif stored[1] != s["sha256"]:
            bad(f"sha256 differs from the sidecar's {stored[0]}: the file changed")
        else:
            notes.append("sha256 matches the sidecar")
    elif meta is not None and want_hash:
        notes.append("no hash in the sidecar to compare")

    if "hackrf:overruns" in g:
        n = g["hackrf:overruns"]
        if n is None:
            warn("overrun count unknown at capture time")
        elif n:
            bad(f"{n} overrun(s) at capture time: samples are missing")
        else:
            notes.append("0 overruns at capture time")

    if s["lf"] >= 100 and s["lf_after_cr"] == s["lf"]:
        bad(f"every one of {s['lf']} 0x0A bytes follows a 0x0D: looks like Windows "
            "newline translation (I and Q swap at each inserted byte). Undo with "
            "data.replace(b'\\r\\n', b'\\n') if that's how it was made.")
    elif s["lf"]:
        notes.append(f"no newline translation ({s['lf_after_cr'] / s['lf']:.2%} of "
                     "0x0A follow 0x0D, chance level)")

    raw = np.frombuffer(s["head"][: len(s["head"]) // 2 * 2], np.int8).astype(np.float32)
    if raw.size:
        clip = float(np.mean(np.abs(raw) >= 127))
        rms = float(np.sqrt(np.mean(raw ** 2)))
        notes.append(f"RMS {rms:.1f} counts, DC I {raw[0::2].mean():.1f} "
                     f"Q {raw[1::2].mean():.1f}, clipped {clip:.3%}")
        if clip > 1e-3:
            warn(f"{clip:.2%} of samples at full scale: the gain was too high")
        if rms < 2:
            warn("low overall level (RMS under 2 counts): weak or narrowband "
                 "signals may still be there, but the gain could go up")
    return status, notes


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--no-hash", action="store_true")
    a = ap.parse_args(argv)

    files = []
    for p in a.paths:
        if os.path.isdir(p):
            files += sorted(os.path.join(p, f) for f in os.listdir(p)
                            if f.lower().endswith(EXTS))
        else:
            files.append(p)
    if not files:
        print("no recordings found")
        return 1
    worst = "PASS"
    for f in files:
        status, notes = check(f, not a.no_hash)
        print(f"{status:4}  {f}")
        for n in notes:
            print(f"      {n}")
        if status == "FAIL" or (status == "WARN" and worst == "PASS"):
            worst = status
    return 1 if worst == "FAIL" else 0


if __name__ == "__main__":
    sys.exit(main())
