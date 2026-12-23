#! /usr/bin/python3
"""throughput_sweep.py -- the highest sample rate this computer keeps up with.

Receive-only. For each sample rate and each way of receiving, it captures for
a while and counts overruns (samples the board lost because the computer did
not read in time):

    file      hackrf_transfer writes a file itself; Python is not involved
    stream    capture_stream(): samples come through a pipe into Python
    receiver  open_receiver().read() in 0.1 s pieces

    uv run python tools/throughput_sweep.py
    uv run python tools/throughput_sweep.py --rates 8,10,20 --seconds 30
    uv run python tools/throughput_sweep.py --consumer-ms 30

--consumer-ms pauses that long after every 0.1 s of samples, standing in for
your own processing. The tool tolerates a pause of only about 20 ms at
20 Msps, so this shows how much processing time a pipe path leaves you.

How to read it: if "file" overruns too, the limit is the USB connection or the
computer, and no change to hackrfpy will help; try a USB port with nothing
else on its controller. If only the pipe paths overrun, the limit is in
moving data through Python.

Writes throughput_<time>.json and .csv next to where it is run.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import tempfile
import time

from hackrfpy import HackRF
from hackrfpy import constants as C

PATHS = ("file", "stream", "receiver")


def _stats(h: HackRF) -> dict:
    s = h.last_transfer_stats or {}
    per = s.get("seconds") or []
    return {"overruns": s.get("overruns"),
            "dropped_frames": s.get("dropped_frames"),
            "usb_mb_per_s": round(sum(r["mb_per_s"] for r in per) / len(per), 2)
            if per else None}


def run_file(h, freq, rate, secs, gains, **_):
    n = int(rate * secs)
    fd, path = tempfile.mkstemp(suffix=".iq")
    os.close(fd)
    try:
        h.capture(freq, rate, num_samples=n, out=path, sigmf=False,
                  buffer_stats=True, **gains)
        got = os.path.getsize(path) // 2
    finally:
        os.remove(path)
    return {"samples": got, "wanted": n, **_stats(h)}


def run_stream(h, freq, rate, secs, gains, consumer_ms=0.0, **_):
    want, have, piece, next_pause = int(rate * secs), 0, int(rate / 10), int(rate / 10)
    with h.capture_stream(freq, rate, buffer_stats=True, **gains) as blocks:
        for b in blocks:
            have += len(b)
            if consumer_ms and have >= next_pause:
                time.sleep(consumer_ms / 1000)
                next_pause += piece
            if have >= want:
                break
    return {"samples": have, "wanted": want, **_stats(h),
            "newline_repair": getattr(h, "last_newline_repair", None)}


def run_receiver(h, freq, rate, secs, gains, consumer_ms=0.0, **_):
    want, have, piece = int(rate * secs), 0, int(rate / 10)
    with h.open_receiver(freq, rate, buffer_stats=True, **gains) as rx:
        while have < want:
            got = len(rx.read(piece))
            if not got:
                break
            have += got
            if consumer_ms:
                time.sleep(consumer_ms / 1000)
    out = {"samples": have, "wanted": want, **_stats(h)}
    out["newline_repair"] = getattr(rx, "newline_repair", None)
    return out


RUNNERS = {"file": run_file, "stream": run_stream, "receiver": run_receiver}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rates", default="2,4,8,10,12.5,16,20", help="Msps")
    ap.add_argument("--paths", default=",".join(PATHS))
    ap.add_argument("--seconds", type=float, default=10.0, help="per run")
    ap.add_argument("--consumer-ms", type=float, default=0.0)
    ap.add_argument("--freq", type=float, default=100e6)
    ap.add_argument("--lna", type=int, default=C.RECOMMENDED_LNA)
    ap.add_argument("--vga", type=int, default=C.RECOMMENDED_VGA)
    ap.add_argument("--tools-dir")
    ap.add_argument("--serial")
    ap.add_argument("--out", default=".")
    a = ap.parse_args(argv)

    h = HackRF(tools_dir=a.tools_dir, serial=a.serial)
    gains = {"lna": a.lna, "vga": a.vga}
    paths = [p for p in a.paths.split(",") if p]
    rows = []
    print(f"{'rate':>6} {'path':9} {'overruns':>8} {'samples':>12} "
          f"{'USB MB/s':>8} {'CPU %':>6}")
    for rate in (float(x) * 1e6 for x in a.rates.split(",")):
        for path in paths:
            t0, c0 = time.perf_counter(), time.process_time()
            try:
                row = RUNNERS[path](h, a.freq, rate, a.seconds, gains,
                                    consumer_ms=a.consumer_ms)
            except Exception as e:                       # noqa: BLE001
                row = {"error": f"{type(e).__name__}: {e}"}
            wall = time.perf_counter() - t0
            row.update(rate_msps=rate / 1e6, path=path, wall_s=round(wall, 2),
                       consumer_ms=a.consumer_ms,
                       python_cpu_pct=round(100 * (time.process_time() - c0) / wall, 1))
            rows.append(row)
            ovr = row.get("overruns")
            print(f"{rate / 1e6:>6g} {path:9} "
                  f"{'unknown' if ovr is None else ovr:>8} "
                  f"{row.get('samples', '-'):>12} {row.get('usb_mb_per_s') or '-':>8} "
                  f"{row['python_cpu_pct']:>6}  {row.get('error', '')}")

    print("\nHighest rate with no overruns:")
    for path in paths:
        clean = [r["rate_msps"] for r in rows if r["path"] == path
                 and r.get("overruns") == 0 and r.get("samples", 0) >= r.get("wanted", 1)]
        print(f"  {path:9} {max(clean):g} Msps" if clean else f"  {path:9} none")

    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = os.path.join(a.out, f"throughput_{stamp}")
    with open(base + ".json", "w") as f:
        json.dump({"argv": sys.argv, "rows": rows}, f, indent=2)
    keys = ["rate_msps", "path", "overruns", "samples", "wanted", "usb_mb_per_s",
            "python_cpu_pct", "wall_s", "consumer_ms", "error"]
    with open(base + ".csv", "w", newline="") as f:
        w = csv.DictWriter(f, keys, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"\nSaved {base}.json and .csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
