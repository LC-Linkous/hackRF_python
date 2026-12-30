#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_cli.py'
#
#   End-to-end CLI coverage that DOES NOT need real hackrf-tools or a board.
#   The trick (same one conftest uses for lifecycle tests): point the CLI's
#   HackRF at a tools_dir of cross-platform STUB binaries, so resolve()
#   succeeds and the shell exercises its full dispatch/parse/exit surface on
#   Windows and POSIX alike. rx/tx/sweep use --print-cmd (nothing executes);
#   info/detect/doctor run a functional hackrf_info stub; sweep's CSV loop
#   runs a functional hackrf_sweep stub. State + presets are made hermetic by
#   redirecting XDG_CONFIG_HOME to a tmp dir.
#
#
#   Author(s): Lauren Linkous
#   Last Update: December 22, 2026
##--------------------------------------------------------------------\

import os
import stat
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from hackrfpy import cli
from hackrfpy import core as cli_core
from hackrfpy.exceptions import HackRFValueError


# --- realistic hackrf_info output (mirrors tests/fixtures/hackrf_info.txt) ---
INFO_TEXT = (
    "hackrf_info version: 2024.02.1\n"
    "libhackrf version: 2024.02.1 (0.9)\n"
    "Found HackRF\n"
    "Index: 0\n"
    "Serial number: 0000000000000000457863c82b4f3f\n"
    "Board ID Number: 2 (HackRF One)\n"
    "Firmware Version: 2024.02.1 (API:1.08)\n"
    "Part ID Number: 0xa000cb3c 0x004f4762\n"
    "Hardware Revision: r9\n"
)

# two well-formed hackrf_sweep CSV rows (date, time, lo, hi, binw, nsamp, db...)
SWEEP_ROWS = (
    "2026-06-10, 12:00:00.000000, 88000000, 88500000, 100000.00, 8192, "
    "-71.23, -70.10, -69.95, -72.40, -71.88\n"
    "2026-06-10, 12:00:00.000000, 88500000, 89000000, 100000.00, 8192, "
    "-70.01, -71.12, -72.23, -73.34, -74.45\n"
)


def _write_tool(tools_dir, name, *, emit=""):
    """Write a resolvable stub binary that prints `emit` then exits 0.

    POSIX  : a shebang'd executable file `<name>` (chmod +x)
    Windows: a `<name>.py` plus a `<name>.bat` launcher on PATHEXT
    resolve() only needs isfile + X_OK; the functional stubs additionally
    emit canned stdout so info/detect/doctor/sweep have something to parse.
    """
    prog = "import sys\n"
    if emit:
        prog += f"sys.stdout.write({emit!r})\n"
    prog += "sys.exit(0)\n"

    if os.name == "nt":
        py = os.path.join(tools_dir, name + ".py")
        with open(py, "w") as f:
            f.write(prog)
        launcher = os.path.join(tools_dir, name + ".bat")
        with open(launcher, "w") as f:
            f.write(f'@echo off\r\n"{sys.executable}" "{py}" %*\r\n')
        return launcher

    launcher = os.path.join(tools_dir, name)
    with open(launcher, "w") as f:
        f.write(f"#!{sys.executable}\n")
        f.write(prog)
    os.chmod(launcher, os.stat(launcher).st_mode
             | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return launcher


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    """Hermetic CLI environment: stub tools + a private config/state dir."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    tools = tmp_path / "tools"
    tools.mkdir()
    _write_tool(str(tools), "hackrf_info", emit=INFO_TEXT)
    _write_tool(str(tools), "hackrf_transfer")           # only resolved
    _write_tool(str(tools), "hackrf_sweep", emit=SWEEP_ROWS)

    real_cls = cli.HackRF

    def _factory(*a, **k):
        k.setdefault("tools_dir", str(tools))
        return real_cls(*a, **k)

    monkeypatch.setattr(cli, "HackRF", _factory)
    return SimpleNamespace(tools=str(tools), tmp=tmp_path)


def _run_cli(argv):
    app = cli.HackRFCLI(argv)
    app.main(app.getArgs())


# =====================================================================
# argument parsing / help / version
# =====================================================================
def test_version_action_exits_zero(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.HackRFCLI(["--version"])
    assert exc.value.code == 0
    assert "hrf" in capsys.readouterr().out


def test_no_subcommand_prints_help(capsys):
    _run_cli([])
    out = capsys.readouterr().out
    assert "usage" in out.lower()


def test_bad_mode_choice_is_rejected():
    # argparse enforces the choices=C.MODES constraint
    with pytest.raises(SystemExit):
        cli.HackRFCLI(["mode", "sideways"])


def test_sweep_requires_edges():
    with pytest.raises(SystemExit):
        cli.HackRFCLI(["sweep"])          # --f-min / --f-max are required


# =====================================================================
# mode state file (read/write round-trip, get/set dispatch)
# =====================================================================
def test_mode_state_roundtrip(cli_env, capsys):
    # default when no state file exists
    _run_cli(["mode"])
    assert capsys.readouterr().out.strip() == "rx"

    # setting tx fires the safety banner and persists
    _run_cli(["mode", "tx"])
    assert "TX MODE ARMED" in capsys.readouterr().out

    # a fresh read sees the persisted mode
    _run_cli(["mode"])
    assert capsys.readouterr().out.strip() == "tx"


def test_read_mode_default_without_file(cli_env):
    assert cli.read_mode() == "rx"


def test_write_then_read_mode(cli_env):
    cli.write_mode("tx")
    assert cli.read_mode() == "tx"


# =====================================================================
# presets
# =====================================================================
def test_presets_listing(cli_env, capsys):
    _run_cli(["presets"])
    out = capsys.readouterr().out
    assert "fm" in out
    assert "ads-b" in out


# =====================================================================
# info / detect / doctor (functional hackrf_info stub)
# =====================================================================
def test_info_parsed_output(cli_env, capsys):
    _run_cli(["info"])
    out = capsys.readouterr().out
    assert "457863c82b4f3f" in out          # serial from the stub


def test_info_print_cmd_does_not_parse(cli_env, capsys):
    _run_cli(["info", "--print-cmd"])
    out = capsys.readouterr().out
    assert "hackrf_info" in out
    assert "457863c82b4f3f" not in out       # nothing was executed/parsed


def test_detect_reports_ready_board(cli_env, capsys):
    _run_cli(["detect"])
    out = capsys.readouterr().out
    assert "hackrfpy detect" in out
    assert "ready" in out


def test_detect_exits_nonzero_when_no_board(cli_env):
    # rewrite the info stub to report no board; detect must exit 1 so that
    # `hrf detect && hrf rx ...` short-circuits.
    no_board = ("hackrf_info version: 2024.02.1\n"
                "libhackrf version: 2024.02.1 (0.9)\n"
                "No HackRF boards found.\n")
    _write_tool(cli_env.tools, "hackrf_info", emit=no_board)
    with pytest.raises(SystemExit) as exc:
        _run_cli(["detect"])
    assert exc.value.code == 1


def test_doctor_ok_with_core_tools(cli_env):
    # all three core tools present -> no problems -> no exit
    _run_cli(["doctor"])


def test_doctor_exits_when_core_tool_missing(cli_env, monkeypatch):
    # Force resolve() to fail for the sweep tool so preflight reports a missing
    # CORE binary -> exit 1.
    #
    # NOTE: deleting the stub from tools_dir is NOT enough. resolve() falls back
    # to shutil.which(), so on a machine with real hackrf-tools on PATH (i.e.
    # any actual dev box) it would find the real hackrf_sweep and report no
    # problems. Patching resolve makes this deterministic everywhere.
    from hackrfpy.core import HackRF as _HackRF
    from hackrfpy import constants as C
    from hackrfpy.exceptions import HackRFDeviceError

    real_resolve = _HackRF.resolve

    def _resolve(self, key):
        if key == "sweep":
            raise HackRFDeviceError(f"missing binary: {C.TOOLS['sweep']}")
        return real_resolve(self, key)

    monkeypatch.setattr(_HackRF, "resolve", _resolve)

    with pytest.raises(SystemExit) as exc:
        _run_cli(["doctor"])
    assert exc.value.code == 1


# =====================================================================
# rx dispatch (--print-cmd builds argv; --preset resolves freq)
# =====================================================================
def test_rx_print_cmd_builds_transfer(cli_env, capsys):
    _run_cli(["rx", "-f", "433.92M", "-s", "8M", "-n", "1000000",
              "--print-cmd"])
    out = capsys.readouterr().out
    assert "hackrf_transfer" in out
    assert "-f 433920000" in out
    assert "-n 1000000" in out


def test_rx_preset_supplies_frequency(cli_env, capsys):
    _run_cli(["rx", "--preset", "fm", "-n", "1000", "--print-cmd"])
    out = capsys.readouterr().out
    # fm preset: f_min 88 MHz becomes the center when -f is omitted
    assert "-f 88000000" in out


def test_rx_without_freq_or_preset_raises(cli_env):
    app = cli.HackRFCLI(["rx", "-s", "8M", "-n", "1000"])
    with pytest.raises(HackRFValueError):
        app.main(app.getArgs())


# =====================================================================
# tx dispatch (requires persisted TX mode)
# =====================================================================
def test_tx_print_cmd_requires_tx_mode(cli_env, tmp_path, capsys):
    src = tmp_path / "sig.iq"
    src.write_bytes(b"\x00\x01" * 16)

    cli.write_mode("tx")                     # arm TX for this invocation
    _run_cli(["tx", str(src), "-f", "433.92M", "-s", "8M", "-x", "20",
              "--print-cmd"])
    out = capsys.readouterr().out
    assert "hackrf_transfer" in out
    assert "-t" in out and "-x 20" in out


def test_tx_blocked_in_rx_mode(cli_env, tmp_path):
    from hackrfpy.exceptions import HackRFModeError
    src = tmp_path / "sig.iq"
    src.write_bytes(b"\x00\x01" * 16)
    # mode defaults to rx; the gate must reject transmit
    app = cli.HackRFCLI(["tx", str(src), "-f", "433.92M", "-s", "8M"])
    with pytest.raises(HackRFModeError):
        app.main(app.getArgs())


# =====================================================================
# sweep dispatch (print_cmd path + the CSV printing loop)
# =====================================================================
def test_sweep_print_cmd(cli_env, capsys):
    _run_cli(["sweep", "--f-min", "88M", "--f-max", "108M", "--print-cmd"])
    out = capsys.readouterr().out
    assert "hackrf_sweep" in out
    assert "-f 88:108" in out


def test_sweep_streams_csv_rows(cli_env, capsys):
    # functional hackrf_sweep stub emits two rows then exits; the CLI parses
    # and re-prints them as CSV.
    _run_cli(["sweep", "--f-min", "88M", "--f-max", "89M"])
    out = capsys.readouterr().out
    assert "88000000" in out
    assert out.count("\n") >= 2              # both rows printed


# =====================================================================
# module-level main(): exception -> exit code mapping
# =====================================================================
def test_module_main_success(cli_env, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["hrf", "presets"])
    cli.main()                               # returns cleanly, no SystemExit


def test_module_main_maps_value_error(cli_env, monkeypatch):
    # rx with no frequency -> HackRFValueError (exit code 2)
    monkeypatch.setattr(sys, "argv", ["hrf", "rx", "-s", "8M", "-n", "1000"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2


def test_module_main_keyboard_interrupt(monkeypatch):
    def _boom(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(cli.HackRFCLI, "main", _boom)
    monkeypatch.setattr(sys, "argv", ["hrf", "info"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 130


# =====================================================================
# _print_detect formatting (pure function; both branches)
# =====================================================================
def test_print_detect_not_found(capsys):
    cli._print_detect({
        "found": False, "problem": "no HackRF boards found",
        "count": 0, "boards": [], "tools_version": None,
        "libhackrf_version": None, "multiple": False, "ready": False,
    })
    assert "no HackRF boards found" in capsys.readouterr().out


def test_print_detect_rich_report(capsys):
    cli._print_detect({
        "found": True, "problem": "", "count": 2,
        "tools_version": "2024.02.1", "libhackrf_version": "2024.02.1 (0.9)",
        "boards": [
            {"index": 0, "is_hackrf": True, "serial": "abc",
             "name": "HackRF One", "firmware": "2024.02.1",
             "firmware_stale": False},
            {"index": 1, "is_hackrf": False, "serial": "def",
             "name": "?", "firmware": "2019.01.1",
             "firmware_stale": True},
        ],
        "multiple": True, "ready": True,
        "warnings": ["one board has stale firmware"],
    })
    out = capsys.readouterr().out
    assert "UNCONFIRMED" in out              # the non-HackRF board
    assert "stale" in out                    # firmware_stale branch
    assert "multiple boards" in out          # multiple branch
    assert "one board has stale firmware" in out  # warnings branch


# =====================================================================
# tx --cw (plan:#5 -- the CLI could not reach transmit_cw)
# =====================================================================
def test_tx_cw_print_cmd(cli_env, capsys):
    cli.write_mode("tx")
    _run_cli(["tx", "-f", "433.92M", "-s", "2M", "--cw", "-d", "2",
              "--print-cmd"])
    out = capsys.readouterr().out
    assert "hackrf_transfer" in out
    assert "-f 433920000" in out
    argv = out.split()
    assert argv[argv.index("-c") + 1] == "64" and "-t" not in argv


def test_tx_cw_requires_duration(cli_env):
    cli.write_mode("tx")
    with pytest.raises(HackRFValueError, match="duration"):
        _run_cli(["tx", "-f", "433.92M", "-s", "2M", "--cw"])


def test_tx_cw_and_source_mutually_exclusive(cli_env, tmp_path):
    cli.write_mode("tx")
    src = tmp_path / "sig.iq"
    src.write_bytes(b"\x00" * 8)
    with pytest.raises(HackRFValueError, match="mutually"):
        _run_cli(["tx", "-f", "433.92M", "-s", "2M", "--cw", str(src)])


def test_tx_without_source_or_cw_errors(cli_env):
    cli.write_mode("tx")
    with pytest.raises(HackRFValueError, match="source"):
        _run_cli(["tx", "-f", "433.92M", "-s", "2M"])


# =====================================================================
# sweep -o / -B / -I passthrough (plan:#5)
# =====================================================================
def test_sweep_out_print_cmd(cli_env, capsys, tmp_path):
    out_file = str(tmp_path / "s.csv")
    _run_cli(["sweep", "--f-min", "88M", "--f-max", "108M",
              "-o", out_file, "--print-cmd"])
    out = capsys.readouterr().out
    assert "-r " + out_file in out


def test_sweep_binary_print_cmd(cli_env, capsys, tmp_path):
    out_file = str(tmp_path / "s.bin")
    _run_cli(["sweep", "--f-min", "88M", "--f-max", "108M",
              "-o", out_file, "-B", "--print-cmd"])
    out = capsys.readouterr().out
    assert "-B" in out


def test_sweep_binary_without_out_errors(cli_env):
    with pytest.raises(HackRFValueError, match="-o/--out"):
        _run_cli(["sweep", "--f-min", "88M", "--f-max", "108M", "-B"])


# =====================================================================
# monitor (plan:#5): sweep-backed multi-frequency power to stdout
# =====================================================================
def test_monitor_prints_power_lines(cli_env, capsys):
    # the stubbed hackrf_sweep emits SWEEP_ROWS (88-89 MHz, 100 kHz bins);
    # 88.6 MHz sits in the second segment's bin 1, so the covering-bin
    # reading (max of bins 0-2) is -70.01. A watched frequency OUTSIDE the
    # rows prints the honest "--".
    _run_cli(["monitor", "88.6M", "433.92M", "-d", "1"])
    out = capsys.readouterr().out
    assert "88.600 MHz  -70.0 dB" in out
    assert "433.920 MHz  -- dB" in out


# =====================================================================
# scan (plan:#5): per-frequency capture power to stdout
# =====================================================================
def test_scan_prints_line_per_freq(cli_env, capsys):
    # the hermetic transfer stub emits no IQ, so scan reports the honest
    # "--" (no data) branch; the dispatch, per-frequency loop, and output
    # format are what this pins
    _run_cli(["scan", "100M", "433.92M", "-s", "2M", "-n", "4096"])
    out = capsys.readouterr().out
    assert "100.000 MHz" in out
    assert "433.920 MHz" in out


# =====================================================================
# 1.3.0 loss checks and sidecar options
# =====================================================================
@pytest.fixture
def working_transfer(cli_env):
    # replace the resolve-only stub with one that honours -n and -B
    from conftest import _write_stub
    for leftover in ("hackrf_transfer", "hackrf_transfer.bat", "hackrf_transfer.py"):
        p = os.path.join(cli_env.tools, leftover)
        if os.path.exists(p):
            os.remove(p)

    def make(**spec):
        spec = {"honor_n": True, "help_text": "Usage:\n\t[-B]\n", **spec}
        _write_stub(cli_env.tools, "hackrf_transfer", **spec)
    make()
    return make


def test_rx_buffer_stats_prints_and_records(cli_env, working_transfer, capsys):
    from hackrfpy import read_sigmf_meta
    out = str(cli_env.tmp / "cap.iq")
    _run_cli(["rx", "-f", "433.92M", "-n", "1000", "-o", out, "--buffer-stats",
              "--meta", "core:description=roof antenna", "--meta", "run=7"])
    # on stderr, so stdout stays clean for piping
    assert "1000 of 1000 samples written, overruns: 0" in capsys.readouterr().err
    g = read_sigmf_meta(out)["global"]
    assert g["hackrf:overruns"] == 0
    assert g["core:description"] == "roof antenna" and g["run"] == 7
    assert "hackrfpy:sha256" in g


def test_rx_no_hash(cli_env, working_transfer):
    from hackrfpy import read_sigmf_meta
    out = str(cli_env.tmp / "cap.iq")
    _run_cli(["rx", "-f", "433.92M", "-n", "1000", "-o", out, "--no-hash"])
    assert "hackrfpy:sha256" not in read_sigmf_meta(out)["global"]


def test_rx_strict_fails_on_short_file(cli_env, working_transfer):
    from hackrfpy.exceptions import HackRFDeviceError
    working_transfer(honor_n=False, write_samples=10)
    with pytest.raises(HackRFDeviceError, match="holds 10 samples"):
        _run_cli(["rx", "-f", "433.92M", "-n", "1000", "--strict",
                  "-o", str(cli_env.tmp / "cap.iq")])


def test_rx_print_cmd_shows_b(cli_env, capsys):
    _run_cli(["rx", "-f", "433.92M", "-n", "1000", "--buffer-stats", "--print-cmd"])
    assert "-B" in capsys.readouterr().out.split()


def test_rx_bad_meta(cli_env, working_transfer):
    with pytest.raises(HackRFValueError, match="KEY=VALUE"):
        _run_cli(["rx", "-f", "433.92M", "-n", "10", "--meta", "novalue",
                  "-o", str(cli_env.tmp / "cap.iq")])


def test_scan_buffer_stats(cli_env, working_transfer, capsys):
    _run_cli(["scan", "98.1M", "433.92M", "-n", "20000", "--buffer-stats"])
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "MHz" in ln]
    assert len(lines) == 2 and all("overruns: 0" in ln for ln in lines)


# =====================================================================
# open-ended rx, rx to stdout, tx -R bound, --tools-dir
# =====================================================================
def test_open_ended_rx_runs_until_ctrl_c(cli_env, working_transfer, monkeypatch, capsys):
    from hackrfpy import read_sigmf_meta
    working_transfer(honor_n=False, write_samples=1000, idle=True)
    out = str(cli_env.tmp / "open.iq")
    ticks = []

    def fake_sleep(s):
        ticks.append(s)
        time.sleep(s)
        written = os.path.isfile(out) and os.path.getsize(out) == 2000
        if (len(ticks) >= 3 and written) or len(ticks) == 100:
            raise KeyboardInterrupt            # the user presses Ctrl-C
    # only cli's own name: patching time.sleep itself would also catch the
    # sleeps inside subprocess, which a slow machine makes
    monkeypatch.setattr(cli, "time", SimpleNamespace(sleep=fake_sleep))
    _run_cli(["rx", "-f", "100M", "-o", out, "--buffer-stats"])
    err = capsys.readouterr().err
    assert "press Ctrl-C" in err and "stopped: 1000 samples" in err
    assert len(ticks) >= 3 and set(ticks) == {0.2}      # it waited, not exited
    assert read_sigmf_meta(out)["global"]["hackrfpy:sha256"]


def test_rx_to_stdout_streams_exact_bytes(cli_env, working_transfer, capsysbinary):
    _run_cli(["rx", "-f", "100M", "-n", "5000", "-o", "-"])
    got = capsysbinary.readouterr().out
    assert got == (bytes(range(256)) * 40)[:10000]
    assert not os.path.exists(os.path.join(os.getcwd(), "-.sigmf-meta"))


def test_rx_to_stdout_duration_becomes_sample_count(cli_env, working_transfer, capsysbinary):
    _run_cli(["rx", "-f", "100M", "-s", "2M", "-d", "0.01", "-o", "-"])
    assert len(capsysbinary.readouterr().out) == 2 * 20000


def test_rx_to_stdout_print_cmd(cli_env, working_transfer, capsys):
    _run_cli(["rx", "-f", "100M", "-n", "5000", "-o", "-", "--print-cmd",
              "--buffer-stats"])
    argv = capsys.readouterr().out.split()
    assert argv[argv.index("-r") + 1] == "-" and "-B" in argv


class _ClosingReader:
    # stands in for stdout whose reader leaves after the first write (| head)
    def __init__(self):
        self.writes = 0

    def write(self, b):
        self.writes += 1
        if self.writes > 1:
            raise BrokenPipeError
        return len(b)

    def flush(self):
        pass


def test_rx_to_stdout_reader_closing_early_is_not_a_loss(
        cli_env, working_transfer, monkeypatch, capsys):
    reader = _ClosingReader()
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=reader))
    _run_cli(["rx", "-f", "100M", "-n", "200000", "-o", "-", "--strict"])
    err = capsys.readouterr().err
    assert "reader closed the pipe" in err and reader.writes == 2


def test_windows_reports_a_closed_pipe_as_einval(monkeypatch):
    import errno
    einval = OSError(errno.EINVAL, "Invalid argument")
    monkeypatch.setattr(cli, "_WINDOWS", True)
    assert cli._reader_gone(einval) and cli._reader_gone(BrokenPipeError())
    assert not cli._reader_gone(OSError(errno.ENOSPC, "disk full"))
    monkeypatch.setattr(cli, "_WINDOWS", False)
    assert not cli._reader_gone(einval)


def test_rx_to_a_real_pipe_closed_early(cli_env, working_transfer):
    # a real OS pipe and a separate process, so Windows shows its own error
    import subprocess
    p = subprocess.Popen([sys.executable, "-m", "hackrfpy.cli", "--tools-dir",
                          cli_env.tools, "rx", "-f", "100M", "-n", "4000000",
                          "-o", "-", "--strict"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert p.stdout.read(1000)
    p.stdout.close()
    err = p.stderr.read().decode(errors="replace")
    assert p.wait(timeout=30) == 0, err
    assert "reader closed the pipe" in err


def test_rx_to_stdout_refuses_segments(cli_env, working_transfer):
    with pytest.raises(HackRFValueError, match="--segment"):
        _run_cli(["rx", "-f", "100M", "-o", "-", "--segment", "1"])


def test_rx_to_stdout_strict_catches_a_short_stream(cli_env, working_transfer, capsysbinary):
    from hackrfpy.exceptions import HackRFDeviceError
    working_transfer(honor_n=False, write_samples=1000)     # tool stops early
    with pytest.raises(HackRFDeviceError, match="1000 of 5000 samples sent"):
        _run_cli(["rx", "-f", "100M", "-n", "5000", "-o", "-", "--strict"])


def test_scan_forwards_bias_tee_and_bandwidth(cli_env, working_transfer, tmp_path):
    log = tmp_path / "argv.log"
    working_transfer(argv_log=str(log))
    _run_cli(["scan", "98.1M", "-n", "1000", "--bias-tee", "--bw", "1.75M"])
    import ast
    argv = ast.literal_eval(log.read_text().splitlines()[-1])
    assert argv[argv.index("-p") + 1] == "1" and argv[argv.index("-b") + 1] == "1750000"


def test_tools_dir_reaches_the_device(tmp_path, monkeypatch, capsys):
    # end to end, without cli_env (which sets tools_dir itself)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("HACKRFPY_TOOLS_DIR", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    tools = tmp_path / "my tools"
    tools.mkdir()
    _write_tool(str(tools), "hackrf_info", emit=INFO_TEXT)
    _run_cli(["--tools-dir", str(tools), "info", "--raw"])
    assert "Found HackRF" in capsys.readouterr().out


def test_tx_repeat_needs_a_bound(cli_env, tmp_path, capsys):
    src = tmp_path / "sig.iq"
    src.write_bytes(b"\x00\x01" * 16)
    cli.write_mode("tx")
    with pytest.raises(HackRFValueError, match="--max-duration"):
        _run_cli(["tx", str(src), "-f", "433.92M", "-R"])
    _run_cli(["tx", str(src), "-f", "433.92M", "-R", "--print-cmd"])   # dry run is fine
    assert "-R" in capsys.readouterr().out.split()


def test_tools_dir_option_and_environment(monkeypatch):
    for argv in (["--tools-dir", "X", "info"], ["info", "--tools-dir", "X"]):
        assert cli.HackRFCLI(argv).getArgs().tools_dir == "X"
    assert getattr(cli.HackRFCLI(["info"]).getArgs(), "tools_dir", None) is None
    from hackrfpy import HackRF
    monkeypatch.setenv("HACKRFPY_TOOLS_DIR", "/some/tools")
    assert HackRF().tools_dir == "/some/tools"
    assert HackRF(tools_dir="/mine").tools_dir == "/mine"   # explicit wins


def test_missing_tools_message_says_how_to_fix(tmp_path, monkeypatch):
    from hackrfpy import HackRF
    from hackrfpy.exceptions import HackRFError
    monkeypatch.delenv("HACKRFPY_TOOLS_DIR", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(HackRFError, match="HACKRFPY_TOOLS_DIR"):
        HackRF(tools_dir=str(tmp_path)).resolve("info")


# =====================================================================
# device management: clock / operacake / debug passthroughs, spiflash,
# cpldjtag. Stub binaries only; nothing is flashed.
# =====================================================================
MULTI_INFO = open(os.path.join(os.path.dirname(__file__), "fixtures",
                               "hackrf_info_multi.txt")).read()


@pytest.mark.parametrize("argv, serial, tool_args", [
    (["clock", "-a"], None, ["-a"]),
    (["clock", "-o", "1"], None, ["-o", "1"]),
    (["debug", "--serial", "abc", "-n", "0", "-r"], "abc", ["-n", "0", "-r"]),
    (["--tools-dir", "T", "debug", "-v", "--max2837", "-r"], None,
     ["--max2837", "-r"]),
    (["operacake", "--", "-h"], None, ["-h"]),
    (["operacake"], None, []),
    (["--tools-dir=T", "clock", "--serial=abc", "-a"], "abc", ["-a"]),
])
def test_passthrough_args_reach_the_tool(argv, serial, tool_args):
    a = cli.HackRFCLI(argv).getArgs()
    assert a.tool_args == tool_args and getattr(a, "serial", None) == serial


def test_passthrough_help_is_hrfs_own(capsys):
    for flag in ("-h", "--help"):
        with pytest.raises(SystemExit) as exc:
            cli.HackRFCLI(["clock", flag])
        assert exc.value.code == 0
        assert "hrf clock -- -h" in " ".join(capsys.readouterr().out.split())


def test_tools_dir_after_a_spiflash_action():
    a = cli.HackRFCLI(["spiflash", "read", "x.bin", "--tools-dir", "T"]).getArgs()
    assert a.tools_dir == "T"
    a = cli.HackRFCLI(["--tools-dir", "T", "spiflash", "reset"]).getArgs()
    assert a.tools_dir == "T"


def test_passthrough_dry_runs(cli_env, capsys):
    for tool in ("hackrf_clock", "hackrf_operacake", "hackrf_debug"):
        _write_tool(cli_env.tools, tool)
    _run_cli(["clock", "--serial", "abc", "--print-cmd", "-r"])
    _run_cli(["operacake", "--print-cmd"])
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0].split()[1:] == ["-d", "abc", "-r"]      # serial injected
    assert lines[1].split()[1:] == ["-l"]                   # bare operacake lists


def test_passthrough_prints_the_tool_output(cli_env, capsys):
    _write_tool(cli_env.tools, "hackrf_clock", emit="CLKIN signal detected: no\n")
    _run_cli(["clock", "-i"])
    assert "CLKIN signal detected: no" in capsys.readouterr().out


def test_spiflash_read_and_reset_dry_runs(cli_env, capsys):
    _write_tool(cli_env.tools, "hackrf_spiflash")
    _run_cli(["spiflash", "read", "fw.bin", "-l", "1024", "--print-cmd"])
    _run_cli(["spiflash", "reset", "--print-cmd"])
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0].split()[1:] == ["-r", "fw.bin", "-l", "1024"]
    assert lines[1].split()[1:] == ["-R"]


def test_spiflash_write_gates(cli_env, tmp_path, capsys):
    _write_tool(cli_env.tools, "hackrf_spiflash", emit="Writing 4 bytes\n")
    fw = tmp_path / "hackrf_one_usb.bin"
    fw.write_bytes(b"\x00" * 4)
    with pytest.raises(HackRFValueError, match="missing or empty"):
        _run_cli(["spiflash", "write", str(tmp_path / "nope.bin"), "--confirm"])
    with pytest.raises(HackRFValueError, match="BRICK"):
        _run_cli(["spiflash", "write", str(fw)])            # no --confirm
    _run_cli(["spiflash", "write", str(fw), "--print-cmd"])  # dry run needs none
    _run_cli(["spiflash", "write", str(fw), "--confirm"])
    assert "Writing 4 bytes" in capsys.readouterr().out


def test_spiflash_write_needs_serial_with_several_boards(cli_env, tmp_path):
    _write_tool(cli_env.tools, "hackrf_info", emit=MULTI_INFO)
    _write_tool(cli_env.tools, "hackrf_spiflash")
    fw = tmp_path / "fw.bin"
    fw.write_bytes(b"\x00" * 4)
    with pytest.raises(HackRFValueError, match="pass --serial"):
        _run_cli(["spiflash", "write", str(fw), "--confirm"])


def test_cpldjtag_gates(cli_env, tmp_path, capsys):
    _write_tool(cli_env.tools, "hackrf_cpldjtag", emit="CPLD done\n")
    img = tmp_path / "default.xsvf"
    img.write_bytes(b"\x00" * 4)
    with pytest.raises(HackRFValueError, match="brick"):
        _run_cli(["cpldjtag", str(img)])
    _run_cli(["cpldjtag", str(img), "--confirm"])
    assert "CPLD done" in capsys.readouterr().out
    _write_tool(cli_env.tools, "hackrf_info", emit=MULTI_INFO)
    with pytest.raises(HackRFValueError, match="pass --serial"):
        _run_cli(["cpldjtag", str(img), "--confirm"])
    capsys.readouterr()
    _run_cli(["cpldjtag", str(img), "--serial", "abc", "--print-cmd"])
    assert capsys.readouterr().out.split()[1:3] == ["-d", "abc"]


SLOW_FLASH = """
import sys, time
log = open({log!r}, "a")
log.write("started\\n"); log.flush()
time.sleep(1.5)
log.write("finished\\n"); log.close()
print("Writing done")
"""


@pytest.mark.parametrize("tool, argv", [
    ("hackrf_spiflash", ["spiflash", "write"]), ("hackrf_cpldjtag", ["cpldjtag"])])
def test_ctrl_c_does_not_stop_a_firmware_write(cli_env, tmp_path, monkeypatch,
                                               capsys, tool, argv):
    log = tmp_path / "flash.log"
    # the real thing: an interpreter running a slow "flash", with the first
    # wait for it broken by Ctrl-C
    script = tmp_path / "slow.py"
    script.write_text(SLOW_FLASH.format(log=str(log)))
    real_popen, waits = cli_core.subprocess.Popen, []

    class Popen(real_popen):
        def __init__(self, args, **k):
            self._flash = tool in str(args[0])
            if self._flash:
                args = [sys.executable, str(script)]
            super().__init__(args, **k)

        def communicate(self, *a, **k):
            if self._flash and not waits:
                waits.append(1)
                raise KeyboardInterrupt
            return super().communicate(*a, **k)

    monkeypatch.setattr(cli_core.subprocess, "Popen", Popen)
    _write_tool(cli_env.tools, tool)
    fw = tmp_path / "fw.bin"
    fw.write_bytes(b"\x00" * 4)
    _run_cli([*argv, str(fw), "--confirm"])
    assert waits and log.read_text().split() == ["started", "finished"]
    got = capsys.readouterr()
    assert "Writing done" in got.out and "don't unplug" in got.err


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups; on Windows "
                    "every tool already runs in its own group")
def test_terminal_ctrl_c_never_reaches_a_firmware_write(cli_env, tmp_path):
    import signal
    import subprocess
    log = tmp_path / "flash.log"
    tool = os.path.join(cli_env.tools, "hackrf_spiflash")
    with open(tool, "w") as f:
        f.write(f"#!{sys.executable}\n" + SLOW_FLASH.format(log=str(log)))
    os.chmod(tool, 0o755)
    fw = tmp_path / "fw.bin"
    fw.write_bytes(b"\x00" * 4)
    p = subprocess.Popen([sys.executable, "-m", "hackrfpy.cli", "--tools-dir",
                          cli_env.tools, "spiflash", "write", str(fw), "--confirm"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         start_new_session=True)
    deadline = time.monotonic() + 20
    while not log.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.2)
    os.killpg(p.pid, signal.SIGINT)              # what a terminal does
    out, err = p.communicate(timeout=20)
    assert log.read_text().split() == ["started", "finished"]
    assert p.returncode == 0 and "still writing firmware" in err + out


# =====================================================================
# December 2026 audit
# =====================================================================
def _hrf(args, tools, tmp_path, **k):
    # the real entry point, as its own process
    env = {**os.environ, "HACKRFPY_TOOLS_DIR": str(tools),
           "XDG_CONFIG_HOME": str(tmp_path / "config")}
    return subprocess.run([sys.executable, "-m", "hackrfpy.cli", *args], env=env,
                          capture_output=True, text=True, timeout=60, **k)


@pytest.mark.parametrize("args", [
    ["rx", "-f", "abc", "-n", "10"], ["monitor", "abc"],
    ["rx", "-f", "nan", "-n", "10"],
    ["rx", "-f", "100M", "-n", "10", "-o", "no/such/folder/x.iq"],
])
def test_mistakes_give_an_error_not_a_traceback(stub_device, tmp_path, args):
    h = stub_device(transfer={}, sweep={})
    r = _hrf(args, h.tools_dir, tmp_path, cwd=tmp_path)
    assert r.returncode in (2, 5) and r.stderr.startswith("error: "), r.stderr
    assert "Traceback" not in r.stderr


@pytest.mark.parametrize("args", [["-n", "1000"], ["-d", "20"], []])
def test_rx_fails_when_the_tool_does(stub_device, tmp_path, args):
    h = stub_device(transfer=dict(exit_code=1, stderr_lines=[
        "hackrf_open() failed: HackRF not found (-5)"]))
    r = _hrf(["rx", "-f", "100M", "-o", "a.iq", *args], h.tools_dir, tmp_path, cwd=tmp_path)
    assert r.returncode == 4 and "HackRF not found" in r.stderr
    assert not (tmp_path / "a.sigmf-meta").exists()


@pytest.mark.skipif(os.name == "nt", reason="needs a POSIX shell pipe")
def test_sweep_into_head(stub_device, tmp_path):
    row = "2026-06-10, 12:00:00.0, 88000000, 93000000, 1000000.00, 20, " + ", ".join(["-70.0"] * 5)
    h = stub_device(sweep=dict(stdout_lines=[row] * 5000))
    p = subprocess.run(f"{sys.executable} -m hackrfpy.cli --tools-dir {h.tools_dir} sweep "
                       "--f-min 88M --f-max 93M | head -1", shell=True, text=True,
                       capture_output=True, timeout=60)
    assert p.stdout.count("\n") == 1 and p.stderr == ""


def test_sweep_to_dash_is_stdout(cli_env, capsys):
    _run_cli(["sweep", "--f-min", "88M", "--f-max", "89M", "-o", "-"])
    assert capsys.readouterr().out.count("\n") == 2
    with pytest.raises(HackRFValueError, match="-o"):
        _run_cli(["sweep", "--f-min", "88M", "--f-max", "89M", "-B", "-o", "-"])


def test_explicit_rate_wins_over_the_preset(cli_env, capsys):
    for args, rate in ((["--preset", "ism-433"], "2000000"),
                       (["--preset", "ism-433", "-s", "4M"], "4000000"),
                       (["-f", "100M"], "8000000")):
        _run_cli(["rx", *args, "-n", "10", "--print-cmd"])
        argv = capsys.readouterr().out.split()
        assert argv[argv.index("-s") + 1] == rate


@pytest.mark.parametrize("text", ['mode = "sideways"\n', "mode\n", "mode = \n", "model = tx\n"])
def test_damaged_mode_file_means_rx(cli_env, text):
    path = cli._state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    assert cli.read_mode() == "rx"
    _run_cli(["mode", "tx"])
    assert cli.read_mode() == "tx"


def test_mistakes_in_the_presets_file(cli_env):
    from hackrfpy import presets
    path = presets._config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)

    def load(text):
        with open(path, "w") as f:
            f.write(text)
        return presets.load_presets()
    assert load('[presets.x]\ncenter = "433.92M"\n')["x"]["center"] == 433_920_000
    for bad in ("[presets", "[presets]\nx = 433\n", '[presets.x]\ncenter = "here"\n'):
        with pytest.raises(HackRFValueError, match="presets.toml"):
            load(bad)


def test_cw_refuses_options_it_would_ignore(cli_env):
    cli.write_mode("tx")
    for extra in (["-R"], ["-n", "10"]):
        with pytest.raises(HackRFValueError, match="source file"):
            _run_cli(["tx", "--cw", "-f", "433.92M", "-d", "1", *extra])
