#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_bias_tee.py'
#   Antenna port power (`-p`): switched off unless asked for, passed on by every
#   function that offers it, recorded in last_params, and a stream that has it
#   on is shut down so that the tool can switch it off again. No device.
#   test_real_tool.py checks the last part against the real hackrf_transfer.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import ast
import sys

import pytest

from hackrfpy import HackRF, cli
from hackrfpy.exceptions import HackRFValueError

ROWS = ["2026-06-10, 12:00:00.0, 88000000, 93000000, 1000000.00, 20, -70, -71, -72, -73, -74",
        "2026-06-10, 12:00:00.0, 88000000, 93000000, 1000000.00, 20, -70, -71, -72, -73, -74"]


def _open_receiver(h, tmp_path, **k):
    with h.open_receiver(100e6, 8e6, **k) as rx:
        rx.read(100)


def _sweep_stream(h, tmp_path, **k):
    with h.sweep_stream(88e6, 93e6, **k) as rows:
        list(rows)


# every call here launches one tool
CALLS = {
    "open_receiver": _open_receiver,
    "capture": lambda h, t, **k: h.capture(100e6, 8e6, num_samples=100, sigmf=False,
                                           out=str(t / "a.iq"), **k),
    "sweep": lambda h, t, **k: list(h.sweep(88e6, 93e6, **k)),
    "sweep_collect": lambda h, t, **k: h.sweep_collect(88e6, 93e6, **k),
    "sweep_stream": _sweep_stream,
    "sweep_passes": lambda h, t, **k: list(h.sweep_passes(88e6, 93e6, **k)),
    "monitor_frequencies": lambda h, t, **k: h.monitor_frequencies([90e6], **k),
    "sweep_to_file": lambda h, t, **k: h.sweep_to_file(88e6, 93e6, str(t / "a.csv"), **k),
}
TX_CALLS = {
    "transmit": lambda h, t, **k: h.transmit(100e6, 8e6, str(t / "tx.iq"),
                                             num_samples=10, **k),
    "transmit_cw": lambda h, t, **k: h.transmit_cw(100e6, 8e6, duration=5, **k),
}


@pytest.fixture
def seen(monkeypatch, stub_device, tmp_path):
    # the commands as launched, seen at the one place they all go through
    h = stub_device(transfer=dict(emit_bytes=[1, 2] * 2000),
                    sweep=dict(stdout_lines=ROWS))
    (tmp_path / "tx.iq").write_bytes(b"\x00\x01" * 10)
    argvs = []
    run = h._run
    monkeypatch.setattr(h, "_run", lambda argv, **k: (
        argvs.append([str(a) for a in argv]), run(argv, **k))[1])
    return h, argvs


@pytest.mark.parametrize("name", [*CALLS, *TX_CALLS])
@pytest.mark.parametrize("asked", [{"bias_tee": True}, {"bias_tee": False}, {}])
def test_flag_and_record(seen, tmp_path, name, asked):
    h, argvs = seen
    if name in TX_CALLS:
        h.set_mode("tx")
    {**CALLS, **TX_CALLS}[name](h, tmp_path, **asked)
    on = asked.get("bias_tee", False)
    assert len(argvs) == 1
    # an explicit 0 when off: 2026.01 firmware remembers an earlier "on" and
    # applies it again if the tool sends nothing
    assert argvs[0].count("-p") == 1
    assert argvs[0][argvs[0].index("-p") + 1] == ("1" if on else "0")
    assert h.last_params["bias_tee"] is on


def test_print_cmd_shows_it_and_runs_nothing(capsys, stub_device, tmp_path):
    log = tmp_path / "argv.log"
    h = stub_device(sweep=dict(argv_log=str(log)))
    h.sweep(88e6, 108e6, bias_tee=True, print_cmd=True)
    h.sweep_to_file(88e6, 108e6, "x.csv", bias_tee=True, print_cmd=True)
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "hackrf_sweep" in ln]
    assert len(lines) == 2 and all(" -p 1" in ln for ln in lines)
    with pytest.raises(HackRFValueError):
        h.sweep(108e6, 88e6, bias_tee=True)
    assert not log.exists()


# ---- shutdown --------------------------------------------------------------
def _slow_exit(stub_device, **k):
    # like the real tool: an interrupt only takes effect once the write in
    # progress has finished, which needs somebody to read the pipe
    return stub_device(transfer=dict(flow_then_stderr="closed\n", **k))


@pytest.mark.parametrize("bias", [True, False])
def test_stream_with_power_lets_the_tool_finish(stub_device, caplog, bias):
    h = _slow_exit(stub_device)
    rx = h.open_receiver(100e6, 8e6, bias_tee=bias)
    rx.read(1000)
    proc = rx._proc
    rx.close()
    assert proc.poll() is not None
    if bias:
        assert proc.returncode == 0         # it ended by itself
    assert "antenna power" not in caplog.text


def test_warns_when_the_tool_was_killed(stub_device, caplog):
    h = _slow_exit(stub_device)
    rx = h.open_receiver(100e6, 8e6, bias_tee=True)
    rx.read(1000)
    rx._proc.kill()
    rx._proc.wait()
    rx.close()
    if sys.platform != "win32":     # there a kill looks like any other failure
        assert "antenna power may still be ON" in caplog.text and "hrf info" in caplog.text


@pytest.mark.parametrize("rc, stopped, windows, warns", [
    (0, True, False, False), (0, True, True, False),
    (1, False, False, False), (1, False, True, False),  # e.g. no board found
    (-9, True, False, True), (-13, False, False, True),
    (0xC000013A, False, True, True),        # Ctrl-Break without a handler
    (1, True, True, True),                  # TerminateProcess
])
def test_which_exits_count_as_killed(monkeypatch, caplog, rc, stopped, windows, warns):
    monkeypatch.setattr("hackrfpy.core.sys.platform", "win32" if windows else "linux")
    HackRF()._check_antenna_off("hackrf_transfer", rc, stopped)
    assert ("may still be ON" in caplog.text) is warns


# ---- command line ----------------------------------------------------------
@pytest.mark.parametrize("args", [
    ["sweep", "--f-min", "88M", "--f-max", "93M"],
    ["sweep", "--f-min", "88M", "--f-max", "93M", "-o", "x.csv"],
    ["monitor", "90M"],
])
def test_cli_passes_it_on(stub_device, monkeypatch, tmp_path, capsys, args):
    log = tmp_path / "argv.log"
    stub_device(sweep=dict(stdout_lines=ROWS, argv_log=str(log)))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "config"))
    monkeypatch.chdir(tmp_path)
    for extra in ([], ["--bias-tee"]):
        app = cli.HackRFCLI(["--tools-dir", str(tmp_path), *args, *extra])
        app.main(app.getArgs())
    off, on = map(ast.literal_eval, log.read_text().splitlines())
    assert off[off.index("-p") + 1] == "0" and on[on.index("-p") + 1] == "1"
