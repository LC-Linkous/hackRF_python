#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_receiver_start.py'
#   Starting a PersistentReceiver before the first read: only when asked for,
#   by settle_secs or start(), and without putting I and Q out of step.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import time

import numpy as np
import pytest

from hackrfpy import HackRF
from hackrfpy.exceptions import HackRFDeviceError, HackRFValueError


def test_not_started_unless_asked_for(stub_device):
    h = stub_device(transfer=dict(stdout_flood=1 << 30))
    with h.open_receiver(1e8, 8e6) as rx:
        time.sleep(0.3)
        assert rx._proc is None
        assert len(rx.read(100)) == 100
        assert rx.settled_samples == 0


@pytest.mark.parametrize("settle", [0, 0.4])
def test_settle_secs_starts_it_on_opening(stub_device, settle):
    h = stub_device(transfer=dict(stdout_flood=1 << 40))
    t0 = time.monotonic()
    with h.open_receiver(1e8, 8e6, settle_secs=settle) as rx:
        assert time.monotonic() - t0 >= settle
        assert rx._proc is not None and rx.is_alive()
        assert (rx.settled_samples > 0) is (settle > 0)
        assert rx.total_samples == 0                # what was dropped isn't counted
        assert len(rx.read(1000)) == 1000


def test_start_by_hand(stub_device):
    h = stub_device(transfer=dict(stdout_flood=1 << 30))
    with h.open_receiver(1e8, 8e6) as rx:
        rx.start()
        proc = rx._proc
        rx.start()                                  # does nothing
        assert proc is not None and rx._proc is proc
        assert len(rx.read(1000)) == 1000


def test_without_with_the_first_read_settles(stub_device):
    h = stub_device(transfer=dict(stdout_flood=1 << 40))
    rx = h.open_receiver(1e8, 8e6, settle_secs=0.2)
    assert rx._proc is None
    rx.read(10)
    assert rx.settled_samples > 0
    rx.close()


@pytest.mark.parametrize("sizes", [(3, 4), (5, 5), (4, 4), (1, 1, 1)])
def test_dropping_keeps_i_and_q_in_step(monkeypatch, sizes):
    # I is always 1 and Q always 2; chunks may end in the middle of a pair
    data = b"\1\2" * 50
    cuts = [0, *np.cumsum(sizes), len(data)]
    chunks = [data[a:b] for a, b in zip(cuts, cuts[1:])]
    clock = iter([0.0, *[0.0] * (len(sizes) - 1), 9.0, 9.0])
    h = HackRF()
    monkeypatch.setattr(h, "_run", lambda *a, **k: iter(chunks))
    monkeypatch.setattr("hackrfpy._receiver.time.monotonic", lambda: next(clock, 9.0))
    rx = h.open_receiver(1e8, 8e6, settle_secs=1)
    rx.start()
    iq = rx.read(1000)
    assert rx.settled_samples > 0
    assert rx.settled_samples + len(iq) == 50
    assert np.allclose(iq, (1 + 2j) / 128)


def test_no_board_is_reported_on_opening(stub_device):
    h = stub_device(transfer=dict(
        exit_code=1, stderr_lines=["hackrf_open() failed: not found (-5)"]))
    rx = h.open_receiver(1e8, 8e6, settle_secs=0)
    with pytest.raises(HackRFDeviceError, match="not found"):
        with rx:
            pytest.fail("opened")
    assert rx._closed


@pytest.mark.parametrize("bad", [-1, float("nan"), 1e9])
def test_bad_settle_secs(bad):
    with pytest.raises(HackRFValueError, match="settle_secs"):
        HackRF().open_receiver(1e8, 8e6, settle_secs=bad)
