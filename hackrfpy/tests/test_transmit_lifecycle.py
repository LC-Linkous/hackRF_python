#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_transmit_lifecycle.py'
#   Open-ended transmits: transmit(repeat=True) without max_duration, and
#   transmit_cw() without a duration, hand back a handle with the transmitter
#   still running. These check that the handle is live, registered on the
#   atexit backstop, and stopped by the clean interrupt (or escalated and
#   reaped if the child ignores it). Stub binaries only: nothing transmits.
#
#
#   Author(s): Lauren Linkous
#   Last Update: December 22, 2026
##--------------------------------------------------------------------\

import ast
import os
import time

import pytest

from hackrfpy import constants as C
from hackrfpy import core

CLEAN = ("SIGINT", "SIGBREAK")       # the interrupt, not terminate()


def _wait_for_output(proc, needle, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if needle in b"".join(proc._out_chunks):
            return True
        time.sleep(0.05)
    return False


def _signal_seen(marker, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if os.path.exists(marker) and open(marker).read().strip():
            return open(marker).read().strip()
        time.sleep(0.05)
    return None


@pytest.fixture
def tx(stub_device, tmp_path):
    """An armed HackRF whose hackrf_transfer runs until interrupted."""
    def make(**extra):
        spec = dict(stdout_lines=["started"], idle=True,
                    marker=str(tmp_path / "sig"), argv_log=str(tmp_path / "argv"),
                    **extra)
        h = stub_device(transfer=spec)
        h.set_mode(C.MODE_TX)
        src = tmp_path / "sig.iq"
        src.write_bytes(b"\x00\x01" * 64)
        h._src, h._marker, h._argv = str(src), spec["marker"], spec["argv_log"]
        return h
    return make


def _argv(h):
    return [ast.literal_eval(ln) for ln in open(h._argv).read().splitlines()][-1]


@pytest.mark.parametrize("kind", ["repeat", "cw"])
def test_open_ended_transmit_is_live_registered_and_stops_cleanly(tx, caplog, kind):
    h = tx()
    if kind == "repeat":
        proc = h.transmit(433.92e6, 8e6, h._src, repeat=True)
        assert "open-ended repeat transmit" in caplog.text
    else:
        proc = h.transmit_cw(433.92e6, 8e6, amplitude=10)
        assert "open-ended CW transmit" in caplog.text
    try:
        assert _wait_for_output(proc, b"started"), "transmitter never started"
        assert proc.is_alive()
        assert proc in core._LIVE, "TX handle not on the atexit backstop"
        args = _argv(h)
        if kind == "repeat":
            assert "-t" in args and "-R" in args
        else:
            assert args[args.index("-c") + 1] == "10"
        assert "-n" not in args                 # nothing bounds it but stop()
    finally:
        out, err, rc = proc.stop()
    assert not proc.is_alive()
    assert _signal_seen(h._marker) in CLEAN, "not stopped by the clean interrupt"
    assert proc not in core._LIVE


def test_open_ended_transmit_that_ignores_the_interrupt_is_reaped(tx):
    h = tx(ignore_interrupt=True)
    proc = h.transmit(433.92e6, 8e6, h._src, repeat=True)
    assert _wait_for_output(proc, b"started")
    t0 = time.monotonic()
    out, err, rc = proc.stop(grace=0.5)
    assert time.monotonic() - t0 < 10.0         # grace, then terminate/kill
    assert not proc.is_alive()
    assert rc != 0                              # escalated: not the clean path


def test_forgotten_transmit_is_stopped_by_the_atexit_backstop(tx):
    h = tx()
    proc = h.transmit_cw(433.92e6, 8e6)
    assert _wait_for_output(proc, b"started")
    core._stop_all_live()                       # what interpreter exit runs
    assert not proc.is_alive()
    assert _signal_seen(h._marker) in CLEAN


def test_bounded_transmits_hand_back_no_handle(tx):
    # the bounded forms must finish by themselves, not return a live handle
    h = tx()
    res = h.transmit_cw(433.92e6, 8e6, duration=0.3)
    assert isinstance(res, tuple) and len(res) == 3
    assert _signal_seen(h._marker) in CLEAN     # stopped on schedule, cleanly
    assert not [p for p in core._LIVE if p.is_alive()]
