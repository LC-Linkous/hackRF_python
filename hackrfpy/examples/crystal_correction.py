#! /usr/bin/python3
##--------------------------------------------------------------------\
#   hackrfpy  'examples/crystal_correction.py'
#   Measure how far off the board's crystal is, and check the correction.
#
#   Needs a signal whose exact frequency you know and that has a steady carrier:
#   a signal generator locked to a reference, a beacon, an ATSC TV pilot, an AM
#   broadcast. (FM broadcast won't do: its carrier moves.) The higher its
#   frequency, the more exact the result. Let the board warm up for ten minutes
#   first; the error changes with temperature.
#
#     uv run python examples/crystal_correction.py --signal 441.0M
#
#   Then use the number it prints: h.capture(..., ppm=12.3), hrf rx --ppm 12.3
#   Receive-only.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\
import argparse
import sys

import numpy as np

from hackrfpy import HackRF, HackRFError, parse_freq

RATE = 2e6
OFFSET = 200e3      # tune beside the signal: the middle has a spike of its own


def carrier(h, signal, ppm, window, **gains):
    # frequency of the strongest carrier within +/- window of where it should be
    tuned = signal - OFFSET
    iq = h.capture_array(tuned, RATE, 1 << 20, ppm=ppm, **gains)
    power = np.abs(np.fft.fft(iq * np.hanning(len(iq)))) ** 2
    f = np.fft.fftfreq(len(iq), 1 / RATE)
    near = np.abs(f - OFFSET) < window
    f, power = f[near], power[near]
    i = int(np.argmax(power))
    return tuned + f[i], 10 * np.log10(power[i] / np.median(power))


def main():
    p = argparse.ArgumentParser(description="Measure the crystal's error (receive-only).")
    p.add_argument("--signal", type=parse_freq, required=True,
                   help="exact frequency of a steady carrier")
    p.add_argument("--max-ppm", type=float, default=50.0,
                   help="how far off to look for it")
    p.add_argument("--lna", type=int, default=32)
    p.add_argument("--vga", type=int, default=28)
    p.add_argument("--serial", default=None)
    p.add_argument("--tools-dir", default=None)
    args = p.parse_args()
    window = min(args.signal * args.max_ppm / 1e6, 0.9 * OFFSET)
    gains = dict(lna=args.lna, vga=args.vga)

    h = HackRF(serial=args.serial, tools_dir=args.tools_dir)
    try:
        seen, snr = carrier(h, args.signal, 0, window, **gains)
        if snr < 25:
            print(f"error: no clear carrier near {args.signal / 1e6:.6f} MHz", file=sys.stderr)
            return 1
        ppm = h.ppm_error(args.signal, seen)
        after, _ = carrier(h, args.signal, ppm, window, **gains)
    except HackRFError as e:
        print(f"error: {e}", file=sys.stderr)
        return e.exit_code
    print(f"signal at            {args.signal / 1e6:.6f} MHz")
    print(f"seen without ppm at  {seen / 1e6:.6f} MHz  ({seen - args.signal:+.0f} Hz)")
    print(f"seen with it at      {after / 1e6:.6f} MHz  ({after - args.signal:+.0f} Hz)")
    print(f"\nppm={ppm:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
