#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_sweep_ranges.py'
#   Several ranges in one hackrf_sweep run: sweep(extra_ranges=) and
#   monitor_frequencies(split_ranges=True). No device; test_real_tool.py runs
#   the same against the real hackrf_sweep.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import itertools

import pytest

from hackrfpy import HackRF, cli
from hackrfpy import constants as C
from hackrfpy.exceptions import HackRFValueError


@pytest.fixture
def ran(monkeypatch):
    h, calls = HackRF(), []

    def run(argv, **k):
        calls.append([str(a) for a in argv])
        return (x for x in ())
    monkeypatch.setattr(h, "_run", run)
    return h, calls


def _ranges(argv):
    return [argv[i + 1] for i, a in enumerate(argv) if a == "-f"]


def test_extra_ranges_reach_the_tool_in_order(ran):
    h, calls = ran
    list(h.sweep(430e6, 440e6, extra_ranges=[(88e6, 108e6), (2400e6, 2480e6)]))
    assert _ranges(calls[0]) == ["430:440", "88:108", "2400:2480"]
    assert h.last_params["ranges"][1] == (88e6, 108e6)
    list(h.sweep(430e6, 440e6))
    assert _ranges(calls[1]) == ["430:440"] and "ranges" not in h.last_params


@pytest.mark.parametrize("extra, why", [
    ([(100e6, 110e6)], "overlap"),          # 88:98 becomes 88:108
    ([(70e6, 89e6)], "overlap"),
    ([(98e6, 7e9)], "f_max"),
    ([(300e6, 200e6)], "f_min must be"),
    ([(i * 100e6, i * 100e6 + 1e6) for i in range(2, 12)], "at most 10"),
])
def test_ranges_the_tool_would_get_wrong(ran, extra, why):
    h, calls = ran
    with pytest.raises(HackRFValueError, match=why):
        h.sweep(88e6, 98e6, extra_ranges=extra)
    assert calls == []


def test_ranges_may_touch(ran):
    h, calls = ran
    list(h.sweep(88e6, 98e6, extra_ranges=[(108e6, 118e6)]))
    assert _ranges(calls[0]) == ["88:98", "108:118"]


def test_split_is_off_unless_asked_for(ran):
    h, calls = ran
    h.monitor_frequencies([98e6, 915e6])
    h.monitor_frequencies([915e6, 98e6], split_ranges=True)
    assert _ranges(calls[0]) == ["96:917"]
    assert _ranges(calls[1]) == ["96:100", "913:917"]


@pytest.mark.parametrize("freqs, span, expected", [
    ([98e6], 2e6, [(96, 100)]),
    ([98e6, 105e6], 2e6, [(96, 107)]),                 # one 20 MHz step anyway
    ([98e6, 118e6], 2e6, [(96, 100), (116, 120)]),     # just far enough
    ([98e6, 117e6], 2e6, [(96, 119)]),
    ([1.5e6, 5.9995e9], 2e6, [(1, 4), (5997, 6000)]),
    ([100e6], 0, [(100, 101)]),
])
def test_ranges_around(freqs, span, expected):
    assert HackRF._ranges_around(freqs, span) == expected


def test_ranges_around_never_overlap_and_cover_everything():
    # including more frequencies than the tool has ranges for
    for n, step, span in itertools.product((3, 11, 12, 40), (7e6, 21.3e6, 45e6, 140e6), (1e6, 9e6)):
        freqs = [30e6 + i * step + (i % 5) * 3e6 for i in range(n)]
        r = HackRF._ranges_around(reversed(freqs), span)
        assert len(r) <= C.SWEEP_MAX_RANGES
        assert all(HackRF._swept_to(*a) <= b[0] for a, b in zip(r, r[1:]))
        assert all(any(a * 1e6 <= f - span and f + span <= b * 1e6 for a, b in r) for f in freqs)


def test_split_updates_hold_every_frequency(stub_device):
    def row(low, db):
        return f"2026-06-10, 12:00:00, {low}, {low + 5_000_000}, 1000000.00, 20, " + db
    one = [row(96_000_000, "-50, -51, -20, -52, -53"), row(106_000_000, "-60, -60, -60, -60, -60"),
           row(913_000_000, "-50, -51, -30, -52, -53")]
    h = stub_device(sweep=dict(stdout_lines=one * 3))
    assert h.monitor_frequencies([98e6, 915e6], split_ranges=True) == [
        {98e6: -20.0, 915e6: -30.0}] * 3


def test_hrf_monitor_split_ranges(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    seen = []
    monkeypatch.setattr(cli.HackRF, "monitor_frequencies",
                        lambda self, f, **k: seen.append(k["split_ranges"]))
    for extra in ([], ["--split-ranges"]):
        app = cli.HackRFCLI(["monitor", "98M", "915M", *extra])
        app.main(app.getArgs())
    assert seen == [False, True]
