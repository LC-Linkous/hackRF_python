#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_device_tools.py'
#   hackrf_biast, the typed parts of hackrf_clock and hackrf_spiflash, what is
#   read from hackrf_info, and hrf's JSON. No device; test_real_tool.py runs the
#   command lines through the real tools.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import json

import pytest

from hackrfpy import HackRF, cli
from hackrfpy.exceptions import HackRFDeviceError, HackRFValueError


@pytest.fixture
def ran(monkeypatch):
    h, calls = HackRF(), []

    def run(argv, **k):
        calls.append(([str(a) for a in argv], k))
        return "", "", 0
    monkeypatch.setattr(h, "_run", run)
    return h, calls


# ---- hackrf_biast ----------------------------------------------------------
def test_biast_commands(ran, caplog):
    h, calls = ran
    h.bias_tee_reset()
    h.bias_tee_power(False)
    h.bias_tee_rules(rx="off", off="off")
    assert caplog.text == ""                            # none of these is a risk
    h.bias_tee_power(True)
    assert "switched ON" in caplog.text
    h.bias_tee_rules(rx="on", tx="leave", confirm=True)
    assert "by itself" in caplog.text
    assert [a for a, _ in calls] == [
        ["biast", "-b", "0", "-R"], ["biast", "-b", "0"],
        ["biast", "-r", "off", "-o", "off"], ["biast", "-b", "1"],
        ["biast", "-r", "on", "-t", "leave"]]


@pytest.mark.parametrize("rules", [dict(rx="on"), dict(tx="on"), dict(off="on"),
                                   dict(off="leave"), dict(rx="off", tx="on")])
def test_rules_that_can_power_the_antenna_want_confirmation(ran, rules):
    h, calls = ran
    with pytest.raises(HackRFValueError, match="confirm=True"):
        h.bias_tee_rules(**rules)
    assert calls == []


@pytest.mark.parametrize("rules", [{}, dict(rx="yes"), dict(tx=True)])
def test_bad_rules(ran, rules):
    h, calls = ran
    with pytest.raises(HackRFValueError):
        h.bias_tee_rules(confirm=True, **rules)
    assert calls == []


def test_hrf_biast(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    calls = []
    monkeypatch.setattr(cli.HackRF, "_run",
                        lambda self, argv, **k: calls.append([str(a) for a in argv]))

    def hrf(*args):
        app = cli.HackRFCLI(["biast", *args])
        app.main(app.getArgs())
    hrf("--reset")
    hrf("--power", "off")
    hrf("--rx", "on", "--confirm")
    assert calls == [["biast", "-b", "0", "-R"], ["biast", "-b", "0"], ["biast", "-r", "on"]]
    for bad in ([], ["--reset", "--power", "on"], ["--rx", "on"]):
        with pytest.raises(HackRFValueError):
            hrf(*bad)
    assert len(calls) == 3


# ---- hackrf_clock ----------------------------------------------------------
@pytest.mark.parametrize("text, expected", [
    ("CLKIN status: clock signal detected\n", True),
    ("CLKIN status: no clock signal detected\n", False)])
def test_clkin(stub_device, tmp_path, monkeypatch, text, expected):
    h = HackRF()
    seen = []
    monkeypatch.setattr(h, "_run", lambda argv, **k: (seen.append(argv), (text, "", 0))[1])
    assert h.clkin_detected() is expected
    assert seen == [["clock", "-i"]]
    monkeypatch.setattr(h, "_run", lambda argv, **k: ("Usage:\n", "", 0))
    with pytest.raises(HackRFDeviceError, match="did not report"):
        h.clkin_detected()


def test_clock_outputs(ran):
    h, calls = ran
    h.set_clkout(True)
    h.set_clkout(False)
    h.set_p1("trigger_in")
    h.set_p2("trigger_out")
    assert [a for a, _ in calls] == [["clock", "-o", "1"], ["clock", "-o", "0"],
                                     ["clock", "-1", "trigger_in"], ["clock", "-2", "trigger_out"]]
    for f, bad in ((h.set_p1, "clkout"), (h.set_p2, "clkin")):
        with pytest.raises(HackRFValueError, match="one of"):
            f(bad)


# ---- hackrf_spiflash -------------------------------------------------------
def test_flash_options(ran, caplog):
    h, calls = ran
    h.spiflash_read("a.bin", 256, address=0x1000)
    h.spiflash_write("f.bin", confirm=True)
    h.spiflash_write("f.bin", confirm=True, address=4096, reset=True,
                     skip_compatibility_check=True)
    assert "NOT check" in caplog.text
    h.spiflash_clear_status(confirm=True)
    assert [a for a, _ in calls] == [
        ["spiflash", "-r", "a.bin", "-a", "4096", "-l", "256"],
        ["spiflash", "-w", "f.bin"],
        ["spiflash", "-w", "f.bin", "-a", "4096", "-i", "-R"],
        ["spiflash", "-c"]]
    assert all(k.get("uninterruptible") for _, k in calls[1:])
    for f in (lambda: h.spiflash_write("f.bin", skip_compatibility_check=True),
              h.spiflash_clear_status):
        with pytest.raises(HackRFValueError, match="confirm=True"):
            f()
    assert len(calls) == 4


# ---- hackrf_info -----------------------------------------------------------
INFO = """hackrf_info version: 2026.01.3
libhackrf version: 2026.01.3 (0.10)
Found HackRF
Index: 0
Serial number: 0000000000000000457863c82f3a1b5f
Board ID Number: 5 (HackRF Pro)
Firmware Version: 2026.01.3 (API:1.10)
Part ID Number: 0xa000cb3c 0x00674746
Hardware Revision: r1.2
Hardware appears to have been manufactured by Great Scott Gadgets.
Hardware supported by installed firmware:
    HackRF Pro
Opera Cake found, address: 0
Opera Cake found, address: 3
Self-test FAIL:
mixer: RFFC5072, ID: 1111, rev: 1, FAIL
clock: Si5351, PASS
  no colon here
There is 1 other device on the same USB bus.
You may have problems at high sample rates.

Found HackRF
Index: 1
Serial number: 000000000000000088869dc3
Board ID Number: 2 (HackRF One)
Firmware Version: 2021.03.1 (API:1.04)
Operacake found, address: 0x18
This device is on its own USB bus.
"""


def test_info_keeps_everything_the_tool_said():
    info = HackRF.parse_info(INFO)
    a, b = info["boards"]
    assert a["self_test"] == ["mixer: RFFC5072, ID: 1111, rev: 1, FAIL",
                              "clock: Si5351, PASS", "no colon here"]
    assert a["opera_cakes"] == [0, 3] and b["opera_cakes"] == [0x18]
    assert a["hardware_supported_by_installed_firmware"] == "HackRF Pro"
    assert a["hardware_revision"] == "r1.2"
    assert "self_test" not in b and b["index"] == "1"
    assert "There is 1 other device on the same USB bus." in info["warnings"]


def test_detect_reports_a_failed_self_test(stub_device):
    h = stub_device(info=dict(stdout_lines=INFO.splitlines()))
    a, b = h.detect()["boards"]
    assert len(a["self_test_failures"]) == 3 and b["self_test_failures"] == []
    assert a["opera_cakes"] == [0, 3] and a["hardware_revision"] == "r1.2"


def test_hrf_json(stub_device, tmp_path, monkeypatch, capsys):
    h = stub_device(info=dict(stdout_lines=INFO.splitlines()), transfer={}, sweep={})
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    def hrf(*args):
        app = cli.HackRFCLI(["--tools-dir", h.tools_dir, *args])
        app.main(app.getArgs())
        return json.loads(capsys.readouterr().out)       # nothing else on stdout
    assert hrf("info", "--json") == HackRF.parse_info(INFO)
    det = hrf("detect", "--json")
    assert det["ready"] is True and det["count"] == 2
    assert hrf("doctor", "--json")["problems"] == []
    with pytest.raises(HackRFValueError, match="--json"):
        hrf("info", "--json", "--raw")


def test_hrf_json_without_a_board(stub_device, tmp_path, monkeypatch, capsys):
    h = stub_device(info=dict(stdout_lines=["hackrf_info version: 2026.01.3",
                                            "No HackRF boards found."], exit_code=1))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    app = cli.HackRFCLI(["--tools-dir", h.tools_dir, "detect", "--json"])
    with pytest.raises(SystemExit) as e:
        app.main(app.getArgs())
    assert e.value.code == 1
    det = json.loads(capsys.readouterr().out)
    assert det["found"] is False and "No HackRF boards found" in det["problem"]
