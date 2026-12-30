#! /usr/bin/python3
##--------------------------------------------------------------------\
#   hackrfpy  'examples/antenna_power_off.py'
#   Make sure that the antenna port carries no DC, before connecting an antenna
#   that isn't made for it: bias_tee_reset() switches the power off and puts the
#   board's own rules back to normal. Never switches anything on.
#
#   Useful after a program was killed while it used bias_tee=True, or if you
#   don't know what was done with the board before. The rest of what hackrf_biast
#   can do is described in the README, "Antenna port power".
#
#   Usage:
#     uv run python examples/antenna_power_off.py
#     uv run python examples/antenna_power_off.py --serial 457863c82f3a1b5f
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\
import argparse
import sys

from hackrfpy import HackRF, HackRFError


def main():
    p = argparse.ArgumentParser(description="Switch antenna port power off.")
    p.add_argument("--serial", default=None)
    p.add_argument("--tools-dir", default=None)
    args = p.parse_args()
    try:
        HackRF(serial=args.serial, tools_dir=args.tools_dir).bias_tee_reset()
    except HackRFError as e:
        print(f"error: {e}", file=sys.stderr)
        print("Unplugging the board switches the power off too.", file=sys.stderr)
        return e.exit_code
    print("[*] antenna power is off, and the board won't switch it on by itself")
    return 0


if __name__ == "__main__":
    sys.exit(main())
