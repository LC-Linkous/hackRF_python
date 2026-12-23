#! /usr/bin/python3
"""soak_test.py -- receive for hours and watch for slow failures.

Receive-only. Opens a receiver, reads continuously for --cycle seconds, closes
it, and repeats until --minutes have passed or you press Ctrl-C. Each cycle
records lost samples, how long the board took to open, hackrf processes left
running, and this process's memory. It catches problems a one-minute test
can't: memory growth, processes piling up, the board occasionally refusing to
open, or overruns that only happen now and then.

    uv run python tools/soak_test.py                     # 30 minutes
    uv run python tools/soak_test.py --minutes 480 --rate 10

Every cycle is appended to soak_<time>.jsonl as it finishes, so a crash or a
hung machine still leaves the record up to that point.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import tracemalloc

from hackrfpy import HackRF
from hackrfpy.exceptions import HackRFValueError
from hackrfpy import constants as C


def hackrf_processes() -> int | None:
    cmd = (["tasklist", "/FO", "CSV", "/NH"] if os.name == "nt"
           else ["ps", "-A", "-o", "stat=,comm="])
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return sum("hackrf_" in ln.lower() and not ln.lstrip().startswith("Z")
               for ln in out.splitlines())


def rss_mb() -> float | None:
    try:
        import psutil                                   # optional
        return round(psutil.Process().memory_info().rss / 1e6, 1)
    except ImportError:
        pass
    try:
        import resource
        kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(kb / (1e6 if sys.platform == "darwin" else 1e3), 1)  # peak
    except ImportError:
        return None


def cycle(h: HackRF, a) -> dict:
    piece = int(a.rate / 10)
    t0 = time.perf_counter()
    rx = h.open_receiver(a.freq, a.rate, buffer_stats=True, lna=a.lna, vga=a.vga)
    have = 0
    try:
        first = rx.read(piece)
        opened = time.perf_counter() - t0
        have = len(first)
        until = time.perf_counter() + a.cycle
        while time.perf_counter() < until:
            got = len(rx.read(piece))
            if not got:
                raise RuntimeError("stream ended early")
            have += got
    finally:
        rx.close()
    wall = time.perf_counter() - t0
    s = rx.transfer_stats or {}
    return {"samples": have, "open_s": round(opened, 3), "wall_s": round(wall, 2),
            "overruns": s.get("overruns"), "stalled": s.get("stalled"),
            "newline_bytes_removed": (rx.newline_repair or {}).get("bytes_removed")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--minutes", type=float, default=30)
    ap.add_argument("--cycle", type=float, default=60, help="seconds per receiver")
    ap.add_argument("--rate", type=lambda x: float(x) * 1e6, default=8e6, help="Msps")
    ap.add_argument("--freq", type=float, default=100e6)
    ap.add_argument("--lna", type=int, default=C.RECOMMENDED_LNA)
    ap.add_argument("--vga", type=int, default=C.RECOMMENDED_VGA)
    ap.add_argument("--max-errors", type=int, default=5, help="consecutive, then stop")
    ap.add_argument("--tools-dir")
    ap.add_argument("--serial")
    ap.add_argument("--out", default=".")
    a = ap.parse_args(argv)

    h = HackRF(tools_dir=a.tools_dir, serial=a.serial)
    log = os.path.join(a.out, time.strftime("soak_%Y%m%d_%H%M%S.jsonl"))
    tracemalloc.start()
    start, rows, errors = time.time(), [], 0
    print(f"soak test: {a.minutes:g} min, {a.cycle:g} s cycles at {a.rate / 1e6:g} Msps "
          f"-> {log}\nCtrl-C stops early and still prints the summary.")
    try:
        while time.time() - start < a.minutes * 60:
            row = {"cycle": len(rows) + 1, "t_min": round((time.time() - start) / 60, 2)}
            try:
                row.update(cycle(h, a))
                errors = 0
            except HackRFValueError as e:                # bad settings: no retry
                print(f"stopping: {e}")
                return 2
            except Exception as e:                       # noqa: BLE001
                row["error"] = f"{type(e).__name__}: {e}"
                errors += 1
            row.update(hackrf_processes=hackrf_processes(), rss_mb=rss_mb(),
                       python_heap_mb=round(tracemalloc.get_traced_memory()[0] / 1e6, 2))
            rows.append(row)
            with open(log, "a") as f:
                f.write(json.dumps(row) + "\n")
            print(f"  #{row['cycle']:<4} {row['t_min']:7.1f} min  "
                  f"overruns={row.get('overruns')}  open={row.get('open_s')} s  "
                  f"procs={row['hackrf_processes']}  heap={row['python_heap_mb']} MB  "
                  f"{row.get('error', '')}")
            if errors >= a.max_errors:
                print(f"stopping: {errors} cycles in a row failed")
                break
    except KeyboardInterrupt:
        print("\nstopped")

    ok = [r for r in rows if "error" not in r]
    lossy = [r for r in ok if r.get("overruns")]
    print(f"\n{len(rows)} cycles, {len(rows) - len(ok)} failed, {len(lossy)} lost samples "
          f"({sum(r['overruns'] for r in lossy)} overruns in all)")
    if ok:
        opens = [r["open_s"] for r in ok]
        print(f"open time {min(opens)} to {max(opens)} s; python heap "
              f"{ok[0]['python_heap_mb']} -> {ok[-1]['python_heap_mb']} MB; "
              f"hackrf processes at the end: {rows[-1]['hackrf_processes']}")
    return 1 if (lossy or len(ok) < len(rows)) else 0


if __name__ == "__main__":
    sys.exit(main())
