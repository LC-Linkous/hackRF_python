#! /usr/bin/python3
"""gain_survey.py -- find usable LNA/VGA gains for an antenna and frequency.

Receive-only. Takes a short capture at each LNA/VGA pair and reports signal
level (RMS, in ADC counts out of 127), clipping and DC offset, then suggests
the highest gain that doesn't clip. Too little gain wastes the 8-bit ADC's
range; too much clips, which puts false signals across the spectrum.

    uv run python tools/gain_survey.py --freq 98.1M
    uv run python tools/gain_survey.py --freq 433.92M --amp

Gains are snapped to the board's steps (LNA 8 dB, VGA 2 dB) and the snapped
values are reported. Writes gain_survey_<time>.csv.
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
import time

import numpy as np

from hackrfpy import HackRF, parse_freq

CLIP_LIMIT = 1e-4         # fraction of samples at full scale considered clipping


def measure(h: HackRF, freq: float, rate: float, n: int, lna: int, vga: int,
            amp: bool) -> dict:
    iq = h.capture_array(freq, rate, n, lna=lna, vga=vga, amp=amp)
    p = h.last_params or {}
    raw = np.frombuffer(h.encode_iq(iq), dtype=np.int8).astype(np.float32)
    skip = min(len(raw) // 10, int(rate * 0.02)) * 2     # settling after tuning
    raw = raw[skip:]
    return {"lna": p.get("lna", lna), "vga": p.get("vga", vga), "amp": amp,
            "rms_counts": round(float(np.sqrt(np.mean(raw ** 2))), 2),
            "clipped": float(np.mean(np.abs(raw) >= 127)),
            "dc_i": round(float(np.mean(raw[0::2])), 2),
            "dc_q": round(float(np.mean(raw[1::2])), 2)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--freq", type=parse_freq, default=100e6, help="e.g. 98.1M")
    ap.add_argument("--rate", type=parse_freq, default=8e6)
    ap.add_argument("--lna", default="0,8,16,24,32,40")
    ap.add_argument("--vga", default="0,10,20,30,40,50,62")
    ap.add_argument("--amp", action="store_true", help="also turn on the RF amp")
    ap.add_argument("--seconds", type=float, default=0.1, help="per capture")
    ap.add_argument("--tools-dir")
    ap.add_argument("--serial")
    ap.add_argument("--out", default=".")
    a = ap.parse_args(argv)

    h = HackRF(tools_dir=a.tools_dir, serial=a.serial)
    lnas = [int(x) for x in a.lna.split(",")]
    vgas = [int(x) for x in a.vga.split(",")]
    n = int(a.rate * a.seconds)
    rows = []
    print(f"RMS in ADC counts (out of 127); * = clipping. {a.freq / 1e6:g} MHz, "
          f"amp {'on' if a.amp else 'off'}\n")
    print("LNA\\VGA " + "".join(f"{v:>7}" for v in vgas))
    for lna in lnas:
        line = f"{lna:>7} "
        for vga in vgas:
            r = measure(h, a.freq, a.rate, n, lna, vga, a.amp)
            rows.append(r)
            mark = "*" if r["clipped"] > CLIP_LIMIT else " "
            line += f"{r['rms_counts']:>6.1f}{mark}"
        print(line, flush=True)

    ok = [r for r in rows if r["clipped"] <= CLIP_LIMIT]
    if ok:
        # most total gain without clipping; on a tie, more LNA (lower noise figure)
        best = max(ok, key=lambda r: (r["lna"] + r["vga"], r["lna"]))
        print(f"\nSuggested: lna={best['lna']}, vga={best['vga']}"
              f"{', amp=True' if a.amp else ''} (RMS {best['rms_counts']} counts). "
              "Back off a step or two if strong signals come and go.")
        if best["rms_counts"] < 3:
            print("The signal is very weak even at this gain: check the antenna, "
                  "or try --amp.")
    else:
        print("\nEverything clips: lower the gains, drop --amp, or add attenuation.")
    worst_dc = max(rows, key=lambda r: abs(r["dc_i"]) + abs(r["dc_q"]))
    print(f"Largest DC offset: I {worst_dc['dc_i']}, Q {worst_dc['dc_q']} counts "
          f"(at lna={worst_dc['lna']}, vga={worst_dc['vga']}).")

    path = os.path.join(a.out, time.strftime("gain_survey_%Y%m%d_%H%M%S.csv"))
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"Saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
