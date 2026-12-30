#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_forwarding.py'
#   What is asked for is what reaches the tool: complete command lines, each
#   hrf option, limits, and the shutdown paths. Written from mutation testing:
#   each test here fails for a breakage that the other tests let pass. No device.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from hackrfpy import HackRF, cli, constants as C, core, read_sigmf_meta
from hackrfpy.exceptions import (
    HackRFDeviceError, HackRFEnvironmentError, HackRFModeError, HackRFValueError)


# ---------------------------------------------------------------------------
# exact command lines: every value distinct, so a swap or a drop shows
# ---------------------------------------------------------------------------
RX = ["-f", "100000000", "-s", "10000000", "-l", "24", "-g", "34", "-a", "1", "-b", "5000000",
      "-p", "0"]
TX = ["-f", "100000000", "-s", "10000000", "-x", "7", "-a", "1", "-b", "5000000",
      "-p", "0"]
SW = ["-f", "88:109", "-l", "24", "-g", "34", "-a", "1", "-p"]
rx_k = dict(lna=24, vga=34, amp=True, baseband_bw=5e6)
tx_k = dict(txvga=7, amp=True, baseband_bw=5e6)
sw_k = dict(lna=24, vga=34, amp=True, bias_tee=True, bin_width=250e3, num_sweeps=3)


@pytest.fixture
def ran(monkeypatch):
    """h, calls: every _run call as (argv strings, keywords); nothing is launched."""
    h, calls = HackRF(tools_dir="/nonexistent"), []

    def run(argv, **k):
        calls.append(([str(a) for a in argv], k))
        return (x for x in ()) if k.get("mode") == "stream" else ("", "", 0)
    monkeypatch.setattr(h, "_run", run)
    monkeypatch.setattr(h, "detect", lambda: {})
    return h, calls


@pytest.mark.parametrize("call, argv", [
    (lambda h, t: h.capture(100e6, 10e6, num_samples=50, out=str(t / "o.iq"), sigmf=False, **rx_k),
     ["transfer", "-r", "OUT/o.iq", *RX, "-n", "50"]),
    (lambda h, t: list(h.sweep(88e6, 108.5e6, one_shot=True, **sw_k)),
     ["sweep", *SW, "1", "-w", "250000", "-1", "-N", "3"]),
    (lambda h, t: list(h.sweep_passes(88e6, 108.5e6, **sw_k)),
     ["sweep", *SW, "1", "-w", "250000", "-N", "3"]),
    (lambda h, t: h.sweep_to_file(88e6, 108.5e6, "s.csv", one_shot=True, **sw_k),
     ["sweep", *SW, "1", "-r", "s.csv", "-w", "250000", "-1", "-N", "3"]),
    (lambda h, t: h.monitor_frequencies([90e6, 107e6], span_hz=2e6, lna=24, vga=34, amp=True),
     ["sweep", *SW, "0"]),
], ids=["capture", "sweep", "sweep_passes", "sweep_to_file", "monitor"])
def test_receive_argv(ran, tmp_path, call, argv):
    h, calls = ran
    call(h, tmp_path)
    assert calls[-1][0] == [a.replace("OUT/o.iq", str(tmp_path / "o.iq")) for a in argv]


def test_receiver_argv_and_read_size(monkeypatch):
    h, calls = HackRF(tools_dir="/nonexistent"), []

    def run(argv, **k):
        calls.append(([str(a) for a in argv], k))
        return iter([b"\x01\x02" * 50])
    monkeypatch.setattr(h, "_run", run)
    with h.open_receiver(100e6, 10e6, read_samples=4096, lna=30, vga=35, amp=True,
                         baseband_bw=5.1e6) as rx:       # snapped: 24, 34, 5 MHz
        rx.read(20)
        rx.read(20)
        assert rx.total_samples == 40
    assert calls[0][0] == ["transfer", "-r", "-", *RX]
    assert calls[0][1]["read_samples"] == 4096
    with pytest.raises(HackRFValueError):
        h.open_receiver(100e6, 50e6).read(1)             # out of range


@pytest.mark.parametrize("call, argv, mode, duration", [
    (lambda h, s: h.transmit(100e6, 10e6, s, num_samples=9, **tx_k),
     ["transfer", "-t", "SRC", *TX, "-n", "9"], "blocking", None),
    (lambda h, s: h.transmit(100e6, 10e6, s, duration=2.5, **tx_k),
     ["transfer", "-t", "SRC", *TX], "timed", 2.5),
    (lambda h, s: h.transmit_cw(100e6, 10e6, amplitude=5, duration=2.5, **tx_k),
     ["transfer", "-c", "5", *TX], "timed", 2.5),
    (lambda h, s: h.transmit_cw(100e6, 10e6, amplitude=5, max_duration=1.5, **tx_k),
     ["transfer", "-c", "5", *TX], "timed", 1.5),
])
def test_transmit_argv(ran, tmp_path, call, argv, mode, duration):
    h, calls = ran
    src = tmp_path / "s.iq"
    src.write_bytes(b"\0\1" * 9)
    h.set_mode("tx")
    call(h, str(src))
    assert calls[0][0] == [str(src) if a == "SRC" else a for a in argv]
    assert calls[0][1]["mode"] == mode and calls[0][1].get("duration") == duration


@pytest.mark.parametrize("kw", [dict(txvga=48), dict(freq=7e9), dict(freq=0.5e6),
                                dict(sample_rate=21e6), dict(sample_rate=1e6)])
def test_transmit_limits_apply_to_both_calls(ran, tmp_path, kw):
    h, calls = ran
    src = tmp_path / "s.iq"
    src.write_bytes(b"\0\1")
    h.set_mode("tx")
    a = {"freq": 100e6, "sample_rate": 8e6, **kw}
    with pytest.raises(HackRFValueError):
        h.transmit(source=str(src), **a)
    with pytest.raises(HackRFValueError):
        h.transmit_cw(duration=1, **a)
    assert not calls


def test_transmit_amp_can_be_forbidden(ran, monkeypatch):
    h, calls = ran
    monkeypatch.setattr(C, "TX_AMP_ALLOWED", False)
    h.set_mode("tx")
    with pytest.raises(HackRFValueError, match="amplifier disabled"):
        h.transmit_cw(100e6, 8e6, duration=1, amp=True)
    assert not calls


# ---------------------------------------------------------------------------
# limits
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("freq, rate, ok", [
    (1e6, 8e6, True), (6e9, 20e6, True), (100e6, 2e6, True),
    (0.999e6, 8e6, False), (6.001e9, 8e6, False), (100e6, 1.999e6, False), (100e6, 20.1e6, False)])
def test_receive_limits(freq, rate, ok):
    if ok:
        HackRF().validate_rx(freq, rate, 16, 20)
    else:
        with pytest.raises(HackRFValueError):
            HackRF().validate_rx(freq, rate, 16, 20)


def test_gain_ends_and_negative():
    h = HackRF()
    assert h.validate_rx(1e8, 8e6, 40, 62)[2:] == (40, 62)
    assert h.validate_rx(1e8, 8e6, -8, -2)[2:] == (0, 0)


def test_filter_wider_than_the_rate_warns(caplog):
    HackRF()._auto_baseband(8e6, 20e6)
    assert "exceeds sample rate" in caplog.text


def test_capture_and_sweep_edges_need_rx_mode_and_order(ran, tmp_path):
    h, calls = ran
    with pytest.raises(HackRFValueError, match="f_min must be"):
        h.sweep_to_file(108e6, 88e6, "x.csv")
    h.set_mode("tx")
    with pytest.raises(HackRFModeError):
        h.capture(100e6, 8e6, num_samples=5, out=str(tmp_path / "a.iq"))
    assert not calls


@pytest.mark.parametrize("bound", [dict(num_samples=8_000_000), dict(duration=1.0)])
def test_disk_guard(ran, tmp_path, monkeypatch, bound):
    h, calls = ran                                        # 16 MB wanted, 16.5 MB free: over 95 %
    monkeypatch.setattr(core.shutil, "disk_usage", lambda p: SimpleNamespace(free=16.5e6))
    with pytest.raises(HackRFEnvironmentError):
        h.capture(100e6, 8e6, out=str(tmp_path / "a.iq"), **bound)
    assert not calls
    monkeypatch.setattr(core.shutil, "disk_usage", lambda p: SimpleNamespace(free=17e6))
    assert h.estimate_capture(8e6, **bound)["total_bytes"] == 16_000_000


# ---------------------------------------------------------------------------
# process handling
# ---------------------------------------------------------------------------
def _track(monkeypatch):
    procs, real = [], subprocess.Popen

    def popen(args, *a, **k):
        args = list(args)
        if args[0].lower().endswith(".bat"):              # one process, like the real .exe
            args[:1] = [sys.executable, args[0][:-4] + ".py"]
        procs.append(real(args, *a, **k))
        return procs[-1]
    monkeypatch.setattr(core.subprocess, "Popen", popen)
    return procs


@pytest.mark.parametrize("powered", [False, True])
def test_closing_a_stream_leaves_no_child(stub_device, monkeypatch, caplog, powered):
    # test_stream_teardown.py only times this; a teardown that gives up passes there
    h = stub_device(transfer=dict(stdout_flood=1 << 40, ignore_interrupt=True))
    procs = _track(monkeypatch)
    gen = h._run(["transfer", "-r", "-", *(["-p", 1] if powered else [])], mode="stream")
    next(gen)
    gen.close()
    alive = procs[0].poll() is None
    procs[0].kill()
    assert not alive
    # we had to kill it: say so, but only if there was power to worry about
    if powered or sys.platform != "win32":
        assert ("may still be ON" in caplog.text) is powered


def test_sweep_close_reaps_the_child_at_once(stub_device, monkeypatch):
    row = "2026-06-10, 12:00:00, 88000000, 93000000, 1000000.00, 8192, -70.00"
    h = stub_device(sweep=dict(stdout_lines=[row], idle=True))
    procs, real, held = _track(monkeypatch), h._run, []

    def run(*a, **k):
        held.append(real(*a, **k))                        # so GC can't do sweep()'s job
        return held[-1]
    monkeypatch.setattr(h, "_run", run)
    rows = h.sweep(88e6, 93e6)
    next(rows)
    rows.close()
    alive = procs[0].poll() is None
    held[0].close()
    assert not alive


def test_timed_run_lasts_as_long_as_asked(stub_device):
    h = stub_device(transfer=dict(idle=True))
    t0 = time.monotonic()
    h._run(["transfer", "-t", "x"], mode="timed", duration=2.0)
    assert 2.0 <= time.monotonic() - t0 < 4.0
    with pytest.raises(HackRFValueError, match="duration"):
        h._run(["transfer", "-t", "x"], mode="timed")


def test_timed_run_ends_a_deaf_child(stub_device, monkeypatch):
    h = stub_device(transfer=dict(idle=True, ignore_interrupt=True))
    procs = _track(monkeypatch)
    real = h._sigint_and_reap
    monkeypatch.setattr(h, "_sigint_and_reap", lambda p: real(p, grace=0.5))
    t0 = time.monotonic()
    h._run(["transfer", "-t", "x"], mode="timed", duration=1.5)
    assert time.monotonic() - t0 < 10 and procs[0].poll() is not None


def test_ctrl_c_in_a_capture_stops_the_tool_and_is_passed_on(stub_device, monkeypatch):
    h = stub_device(transfer=dict(idle=True))
    real, seen = subprocess.Popen, []

    class Popen(real):
        def communicate(self, *a, **k):
            if not seen:
                seen.append(self)
                raise KeyboardInterrupt
            return super().communicate(*a, **k)
    monkeypatch.setattr(core.subprocess, "Popen", Popen)
    with pytest.raises(KeyboardInterrupt):
        h._run(["transfer", "-r", "x"], mode="blocking")
    alive = seen[0].poll() is None
    seen[0].kill()
    assert not alive


def test_busy_after_data_is_an_error_not_a_restart(stub_device, monkeypatch):
    # a restart would splice two recordings together
    h = stub_device(transfer=dict(emit_bytes=[1, 2] * 100, exit_code=1,
                                  stderr_lines=["hackrf_open() failed: Resource busy (-1000)"]))
    h.busy_backoff = 0.01
    procs = _track(monkeypatch)
    with pytest.raises(HackRFDeviceError, match="busy"):
        list(h.capture(100e6, 8e6, to_stdout=True))
    assert len(procs) == 1


def test_busy_retry_waits_longer_each_time(stub_device, monkeypatch, caplog):
    h = stub_device(operacake=dict(busy_fails=3))
    waits = []
    monkeypatch.setattr(core.time, "sleep", waits.append)
    h.operacake("-l")
    assert [w for w in waits if w >= 0.25] == [0.25, 0.5, 1.0]
    assert caplog.text.count("device busy") == 3


def test_transmit_handles_cannot_opt_out_of_the_backstop(stub_device, tmp_path):
    h = stub_device(transfer=dict(idle=True))
    h.backstop_rx = False
    h.set_mode("tx")
    src = tmp_path / "s.iq"
    src.write_bytes(b"\0\1")
    for p in (h.transmit(1e8, 8e6, str(src), repeat=True), h.transmit_cw(1e8, 8e6)):
        live = p in core._LIVE
        p.stop()
        assert live


@pytest.mark.skipif(sys.platform == "win32", reason="terminate() can't be ignored there")
def test_stop_kills_a_child_that_ignores_terminate():
    p = subprocess.Popen([sys.executable, "-c",
                          "import signal,time\nfor s in (2, 15): signal.signal(s, signal.SIG_IGN)\n"
                          "print('up', flush=True)\ntime.sleep(60)"], stdout=subprocess.PIPE)
    assert p.stdout.readline() == b"up\n"
    core._Process(p, HackRF()).stop(grace=0.3)
    alive = p.poll() is None
    p.kill()
    assert not alive


# ---------------------------------------------------------------------------
# receive details
# ---------------------------------------------------------------------------
def test_receiver_callback_stops_at_the_bound(monkeypatch):
    h, seen = HackRF(), []
    monkeypatch.setattr(h, "_run", lambda *a, **k: iter([b"\1\2" * 10] * 5))
    with h.open_receiver(1e8, 8e6) as rx:
        assert rx.callback(lambda iq, n: seen.append(n), max_samples=20) == 20
    assert seen == [10, 20]


def test_capture_callback_stops_at_max_blocks(monkeypatch):
    h, seen = HackRF(), []
    monkeypatch.setattr(h, "_run", lambda *a, **k: iter([b"\1\2" * 10] * 5))
    h.capture_callback(1e8, 8e6, lambda iq, n: seen.append(n), max_blocks=2)
    assert seen == [0, 10]


def test_segments_keep_antenna_power(ran, tmp_path, monkeypatch):
    h, calls = ran
    left = [1, 1]

    def est(*a, **k):
        if not left:
            raise KeyboardInterrupt
        left.pop()
    monkeypatch.setattr(h, "estimate_capture", est)
    h.capture(1e8, 8e6, segment_secs=0.001, bias_tee=True, sigmf=False, out=str(tmp_path / "s.iq"))
    assert len(calls) == 2
    assert all(a[a.index("-p") + 1] == "1" and a[a.index("-n") + 1] == "8000" for a, _ in calls)


def test_sidecar_holds_what_was_used(ran, tmp_path):
    h, _ = ran
    out = str(tmp_path / "a.iq")
    h.capture(100e6, 10e6, duration=0.01, out=out, lna=30, vga=34, amp=True, baseband_bw=5e6)
    m = read_sigmf_meta(out)
    g = m["global"]
    assert (g["core:sample_rate"], m["captures"][0]["core:frequency"]) == (10e6, 100e6)
    assert (g["hackrf:lna_gain_db"], g["hackrf:vga_gain_db"]) == (24, 34)
    assert g["hackrf:amp_enabled"] is True
    assert g["hackrf:baseband_filter_bw_hz"] == 5_000_000


def test_from_device_keeps_the_serial(stub_device):
    h = stub_device(info=dict(stdout_lines=["Found HackRF", "Index: 0", "Serial number: 00ab",
                                             "Board ID Number: 2 (HackRF One)"]))
    assert HackRF.from_device(tools_dir=h.tools_dir, serial="00ab").serial == "00ab"


def test_monitor_ends_after_its_duration(monkeypatch):
    h = HackRF()

    row = "2026-06-10, 12:00:00, 88000000, 93000000, 1000000.00, 8192, -70, -71, -72, -73, -74"

    def forever(*a, **k):
        for _ in range(500):
            time.sleep(0.01)
            yield row
    monkeypatch.setattr(h, "_run", forever)
    assert 1 <= len(h.monitor_frequencies([90e6], duration=0.3)) < 200


def test_sweep_row_keeps_its_own_bin_width():
    r = HackRF.parse_sweep_line("2026-06-10, 12:00:00, 88000000, 88500000, 100000.00, 8192, -1, -2")
    assert r["bin_width"] == 100_000 and r["num_samples"] == 8192 and r["hz_high"] == 88_500_000


# ---------------------------------------------------------------------------
# hrf: each option reaches the library call
# ---------------------------------------------------------------------------
@pytest.fixture
def lib(monkeypatch, tmp_path):
    """Runs `hrf ...`; returns {method: keywords} for what it called."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cli.write_mode("tx")
    seen, made = {}, []
    real = cli.HackRF

    class H(real):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            made.append(self)
    for m in ("capture", "transmit", "transmit_cw", "sweep", "sweep_to_file",
              "monitor_frequencies", "capture_stream"):
        def f(self, *a, _m=m, **k):
            seen[_m] = (a, k)
            if _m == "capture_stream":
                import contextlib
                return contextlib.nullcontext([])
            return None
        setattr(H, m, f)
    monkeypatch.setattr(cli, "HackRF", H)

    def run(*argv):
        seen.clear()
        app = cli.HackRFCLI(list(argv))
        app.main(app.getArgs())
        return {**seen, "h": made[-1]}
    return run


COMMON = ["-l", "24", "-g", "34", "-a", "--bias-tee"]
GAINS = dict(lna=24, vga=34, amp=True, bias_tee=True)


def _has(got, want):
    assert {k: got[1].get(k, "MISSING") for k in want} == want


def test_hrf_rx_options(lib):
    r = lib("rx", "-f", "100M", "-s", "10M", "-n", "5", "-d", "2", "--bw", "5M", "--segment", "3",
            "--no-sigmf", *COMMON)
    _has(r["capture"], {**GAINS, "num_samples": 5, "duration": 2.0, "baseband_bw": 5e6,
                        "segment_secs": 3.0, "sigmf": False})
    assert r["capture"][0] == (100e6, 10e6)
    assert lib("rx", "-f", "100M", "-n", "5")["capture"][1]["sigmf"] is True


def test_hrf_rx_to_stdout_options(lib, monkeypatch):
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(
        buffer=SimpleNamespace(write=len, flush=lambda: None)))
    r = lib("rx", "-f", "100M", "-n", "5", "--bw", "5M", "-o", "-", *COMMON)
    _has(r["capture_stream"], {**GAINS, "num_samples": 5, "baseband_bw": 5e6})


def test_hrf_rx_preset_uses_the_centre(lib):
    assert lib("rx", "--preset", "ads-b", "-n", "5")["capture"][0] == (1090e6, 8e6)


def test_hrf_tx_options(lib):
    r = lib("tx", "f.iq", "-f", "100M", "-s", "10M", "-x", "7", "-a", "--bias-tee", "--bw", "5M",
            "-R", "-n", "9", "-d", "2", "--max-duration", "4")
    _has(r["transmit"], dict(txvga=7, amp=True, bias_tee=True, baseband_bw=5e6, repeat=True,
                             num_samples=9, duration=2.0, max_duration=4.0))
    r = lib("tx", "--cw", "-f", "100M", "-x", "7", "-a", "--bias-tee", "--bw", "5M", "-d", "2",
            "--max-duration", "4", "--cw-amplitude", "3")
    _has(r["transmit_cw"], dict(txvga=7, amp=True, bias_tee=True, baseband_bw=5e6, amplitude=3,
                                duration=2.0, max_duration=4.0))
    assert lib("tx", "--cw", "-f", "100M", "-d", "2")["transmit_cw"][1]["amplitude"] == 64


def test_hrf_sweep_and_monitor_options(lib):
    a = ["sweep", "--f-min", "88M", "--f-max", "108M", "-w", "250k", "-1", "-N", "3", *COMMON]
    want = {**GAINS, "bin_width": 250e3, "one_shot": True, "num_sweeps": 3}
    _has(lib(*a)["sweep"], want)
    _has(lib(*a, "-o", "x")["sweep_to_file"], want)
    r = lib("monitor", "100M", "--span", "3M", "-d", "9", *COMMON)
    _has(r["monitor_frequencies"], {**GAINS, "span_hz": 3e6, "duration": 9.0})


def test_hrf_force_and_serial(lib):
    r = lib("rx", "-f", "100M", "-n", "5", "--force", "--serial", "ab")["h"]
    assert r.allow_out_of_spec is True and r.serial == "ab"
    assert lib("rx", "-f", "100M", "-n", "5")["h"].allow_out_of_spec is False


@pytest.mark.parametrize("exc", [HackRFValueError, HackRFModeError, HackRFDeviceError,
                                 HackRFEnvironmentError])
def test_hrf_exit_codes(monkeypatch, capsys, exc):
    want = {HackRFValueError: 2, HackRFModeError: 3, HackRFDeviceError: 4,
            HackRFEnvironmentError: 5}

    def boom(*a):
        raise exc("reason")
    monkeypatch.setattr(cli.HackRFCLI, "main", boom)
    monkeypatch.setattr(sys, "argv", ["hrf", "info"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == want[exc] and "error: reason" in capsys.readouterr().err


def test_hrf_sweep_prints_the_rows_it_got(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    row = "2026-06-10, 12:00:00.000000, 88000000, 88500000, 100000.00, 8192, -71.23, -70.10"
    monkeypatch.setattr(cli.HackRF, "_run", lambda *a, **k: (x for x in [row]))
    app = cli.HackRFCLI(["sweep", "--f-min", "88M", "--f-max", "89M"])
    app.main(app.getArgs())
    assert capsys.readouterr().out.strip() == row


def test_longest_overrun_is_reported(stub_device, tmp_path, caplog):
    s = ("Transfer statistics:\n9 bytes transferred by M0\n9 bytes transferred by M4\n"
         "3 overruns, longest 16384 bytes")
    h = stub_device(transfer=dict(help_text="[-B]", write_samples=10, stderr_lines=s.split("\n")))
    out = str(tmp_path / "a.iq")
    h.capture(1e8, 8e6, num_samples=10, out=out, buffer_stats=True)
    assert "longest 16384 bytes" in caplog.text
    assert read_sigmf_meta(out)["global"]["hackrf:longest_overrun_bytes"] == 16384


def test_firmware_year_boundary():
    h = HackRF()
    assert h.features("2020.12.1")["stdout_streaming"] is False
    assert h.features("2021.03.1")["stdout_streaming"] is True


def test_open_ended_hrf_rx_stops_the_tool(stub_device, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    h = stub_device(transfer=dict(stdout_lines=["started"], idle=True), info={})
    procs = _track(monkeypatch)
    ticks = []

    def ctrl_c(s):
        ticks.append(s)
        if len(ticks) > 1:
            raise KeyboardInterrupt
    monkeypatch.setattr(cli, "time", SimpleNamespace(sleep=ctrl_c))
    app = cli.HackRFCLI(["--tools-dir", h.tools_dir, "rx", "-f", "100M", "--no-sigmf",
                         "-o", str(tmp_path / "a.iq")])
    app.main(app.getArgs())
    alive = procs[0].poll() is None
    procs[0].kill()
    assert not alive and not list(tmp_path.glob("*.sigmf-meta"))


def test_amp_is_off_unless_asked_for(ran, tmp_path):
    h, calls = ran
    src = tmp_path / "s.iq"
    src.write_bytes(b"\0\1")
    h.capture(1e8, 8e6, num_samples=1, out=str(tmp_path / "o.iq"), sigmf=False)
    list(h.sweep(88e6, 108e6))
    h.sweep_to_file(88e6, 108e6, "x")
    h.set_mode("tx")
    h.transmit(1e8, 8e6, str(src))
    h.transmit_cw(1e8, 8e6, duration=1)
    assert [a[a.index("-a") + 1] for a, _ in calls] == ["0"] * 5


def test_banner_only_on_the_switch(capsys):
    h = HackRF()
    h.set_mode("tx")
    h.set_mode("tx")
    assert capsys.readouterr().out.count("TX MODE ARMED") == 1


def test_antenna_check_is_told_whether_we_stopped_it(stub_device, monkeypatch):
    # Windows needs this: there a tool we terminated just exits with 1
    h = stub_device(transfer=dict(emit_bytes=[1, 2] * 100, idle=True))
    told = []
    monkeypatch.setattr(h, "_check_antenna_off", lambda tool, rc, stopped: told.append(stopped))
    for power in (True, False):
        with h.open_receiver(1e8, 8e6, bias_tee=power) as rx:
            rx.read(10)
    assert told == [True]                                   # and not asked without power


def test_closing_the_repair_closes_what_it_wraps():
    from hackrfpy._newlines import NewlineRepair, repaired
    closed = []

    def inner():
        try:
            yield b"ab"
        finally:
            closed.append(1)
    held = inner()                                          # so GC can't do it
    gen = repaired(held, NewlineRepair(False))
    next(gen)
    gen.close()
    assert closed == [1]


def test_sidecar_time_is_converted_to_utc(tmp_path):
    from datetime import datetime, timedelta, timezone

    from hackrfpy import write_sigmf_meta
    t = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=-5)))
    p = str(tmp_path / "a.iq")
    write_sigmf_meta(p, 1e8, 8e6, start_time=t)
    assert read_sigmf_meta(p)["captures"][0]["core:datetime"] == "2026-01-01T17:00:00Z"
