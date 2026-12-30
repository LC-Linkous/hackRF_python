#! /usr/bin/python3
##--------------------------------------------------------------------\
#   hackrfpy  'examples/scan_then_capture.py'
#   Pipeline the class can express that CLI-only tools can't: sweep a band,
#   find the strongest bin, then capture at that frequency.
#
#
#   Author(s): Lauren Linkous
#   Last Update: December 22, 2026
##--------------------------------------------------------------------\
import numpy as np
from hackrfpy import HackRF

h = HackRF(verbose=True)

# 1) one sweep over the ISM band
F_MIN, F_MAX = 430e6, 440e6
rows = h.sweep_collect(F_MIN, F_MAX, num_sweeps=1)

# 2) find the peak bin across all segments. hackrf_sweep works in steps of
#    20 MHz, so it returns more than was asked for: 430-450 MHz here.
best_freq, best_db = None, -1e9
for r in rows:
    db = np.array(r["db"])
    freqs = r["hz_low"] + (np.arange(len(db)) + 0.5) * (r["hz_high"] - r["hz_low"]) / len(db)
    db[(freqs < F_MIN) | (freqs > F_MAX)] = -np.inf
    i = int(np.argmax(db))
    if db[i] > best_db:
        best_freq, best_db = float(freqs[i]), float(db[i])

if best_freq is None:
    raise SystemExit("the sweep returned nothing")
print(f"peak: {best_freq/1e6:.3f} MHz @ {best_db:.1f} dB")

# 3) capture there
h.capture(best_freq, 8e6, num_samples=4_000_000, out="peak.iq")
