#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_bugfixes.py'
#   Regression tests for the 2026-06-10 bug-fix pass. Each test pins one
#   fixed behavior. No device or hackrf-tools needed.
#
#
#   Author(s): Lauren Linkous
#   Last Update: December 22, 2026
##--------------------------------------------------------------------\

import numpy as np
import pytest

from hackrfpy import HackRF, load_iq
from hackrfpy.exceptions import HackRFValueError


# bug 1 (`hrf rx --preset` died in argparse because -f was required) is pinned
# by test_cli.py: test_rx_preset_supplies_frequency and
# test_rx_without_freq_or_preset_raises, which run against stub binaries.


# ---- bug 4: print_cmd dry runs now uniformly return None ----
def test_print_cmd_returns_none(stub_device, capsys):
    h = stub_device(info={}, transfer={})      # resolvable, never run
    assert h._run(["info"], mode="blocking", print_cmd=True) is None
    capsys.readouterr()
    # open-ended capture dry run must not hand back a fake handle
    assert h.capture(433.92e6, 8e6, print_cmd=True) is None
    # live-stream dry run must not build a generator over a dry-run result
    assert h.capture(433.92e6, 8e6, to_stdout=True, print_cmd=True) is None


# ---- bug 5: odd-length stream chunks must carry over, not drop a byte ----
def test_stream_decode_carries_odd_remainder(monkeypatch):
    h = HackRF()
    # 4 I/Q pairs split at an ODD boundary: dropping the dangling byte would
    # swap I and Q for everything after the split.
    pairs = bytes([1, 2, 3, 4, 5, 6, 7, 8])
    chunks = [pairs[:3], pairs[3:]]

    def fake_run(argv, mode=None, **k):
        assert mode == "stream"
        def g():                     # real generator: has .close(), like _stream
            yield from chunks
        return g()

    monkeypatch.setattr(h, "_run", fake_run)
    monkeypatch.setattr(h, "resolve", lambda key: f"/fake/{key}")
    blocks = list(h.capture(433.92e6, 8e6, to_stdout=True))
    iq = np.concatenate(blocks)
    assert len(iq) == 4
    expect = (np.array([1, 3, 5, 7]) + 1j * np.array([2, 4, 6, 8])) / 128.0
    assert np.allclose(iq, expect.astype(np.complex64))


# ---- new: load_iq is decode_iq's file twin ----
def test_load_iq_matches_decode_iq(tmp_path, fixtures_dir):
    import os
    src = os.path.join(fixtures_dir, "sample.iq")
    h = HackRF()
    via_decode = h.decode_iq(open(src, "rb").read())
    via_load = load_iq(src)
    assert np.array_equal(via_decode, via_load)
    # bounded / offset reads
    assert len(load_iq(src, count=3)) == 3
    assert load_iq(src, count=1, offset_samples=1)[0] == via_decode[1]


# ---- restore_mode: rehydrate without the banner ----
def test_restore_mode_no_banner(capsys):
    h = HackRF()
    h.restore_mode("tx")
    out = capsys.readouterr().out
    assert "TX MODE ARMED" not in out
    assert h.mode == "tx"
    with pytest.raises(HackRFValueError):
        h.restore_mode("nonsense")
