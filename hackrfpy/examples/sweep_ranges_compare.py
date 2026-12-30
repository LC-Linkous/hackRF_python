#! /usr/bin/python3
##--------------------------------------------------------------------\
#   hackrfpy  'examples/sweep_ranges_compare.py'
#   Compare the two ways monitor_frequencies() can sweep, in speed and in
#   what they read:
#
#     one range     everything from the lowest frequency to the highest
#     split ranges  only the surroundings of each (split_ranges=True)
#
#   The two take turns for a few rounds, so that a signal that changes during
#   the test affects both alike. Read-only / receive-only.
#
#   Reading the result: "spread" is how much one frequency's readings vary
#   within one mode (standard deviation). A difference between the modes no
#   larger than that is normal. On a signal that comes and goes expect more.
#
#   Usage:
#     uv run python examples/sweep_ranges_compare.py
#     uv run python examples/sweep_ranges_compare.py --freq 98.1M \
#         --freq 433.92M --freq 2.44G --seconds 5
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\
import argparse
import sys
import time

import numpy as np

from hackrfpy import HackRF, HackRFError, parse_freq

MODES = {"one range": False, "split ranges": True}


def measure(h, freqs, span, seconds, split, lna, vga):
    # Readings per frequency, and updates per second. Timed from the first
    # update to the last, so the second it takes the tool to start is left out.
    times, readings = [], {f: [] for f in freqs}

    def on_update(update):
        times.append(time.monotonic())
        for f, db in update.items():
            if db is not None and np.isfinite(db):
                readings[f].append(db)
        return times[-1] - times[0] < seconds

    h.monitor_frequencies(freqs, span_hz=span, on_update=on_update,
                          split_ranges=split, lna=lna, vga=vga)
    took = times[-1] - times[0] if times else 0
    return readings, (len(times) - 1) / took if took > 0 else float("nan")


def main():
    p = argparse.ArgumentParser(
        description="Compare one wide sweep with several narrow ones (read-only).")
    p.add_argument("--freq", action="append",
                   help="frequency to watch (repeatable). Default: 98M, 433.92M, 915M")
    p.add_argument("--span", default="2M", help="margin around each frequency")
    p.add_argument("--seconds", type=float, default=3.0, help="per mode and round")
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--lna", type=int, default=16)
    p.add_argument("--vga", type=int, default=20)
    p.add_argument("--tools-dir", default=None)
    args = p.parse_args()
    freqs = sorted({parse_freq(f) for f in (args.freq or ["98M", "433.92M", "915M"])})
    span = parse_freq(args.span)

    h = HackRF(tools_dir=args.tools_dir)
    rates = {m: [] for m in MODES}
    seen = {m: {f: [] for f in freqs} for m in MODES}
    try:
        for n in range(max(1, args.rounds)):
            for mode, split in MODES.items():
                print(f"[*] round {n + 1}: {mode}", flush=True)
                got, rate = measure(h, freqs, span, args.seconds, split, args.lna, args.vga)
                rates[mode].append(rate)
                for f in freqs:
                    seen[mode][f] += got[f]
    except HackRFError as e:
        print(f"error: {e}", file=sys.stderr)
        return e.exit_code
    except KeyboardInterrupt:
        print("\n[*] stopped early")
        return 1

    one, split = MODES
    print("\nspeed (updates per second, every frequency once per update)")
    for mode in MODES:
        print(f"  {mode:<13} {np.median(rates[mode]):8.1f}")
    print(f"  split ranges is {np.median(rates[split]) / np.median(rates[one]):.1f}x as fast")

    print("\nreadings (median dB, spread in brackets)")
    print(f"  {'frequency':>13}  {one:>16}  {split:>16}  {'difference':>10}")
    for f in freqs:
        a, b = seen[one][f], seen[split][f]
        if not a or not b:
            print(f"  {f / 1e6:9.3f} MHz  no reading")
            continue
        cells = [f"{np.median(x):8.1f} ({np.std(x):4.1f})" for x in (a, b)]
        print(f"  {f / 1e6:9.3f} MHz  {cells[0]:>16}  {cells[1]:>16}  "
              f"{np.median(b) - np.median(a):+10.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
