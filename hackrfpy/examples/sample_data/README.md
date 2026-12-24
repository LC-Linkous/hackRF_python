# hackrfpy sample data

Real recordings from a HackRF One, for trying the library and downstream processing without owning a board.

- collected: 2026-09-17T20:42:59
- device firmware: 2024.02.1 (API:1.08)
- tools: git-b1dbb47
- sample rate: 2 Msps, 0.5s per IQ capture

Each `.iq` is interleaved int8 I/Q (HackRF native) with a `.sigmf-meta` sidecar describing frequency, rate, and gains. Load with:

```python
from hackrfpy import load_iq, read_sigmf_meta
iq = load_iq('fm_2Msps.iq')
meta = read_sigmf_meta('fm_2Msps.iq')
```

## Files

- `fm_2Msps.iq`  *(tuned to 98.0 MHz; the station is at 98.1 MHz, +100 kHz from the centre, so shift by -100 kHz before demodulating)*
- `fm_sweep.csv`
- `ism433_2Msps.iq`  *(no burst: a steady narrow tone at +80 kHz, about 25 dB above the noise)*
- `ism433_sweep.csv`
- `ism915_2Msps.iq`  *(noise-floor reference)*
- `ism915_sweep.csv`
