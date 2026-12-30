#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_audit.py'
#   Regression tests for the bugs found in the December 2026 audit. Runs
#   without a device; test_real_tool.py and test_deadman.py have the ones that
#   need the real tool or a killed parent.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import json
import os
import sys

import numpy as np
import pytest

from hackrfpy import HackRF, parse_freq, read_sigmf_meta, write_sigmf_meta
from hackrfpy.exceptions import HackRFDeviceError, HackRFValueError


@pytest.fixture
def recorded(monkeypatch, tmp_path):
    # (argv, mode, duration) of each launch, without launching
    h = HackRF()
    calls = []

    def run(argv, mode="blocking", duration=None, **k):
        calls.append(([str(a) for a in argv], mode, duration))
        return ("", "", 0)
    monkeypatch.setattr(h, "_run", run)
    monkeypatch.setattr(h, "resolve", lambda key: key)
    (tmp_path / "tx.iq").write_bytes(bytes(64))
    return h, calls, str(tmp_path / "tx.iq")


# ---- transmit --------------------------------------------------------------
@pytest.mark.parametrize("bounds, expected", [
    (dict(max_duration=5), 5),
    (dict(max_duration=5, duration=60), 5),
    (dict(max_duration=60, duration=5), 5),
    (dict(max_duration=5, num_samples=10**9), 5),
    (dict(max_duration=5, num_samples=10**9, repeat=True), 5),
    (dict(max_duration=5, repeat=True), 5),
])
def test_max_duration_always_applies(recorded, bounds, expected):
    h, calls, src = recorded
    h.restore_mode("tx")
    h.transmit(100e6, 8e6, src, **bounds)
    if set(bounds) <= {"max_duration", "duration"}:
        h.transmit_cw(100e6, 8e6, **bounds)
    assert calls and all(c[1:] == ("timed", expected) for c in calls)


# ---- "device busy" ---------------------------------------------------------
@pytest.mark.parametrize("text, retries", [
    ("hackrf_open() failed: Resource busy (-1000)\n", 2),
    # a USB fault while running has the same code; running again would
    # overwrite the recording, or transmit the file once more
    ("\nCouldn't transfer any bytes for one second.\n"
     "hackrf_stop_rx() failed: No such device (it may have been disconnected) (-1000)\n", 0),
])
def test_only_a_failed_open_is_retried(monkeypatch, text, retries):
    h = HackRF()
    h.busy_retries, h.busy_backoff = 2, 0
    n = []
    monkeypatch.setattr(h, "resolve", lambda key: key)
    monkeypatch.setattr(h, "_run_once", lambda *a: (n.append(1), (b"", text.encode(), 1, False))[1])
    with pytest.raises(HackRFDeviceError):
        h._run(["transfer", "-r", "x.iq"])
    assert len(n) == 1 + retries


def test_timed_run_that_fails_by_itself_raises(stub_device, tmp_path):
    # e.g. no board: it used to return as if the capture had been made
    h = stub_device(transfer=dict(stderr_lines=["hackrf_open() failed: not found (-5)"],
                                  exit_code=1))
    with pytest.raises(HackRFDeviceError, match="not found"):
        h.capture(100e6, 8e6, duration=20, out=str(tmp_path / "a.iq"))


# ---- counts and numbers ----------------------------------------------------
@pytest.mark.parametrize("n", [0, -1, 0.5, float("nan"), float("inf"), "many"])
def test_counts_must_be_at_least_one(recorded, n):
    h, calls, src = recorded
    with pytest.raises(HackRFValueError):
        h.capture(100e6, 8e6, num_samples=n)
    with pytest.raises(HackRFValueError):
        h.sweep(88e6, 108e6, num_sweeps=n)          # -N 0 would never end
    with pytest.raises(HackRFValueError):
        h.sweep_to_file(88e6, 108e6, "x.csv", num_sweeps=n)
    h.restore_mode("tx")
    with pytest.raises(HackRFValueError):
        h.transmit(100e6, 8e6, src, num_samples=n)
    assert calls == []


def test_segment_too_short_for_a_sample(recorded):
    h, calls, _ = recorded
    with pytest.raises(HackRFValueError):
        h.capture(100e6, 8e6, segment_secs=1e-9)
    assert calls == []


def test_capture_array_takes_a_float_count(stub_device):
    h = stub_device(transfer=dict(honor_n=True))
    assert len(h.capture_array(100e6, 8e6, 1e3)) == 1000


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_frequency_must_be_finite_even_when_forced(bad):
    h = HackRF()
    h.allow_out_of_spec = True
    with pytest.raises(HackRFValueError):
        h.validate_rx(bad, 8e6, 16, 20)
    with pytest.raises(HackRFValueError):
        h.validate_rx(100e6, 8e6, bad, 20)


def test_parse_freq_is_exact():
    assert parse_freq("4.1G") == 4_100_000_000
    assert parse_freq("8.2M") == 8_200_000
    off = [n for n in range(10, 60_000)
           if parse_freq(f"{n // 10}.{n % 10}M") != n * 100_000]
    assert off == []
    for bad in ("abc", "", "M", "1.2.3G"):
        with pytest.raises(HackRFValueError):
            parse_freq(bad)


def test_relative_power_takes_a_numpy_number():
    h = HackRF()
    assert h.relative_power_db(np.float32(-20), lna=16, vga=20, amp=False) == -56.0


# ---- sweep -----------------------------------------------------------------
@pytest.mark.parametrize("per_20mhz", [4004, 8180, 6004])
def test_fine_wide_sweep_is_not_shifted(per_20mhz):
    # hackrf_sweep prints the bin width to 0.01 Hz; added up over 6 GHz that
    # was enough to lose bins or leave a false hole
    k = per_20mhz // 4
    rows = [{"date": "d", "time": "t", "hz_low": i * 5_000_000,
             "hz_high": (i + 1) * 5_000_000, "num_samples": per_20mhz,
             "bin_width": float(f"{20e6 / per_20mhz:.2f}"), "db": [float(i)] * k}
            for i in range(1200)]
    p = next(HackRF.iter_sweep_passes(rows))
    assert p["contiguous"] and p["points"] == 1200 * k
    assert np.array_equal(p["level"], np.repeat(np.arange(1200, dtype=np.float32), k))


def test_monitor_near_the_ends_of_the_range(monkeypatch):
    h = HackRF()
    seen = []
    monkeypatch.setattr(h, "sweep", lambda lo, hi, **k: seen.append((lo, hi)) or
                        (r for r in ()))
    h.monitor_frequencies([1.5e6])
    h.monitor_frequencies([5.999e9])
    h.monitor_frequencies([100e6, 200e6])
    assert seen == [(1e6, 3.5e6), (5.997e9, 6e9), (98e6, 202e6)]
    for bad in ([], [0.5e6], [100e6, 7e9]):
        with pytest.raises(HackRFValueError):
            h.monitor_frequencies(bad)


# ---- segmented capture -----------------------------------------------------
def test_strict_catches_a_short_segment(stub_device, tmp_path):
    h = stub_device(transfer=dict(write_samples=1000), info={})
    with pytest.raises(HackRFDeviceError, match="1000 samples"):
        h.capture(100e6, 8e6, segment_secs=0.01, strict=True,
                  out=str(tmp_path / "s.iq"))


# ---- a board that can't be opened ------------------------------------------
UNOPENED = ["hackrf_info version: 2026.01.3", "Found HackRF", "Index: 0",
            "Serial number: 0000000000000000457863c82f3a1b5f"]


def test_unopened_board_is_reported(stub_device, capsys):
    h = stub_device(info=dict(stdout_lines=UNOPENED, stderr_lines=[
        "hackrf_open() failed: Access denied (insufficient permissions) (-1000)"]),
        transfer={}, sweep={})
    det = h.detect()
    assert not det["ready"] and "Access denied" in det["problem"]
    assert any("Access denied" in p for p in h.preflight()["problems"])
    with pytest.raises(HackRFDeviceError, match="could not be opened"):
        HackRF.from_device(tools_dir=h.tools_dir)


def test_from_device_wants_the_board_asked_for(stub_device, fixtures_dir):
    with open(os.path.join(fixtures_dir, "hackrf_info.txt")) as f:
        h = stub_device(info=dict(stdout_lines=f.read().splitlines()))
    serial = h.info()["boards"][0]["serial_number"]
    assert HackRF.from_device(tools_dir=h.tools_dir, serial=serial[-8:])
    with pytest.raises(HackRFDeviceError, match="deadbeef"):
        HackRF.from_device(tools_dir=h.tools_dir, serial="deadbeef")


def test_features_go_by_the_tools_version_if_it_has_one():
    assert not HackRF().features("2018.01.1", "2024.02.1")["sweep_num_sweeps"]
    assert HackRF().features("git-b1dbb47", "2024.02.1")["sweep_num_sweeps"]


# ---- SigMF -----------------------------------------------------------------
def test_sidecar_names_the_data_file_and_uses_z(tmp_path):
    write_sigmf_meta(str(tmp_path / "a.iq"), 100e6, 8e6)
    meta = read_sigmf_meta(str(tmp_path / "a.iq"))
    assert meta["global"]["core:dataset"] == "a.iq"
    assert meta["captures"][0]["core:datetime"].endswith("Z")
    write_sigmf_meta(str(tmp_path / "b.sigmf-data"), 100e6, 8e6)
    assert "core:dataset" not in read_sigmf_meta(str(tmp_path / "b.sigmf-data"))["global"]


def test_dotted_names_do_not_share_a_sidecar(tmp_path):
    for mhz in (98.1, 98.5):
        write_sigmf_meta(str(tmp_path / f"fm_{mhz}MHz"), mhz * 1e6, 8e6)
    assert read_sigmf_meta(str(tmp_path / "fm_98.1MHz"))["captures"][0][
        "core:frequency"] == 98.1e6
    # a sidecar under the name that 1.3 gave it is still found
    (tmp_path / "old_98.sigmf-meta").write_text(json.dumps({"global": {}}))
    assert read_sigmf_meta(str(tmp_path / "old_98.1MHz")) == {"global": {}}


def test_metadata_that_is_not_json(tmp_path):
    out = str(tmp_path / "a.iq")
    write_sigmf_meta(out, 100e6, 8e6, extra={"my:snr": np.float32(1.5)})
    assert read_sigmf_meta(out)["global"]["my:snr"] == 1.5
    for bad in (object(), float("nan")):
        with pytest.raises(HackRFValueError):
            write_sigmf_meta(out, 100e6, 8e6, extra={"my:x": bad})
    assert read_sigmf_meta(out)["global"]["my:snr"] == 1.5      # left alone


if sys.platform == "win32":
    def test_deadman_release_closes_the_job():
        import ctypes
        from hackrfpy.core import _deadman_release
        k32 = ctypes.windll.kernel32
        job = k32.CreateJobObjectW(None, None)
        _deadman_release(job)
        assert not k32.CloseHandle(job)         # already closed
