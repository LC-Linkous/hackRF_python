#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'examples/transmit_generated.py'
#   Transmit a signal while Python is still making it, without a file: a tone
#   that slides from one side of the center frequency to the other and back.
#
#   TRANSMITS. Connect a DUMMY LOAD (or an attenuator into a receiver), not an
#   antenna: what you may radiate, where and how strongly, is regulated.
#   Everything here is on the careful side: a low gain, amplifier and antenna
#   power off, 10 seconds at most, and nothing goes out without --seconds.
#
#   Look at the command first, then send:
#     uv run python examples/transmit_generated.py --freq 433.92M --seconds 5 --print-cmd
#     uv run python examples/transmit_generated.py --freq 433.92M --seconds 5
#
#   blocks() must keep up: it has to make samples faster than they are sent. The
#   script measures that before it transmits.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\
import argparse
import itertools
import sys
import time

import numpy as np

from hackrfpy import HackRF, parse_freq

MAX_SECONDS = 10.0


def blocks(rate, width, period=2.0, amplitude=0.5, size=65536):
    """Endless sliding tone, one block at a time."""
    phase, start = 0.0, 0
    while True:
        t = (start + np.arange(size)) / rate
        hz = width / 2 * np.sin(2 * np.pi * t / period)
        # adding up the phase, across blocks too, keeps the tone free of clicks
        angle = phase + 2 * np.pi * np.cumsum(hz) / rate
        yield amplitude * np.exp(1j * angle)
        phase = angle[-1] % (2 * np.pi)
        start += size


def speed(rate, width, n=10):
    """How many times faster than needed blocks() is."""
    t0 = time.perf_counter()
    made = sum(len(b) for b in itertools.islice(blocks(rate, width), n))
    return made / rate / (time.perf_counter() - t0)


def main():
    p = argparse.ArgumentParser(
        description="Transmit a generated signal (TX-gated; use a dummy load).")
    p.add_argument("--freq", required=True, help="center frequency, e.g. 433.92M")
    p.add_argument("--rate", default="2M", help="sample rate (default 2M)")
    p.add_argument("--width", default="100k",
                   help="how far the tone slides, in Hz (default 100k)")
    p.add_argument("--seconds", type=float, required=True,
                   help=f"transmit duration; required, max {MAX_SECONDS:g}")
    p.add_argument("--txvga", type=int, default=4,
                   help="TX VGA gain dB (default 4, deliberately low)")
    p.add_argument("--print-cmd", action="store_true",
                   help="show the command without transmitting")
    p.add_argument("--tools-dir", default=None)
    args = p.parse_args()

    if not 0 < args.seconds <= MAX_SECONDS:
        print(f"--seconds must be in (0, {MAX_SECONDS:g}]", file=sys.stderr)
        return 2
    freq, rate, width = (parse_freq(x) for x in (args.freq, args.rate, args.width))
    if not 0 < width < rate:
        print("--width must be smaller than --rate", file=sys.stderr)
        return 2

    if not args.print_cmd:
        times = speed(rate, width)
        print(f"[*] this computer makes the signal {times:.1f}x as fast as needed")
        if times < 1.5:
            print("too slow to transmit without gaps: lower --rate", file=sys.stderr)
            return 1

    h = HackRF(tools_dir=args.tools_dir)
    h.set_mode("tx")            # refuses to transmit without this
    try:
        h.transmit_stream(freq, rate, blocks(rate, width), duration=args.seconds,
                          txvga=args.txvga, print_cmd=args.print_cmd)
    finally:
        h.set_mode("rx")        # leave the object safe for whatever follows
    if not args.print_cmd:
        gaps = h.last_transfer_stats["overruns"]
        print(f"[*] sent {args.seconds:g} s at {freq / 1e6:g} MHz, gaps: "
              f"{'unknown (old hackrf-tools)' if gaps is None else gaps}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
