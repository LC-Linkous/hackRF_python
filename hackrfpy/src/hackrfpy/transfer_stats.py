#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy
#   'src/hackrfpy/transfer_stats.py'
#
#   Parser for the counters hackrf_transfer prints to stderr. Pure text in,
#   dict out; no device needed. The formats are taken from
#   greatscottgadgets/hackrf host/hackrf-tools/src/hackrf_transfer.c,
#   releases 2021.03.1 through 2026.01.3.
#
#   Started as sdr_dsp/tools/hackrf_diagnostics.py::parse_transfer_stats; the
#   keys are unchanged so that script can import this one instead.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

from __future__ import annotations

import re
from typing import Any

# One line per second. 2022.09-2024.02 print MiB, 2026.01 and later print MB.
# The numbers are printf-padded ("=  3.9 MiB"), hence the \s+. Power is \S+,
# not a number: a second with no samples prints -inf, nan, or the Windows CRT's
# "-nan(ind)", and that line can be the last one carrying the overrun counter.
_SEC_RE = re.compile(
    r"([\d.]+)\s+(MiB|MB)\s+/\s+([\d.]+)\s+sec\s+=\s+([\d.]+)\s+"
    r"(?:MiB|MB)/second"
    r"(?:,\s+average power\s+(\S+)\s+dBfs)?"
    r"(?:,\s+(-?\d+) bytes (?:free|filled) in buffer,\s+(\d+) "
    r"(?:overruns|underruns),\s+longest\s+(\d+) bytes)?")
# End-of-run summary (only with -B, and only if the tool exits cleanly).
_TOTAL_RE = re.compile(
    r"Transfer statistics:\s*(\d+) bytes transferred by M0\s*"
    r"(\d+) bytes transferred by M4\s*(\d+) (?:overruns|underruns), "
    r"longest (\d+) bytes")
_DROP_RE = re.compile(r"dropped frames: \[(\d+)\]")
_TIME_RE = re.compile(r"Total time:\s+([\d.]+) s")


def _power(txt: str | None) -> float | None:
    if txt is None:
        return None
    try:
        return float(txt)
    except ValueError:                    # "-nan(ind)" and friends
        return float("nan")


def parse_transfer_stats(stderr_text: str | bytes | None) -> dict[str, Any]:
    """Parse the counters hackrf_transfer prints to stderr.

    Returns a dict:

    overruns:        times the board's buffer filled because the host did not
                     read in time; each one is lost samples. None means
                     UNKNOWN (no -B, tools or firmware without it, or a run
                     killed before anything was printed), never zero.
    totals:          end-of-run summary {m0_bytes, m4_bytes, overruns,
                     longest_bytes}, or None if it was not printed.
    seconds:         per-second rows {mb, unit, secs, mb_per_s, power_dbfs},
                     plus {buffer_bytes, shortfalls, longest_bytes} with -B.
    dropped_frames:  blocks dropped by the -S file ring buffer.
    stalled:         the tool gave up after a second without data.
    total_time_s:    run time reported by the tool, or None.

    For a transmit run the same fields hold underruns.
    """
    if isinstance(stderr_text, bytes):
        stderr_text = stderr_text.decode(errors="replace")
    text = stderr_text or ""

    seconds: list[dict[str, Any]] = []
    for m in _SEC_RE.finditer(text):
        row: dict[str, Any] = {
            "mb": float(m.group(1)), "unit": m.group(2),
            "secs": float(m.group(3)), "mb_per_s": float(m.group(4)),
            "power_dbfs": _power(m.group(5))}
        if m.group(6) is not None:
            row.update(buffer_bytes=int(m.group(6)),
                       shortfalls=int(m.group(7)),
                       longest_bytes=int(m.group(8)))
        seconds.append(row)

    totals = None
    overruns: int | None = None
    m_total = _TOTAL_RE.search(text)
    if m_total:
        totals = {"m0_bytes": int(m_total.group(1)),
                  "m4_bytes": int(m_total.group(2)),
                  "overruns": int(m_total.group(3)),
                  "longest_bytes": int(m_total.group(4))}
        overruns = totals["overruns"]
    else:
        # the per-second counter is cumulative: maximum, not sum
        per = [r["shortfalls"] for r in seconds if "shortfalls" in r]
        overruns = max(per) if per else None

    m_time = _TIME_RE.search(text)
    return {
        "overruns": overruns,
        "totals": totals,
        "seconds": seconds,
        # unlike the overrun counter, this one is reset each time it prints
        "dropped_frames": sum(int(x) for x in _DROP_RE.findall(text)),
        "stalled": "Couldn't transfer any bytes" in text,
        "total_time_s": float(m_time.group(1)) if m_time else None,
    }


def longest_overrun(stats: dict[str, Any]) -> int | None:
    # longest single overrun in bytes, from the summary or the last second
    if stats["totals"]:
        return stats["totals"]["longest_bytes"]
    per = [r["longest_bytes"] for r in stats["seconds"] if "longest_bytes" in r]
    return max(per) if per else None
