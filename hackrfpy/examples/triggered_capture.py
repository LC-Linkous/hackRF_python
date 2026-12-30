#! /usr/bin/python3
##--------------------------------------------------------------------\
#   hackrfpy  'examples/triggered_capture.py'
#   Start a recording on a hardware trigger (hackrf_transfer -H).
#
#   EXPERIMENTAL: waiting and giving up are tested on a HackRF One, starting on a
#   real pulse is not yet. Please report how it goes.
#
#   Two boards, started together to within one sample period:
#     uv run python examples/triggered_capture.py --waiting 457863c82f3a1b5f \
#         --starting 88869dc3 -f 98.1M
#     The first board is armed and waits; the second one starts and, as every
#     board does whenever it starts, sends the pulse. `hrf detect` shows the
#     serial numbers; the last few digits are enough.
#
#   One board and other equipment that gives the pulse:
#     uv run python examples/triggered_capture.py -f 98.1M --timeout 60
#
#   WIRING. Trigger output of the starting board to trigger input of the waiting
#   one, and ground to ground. A pulse is 3.3 V; more can damage the board. On a
#   HackRF One both are on header P28 inside the case; on a HackRF Pro choose the
#   connectors first, e.g.
#     hrf clock --serial <waiting>  -1 trigger_in
#     hrf clock --serial <starting> -2 trigger_out
#   For recordings that stay in step, not only start together, the boards must
#   also share a clock (CLKOUT of one to CLKIN of the other). See "Hardware
#   Triggering" in the HackRF documentation.
#
#   Receive-only.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\
import argparse
import sys
import threading

import numpy as np

from hackrfpy import HackRF, HackRFError, load_iq, parse_freq


def offset(a, b, search=2000):
    # by how many samples b lags behind a, if both heard the same signal, and
    # how clear the match is (peak over average)
    n = min(len(a), len(b), 1 << 20)
    a, b = a[:n] - a[:n].mean(), b[:n] - b[:n].mean()
    # compare amplitudes: without a shared clock the phases drift apart
    a, b = np.abs(a) - np.abs(a).mean(), np.abs(b) - np.abs(b).mean()
    c = np.abs(np.fft.ifft(np.fft.fft(b, 2 * n) * np.conj(np.fft.fft(a, 2 * n))))
    c = np.concatenate([c[-search:], c[:search + 1]])
    return int(np.argmax(c)) - search, float(c.max() / c.mean())


def main():
    p = argparse.ArgumentParser(description="Record on a hardware trigger (receive-only).")
    p.add_argument("-f", "--freq", type=parse_freq, default=98.1e6)
    p.add_argument("-s", "--rate", type=parse_freq, default=8e6)
    p.add_argument("--seconds", type=float, default=0.5)
    p.add_argument("--waiting", help="serial number of the board that waits")
    p.add_argument("--starting", help="serial number of the board that gives the "
                                      "pulse; leave out for other equipment")
    p.add_argument("--timeout", type=float, default=30.0,
                   help="give up if no pulse comes in this many seconds")
    p.add_argument("--lna", type=int, default=32)
    p.add_argument("--vga", type=int, default=28)
    p.add_argument("--tools-dir", default=None)
    args = p.parse_args()
    how = dict(duration=args.seconds, lna=args.lna, vga=args.vga)

    armed, failed = threading.Event(), []

    def wait_for_pulse():
        # capture() returns when the recording is done, so with a second board
        # to start it needs a thread and a HackRF object of its own
        try:
            HackRF(serial=args.waiting, tools_dir=args.tools_dir).capture(
                args.freq, args.rate, out="trigger_waiting.iq", trigger=True,
                trigger_timeout=args.timeout, on_armed=armed.set, **how)
        except HackRFError as e:
            failed.append(e)
        finally:
            armed.set()

    waiting = threading.Thread(target=wait_for_pulse)
    waiting.start()
    armed.wait()
    if not failed:
        print("[*] armed, waiting for the pulse")
    if args.starting and not failed:
        try:
            HackRF(serial=args.starting, tools_dir=args.tools_dir).capture(
                args.freq, args.rate, out="trigger_starting.iq", **how)
        except HackRFError as e:
            failed.append(e)
    waiting.join()
    for e in failed:
        print(f"error: {e}", file=sys.stderr)
    if failed:
        return failed[0].exit_code

    print("[*] trigger_waiting.iq written")
    if args.starting:
        lag, clear = offset(load_iq("trigger_starting.iq"), load_iq("trigger_waiting.iq"))
        print("[*] trigger_starting.iq written")
        if clear > 10:
            print(f"[*] the recordings are {abs(lag)} sample(s) apart")
        else:
            print("[*] no common signal strong enough to compare their timing")
    return 0


if __name__ == "__main__":
    sys.exit(main())
