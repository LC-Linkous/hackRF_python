#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy
#   'src/hackrfpy/presets.py'
#
#   Band / frequency presets. These are a USER CONVENIENCE for scanning and
#   selecting -- named center/edge frequencies and sensible sample rates so you
#   don't memorize numbers. They are NOT a TX gate; transmit uses the full
#   device range regardless of presets.
#
#   Built-ins can be extended/overridden from a user TOML
#   (~/.config/hackrfpy/presets.toml) via load_presets().
#
#
#   Author(s): Lauren Linkous
#   Last Update: December 22, 2026
##--------------------------------------------------------------------\

from __future__ import annotations

import os
import tomllib      # stdlib on 3.11+, which is this package's minimum
from typing import Any

# Each preset: center or (f_min, f_max) for sweeps, plus a default sample rate.
BUILTIN_PRESETS: dict[str, dict[str, Any]] = {
    "fm":       {"f_min": 88_000_000,   "f_max": 108_000_000, "sample_rate": 10_000_000,
                 "desc": "FM broadcast band"},
    "airband":  {"f_min": 118_000_000,  "f_max": 137_000_000, "sample_rate": 8_000_000,
                 "desc": "VHF airband (AM voice)"},
    "ads-b":    {"center": 1_090_000_000, "sample_rate": 8_000_000,
                 "desc": "ADS-B (1090 MHz)"},
    "ism-433":  {"center": 433_920_000, "sample_rate": 2_000_000,
                 "desc": "433 MHz ISM"},
    "ism-915":  {"center": 915_000_000, "sample_rate": 8_000_000,
                 "desc": "915 MHz ISM (US)"},
    "noaa-apt": {"f_min": 137_000_000,  "f_max": 138_000_000, "sample_rate": 2_000_000,
                 "desc": "NOAA weather satellites"},
    "gps-l1":   {"center": 1_575_420_000, "sample_rate": 10_000_000,
                 "desc": "GPS L1"},
}


_HZ_KEYS = ("center", "f_min", "f_max", "sample_rate")


def _config_path() -> str:
    base = (os.environ.get("XDG_CONFIG_HOME")
            or os.path.join(os.path.expanduser("~"), ".config"))
    return os.path.join(base, "hackrfpy", "presets.toml")


def load_presets() -> dict[str, dict[str, Any]]:
    # Built-ins overlaid with the user's TOML (user wins on key collisions).
    presets = {k: dict(v) for k, v in BUILTIN_PRESETS.items()}
    path = _config_path()
    if os.path.isfile(path):
        from .core import parse_freq
        from .exceptions import HackRFValueError
        try:
            with open(path, "rb") as f:
                user = tomllib.load(f).get("presets", {})
            for name, cfg in user.items():
                # "433.92M" works here as it does everywhere else
                presets[name] = {k: parse_freq(v) if k in _HZ_KEYS else v
                                 for k, v in cfg.items()}
        except (ValueError, AttributeError, HackRFValueError) as e:
            raise HackRFValueError(f"mistake in {path}: {e}")
    return presets


def get_preset(name: str) -> dict[str, Any]:
    presets = load_presets()
    if name not in presets:
        from .exceptions import HackRFValueError
        raise HackRFValueError(
            f"unknown preset {name!r}; known: {', '.join(sorted(presets))}")
    return presets[name]
