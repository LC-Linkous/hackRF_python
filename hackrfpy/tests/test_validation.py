#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_validation.py'
#   The validation envelope + mode machine. No device needed.
#
#
#   Author(s): Lauren Linkous
#   Last Update: December 22, 2026
##--------------------------------------------------------------------\

import pytest

from hackrfpy import HackRF, constants as C
from hackrfpy.exceptions import HackRFValueError, HackRFModeError


def test_gain_snaps_down():
    h = HackRF()
    assert h._snap_gain("lna", 30, C.LNA_GAIN) == 24      # 8 dB steps, round down
    assert h._snap_gain("vga", 21, C.VGA_GAIN) == 20      # 2 dB steps
    assert h._snap_gain("lna", 100, C.LNA_GAIN) == 40     # clamps to max


def test_hard_range_rejects_typo():
    h = HackRF()
    # 60 GHz instead of 6 GHz -> reject by default
    with pytest.raises(HackRFValueError):
        h._check_hard_range("frequency", 60e9, C.FREQ_MIN_HZ, C.FREQ_MAX_HZ)


def test_force_downgrades_to_warning():
    h = HackRF()
    h.allow_out_of_spec = True
    # no raise when forced
    assert h._check_hard_range("frequency", 60e9, C.FREQ_MIN_HZ, C.FREQ_MAX_HZ)


def test_baseband_auto_and_snap():
    h = HackRF()
    bw = h._auto_baseband(8e6)               # ~0.75*8M = 6M -> supported 6M
    assert bw == 6_000_000
    assert h._auto_baseband(8e6, 5.4e6) in C.BASEBAND_FILTER_BW_HZ


def test_tx_ceiling_rejects():
    h = HackRF()
    with pytest.raises(HackRFValueError):
        h.validate_tx(433.92e6, 8e6, C.TX_VGA_CEILING_DB + 5, False)


def test_mode_gate_blocks_tx_in_rx():
    h = HackRF()
    assert h.mode == C.MODE_RX
    with pytest.raises(HackRFModeError):
        h.require_mode(C.MODE_TX)


def test_mode_switch_allows_tx(capsys):
    h = HackRF()
    h.set_mode(C.MODE_TX)                     # prints the safety banner
    out = capsys.readouterr().out
    assert "TX MODE ARMED" in out
    h.require_mode(C.MODE_TX)                 # no raise now


@pytest.mark.parametrize("rate, bw", [
    (2e6, 1.75e6), (3e6, 1.75e6), (4e6, 2.5e6), (8e6, 6e6), (10e6, 7e6),
    (12.5e6, 9e6), (15e6, 10e6), (16e6, 12e6), (20e6, 15e6)])
def test_auto_filter_rounds_down_like_libhackrf(rate, bw):
    # hackrf_compute_baseband_filter_bw(0.75 * rate)
    assert HackRF()._auto_baseband(rate) == bw


def test_a_filter_is_never_wider_than_asked_for(caplog):
    h = HackRF()
    assert h._auto_baseband(20e6, 11.9e6) == 10e6
    assert "11.9 -> 10 MHz" in caplog.text
    caplog.clear()
    assert h._auto_baseband(20e6, 12e6) == 12e6 and caplog.text == ""
    assert h._auto_baseband(20e6, 20) == 1.75e6         # MHz typed for Hz
    assert "1.75 MHz" in caplog.text
