#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_tools.py'
#   The scripts in tools/ run end to end against stub binaries, on every CI
#   platform. They are not part of the package, so this is all that keeps
#   them working as the library changes.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import importlib.util
import json
import os
import re
import subprocess
import sys

import pytest

TOOLS = os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools")
REFERENCE = os.path.join(os.path.dirname(__file__), "fm_reference")


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(TOOLS, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _script(name, *args, cwd=None):
    return subprocess.run([sys.executable, os.path.join(TOOLS, name + ".py"), *args],
                          capture_output=True, text=True, cwd=cwd, timeout=120)


@pytest.mark.parametrize("name", ["hackrfpy_diagnostics", "throughput_sweep",
                                  "soak_test", "gain_survey", "check_recording",
                                  "verify_hackrf_stdout", "hrf_check",
                                  "new_features_check"])
def test_help(name):
    r = _script(name, "--help")
    assert r.returncode == 0, r.stderr
    assert "usage" in r.stdout.lower()


def test_check_recording_on_reference_captures(capsys):
    assert _load("check_recording").main([REFERENCE]) == 0
    out = capsys.readouterr().out
    assert out.count("PASS") + out.count("WARN") == 2
    assert "no newline translation" in out


SAMPLE_DATA = os.path.join(os.path.dirname(TOOLS), "examples", "sample_data")


def test_sample_data_is_present_and_intact(capsys):
    # the README's "Sample Data" section points here; it was deleted once
    from hackrfpy import load_iq, read_sigmf_meta
    names = sorted(f for f in os.listdir(SAMPLE_DATA) if f.endswith(".iq"))
    assert names == ["fm_2Msps.iq", "ism433_2Msps.iq", "ism915_2Msps.iq"]
    iq = load_iq(os.path.join(SAMPLE_DATA, "fm_2Msps.iq"))      # the README snippet
    meta = read_sigmf_meta(os.path.join(SAMPLE_DATA, "fm_2Msps.iq"))
    assert len(iq) == 1_000_000 and meta["global"]["core:sample_rate"] == 2e6
    assert _load("check_recording").main([SAMPLE_DATA]) == 0
    assert "FAIL" not in capsys.readouterr().out


def test_check_recording_flags_damage(tmp_path, capsys):
    from hackrfpy import write_sigmf_meta
    good = bytes(range(256)) * 400
    p = tmp_path / "translated.iq"
    p.write_bytes(good.replace(b"\n", b"\r\n") + b"\x00")       # odd length too
    q = tmp_path / "changed.iq"
    q.write_bytes(good)
    write_sigmf_meta(str(q), 1e8, 8e6, extra={"hackrfpy:sha256": "0" * 64,
                                              "hackrfpy:samples_requested": 1,
                                              "hackrf:overruns": 3})
    assert _load("check_recording").main([str(tmp_path)]) == 1
    out = capsys.readouterr().out
    for want in ("newline translation", "odd size", "sha256 differs",
                 "1 samples were requested", "3 overrun(s)"):
        assert want in out


def test_throughput_sweep(stub_device, tmp_path, capsys):
    h = stub_device(transfer=dict(honor_n=True))
    rc = _load("throughput_sweep").main(
        ["--rates", "2", "--seconds", "0.01", "--tools-dir", h.tools_dir,
         "--out", str(tmp_path)])
    assert rc == 0
    rows = json.loads(next(tmp_path.glob("throughput_*.json")).read_text())["rows"]
    assert [r["path"] for r in rows] == ["file", "stream", "receiver"]
    assert rows[0]["samples"] == rows[0]["wanted"] == 20000
    assert "Highest rate" in capsys.readouterr().out


def test_gain_survey(stub_device, tmp_path, capsys):
    h = stub_device(transfer=dict(honor_n=True))
    rc = _load("gain_survey").main(["--lna", "0,8", "--vga", "0,10", "--seconds", "0.01",
                                    "--tools-dir", h.tools_dir, "--out", str(tmp_path)])
    assert rc == 0
    assert len(next(tmp_path.glob("gain_survey_*.csv")).read_text().splitlines()) == 5
    assert "Everything clips" in capsys.readouterr().out   # the pattern hits 127


def test_soak_test(stub_device, tmp_path):
    h = stub_device(transfer=dict(stdout_flood=1 << 26))
    rc = _load("soak_test").main(["--minutes", "0.001", "--cycle", "0.05", "--rate", "2",
                                  "--tools-dir", h.tools_dir, "--out", str(tmp_path)])
    rows = [json.loads(x) for x in
            next(tmp_path.glob("soak_*.jsonl")).read_text().splitlines()]
    assert len(rows) == 1 and "error" not in rows[0], rows
    assert rows[0]["samples"] > 0 and rc in (0, 1)


def test_verify_hackrf_stdout(stub_device, tmp_path):
    # Windows: the stub writes through the C runtime in text mode, like
    # hackrf_transfer.exe, so the script must find the translation. Elsewhere
    # there is no text mode and everything must come out clean.
    stub_device(transfer=dict(honor_n=True, crt_text=True))
    tool = os.path.join(str(tmp_path), "hackrf_transfer" + (".bat" if os.name == "nt" else ""))
    r = _script("verify_hackrf_stdout", "--tool", tool, "--rates", "1", "--seconds", "0.1",
                cwd=str(tmp_path))
    found = list(tmp_path.glob("verify_hackrf_stdout_*/result.json"))
    assert found, f"no result.json\n{r.stdout}\n{r.stderr}"
    rows = json.loads(found[0]
                      .read_text())["rows"]
    verdicts = {r_["path"]: r_["verdict"] for r_ in rows}
    assert verdicts["file"] == "CLEAN"
    if os.name == "nt":
        assert r.returncode == 1
        assert verdicts["pipe"] == verdicts["shell"] == "NEWLINE TRANSLATION"
    else:
        assert r.returncode == 0, r.stdout + r.stderr
        assert verdicts["pipe"] == verdicts["shell"] == "CLEAN"


# ---------------------------------------------------------------------
# hrf_check: a small fake board, so its verdicts can be tested both ways
# ---------------------------------------------------------------------
FAKE_TRANSFER = """
import os, signal, sys, time
a, stop = sys.argv, []
if "-h" in a:
    print("[-B]"); sys.exit(0)
for name in ("SIGINT", "SIGBREAK"):
    if hasattr(signal, name):
        signal.signal(getattr(signal, name), lambda *_: stop.append(1))
target = a[a.index("-r") + 1]
left = 2 * int(a[a.index("-n") + 1]) if "-n" in a else None
if SHORT and left:
    left -= 512
if target == "-":
    fd = sys.stdout.fileno()
    if os.name == "nt":
        import msvcrt
        msvcrt.setmode(fd, os.O_BINARY)
else:
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0))
block = bytes(range(256)) * 512
try:
    while not stop and left != 0:
        k = os.write(fd, block if left is None else block[:left])
        left = None if left is None else left - k
        if left is None:
            time.sleep(0.03)               # about 2 Msps
except OSError:
    sys.exit(1)
if "-B" in a:
    sys.stderr.write("Transfer statistics:\\n2 bytes transferred by M0\\n"
                     "2 bytes transferred by M4\\n0 overruns, longest 0 bytes\\n")
"""
FAKE_SPIFLASH = """
import sys
a = sys.argv
if "-r" in a:
    n = int(a[a.index("-l") + 1]) if "-l" in a else 1 << 20
    data = bytes(range(256)) * 4096
    if SHORT and "-l" in a:
        data = data[1:]
    open(a[a.index("-r") + 1], "wb").write(data[:n])
"""
FAKE_SWEEP = """
import sys
a, rows = sys.argv, []
for _ in range(int(a[a.index("-N") + 1]) if "-N" in a else 1):
    for lo in (88, 98, 93, 103):
        rows.append(f"2026-12-23, 10:00:00.000000, {lo}000000, {lo + 5}000000, "
                    "1000000.00, 20, -70.1, -71.2, -72.3, -73.4, -74.5")
text = chr(10).join(rows) + chr(10)
if "-r" in a:
    open(a[a.index("-r") + 1], "w").write(text)
else:
    sys.stdout.write(text)
"""


def _fake_board(stub_device, short=False):
    h = stub_device(info={}, transfer={}, sweep={}, clock={}, operacake={}, debug={},
                    spiflash={}, cpldjtag={})
    with open(os.path.join(os.path.dirname(__file__), "fixtures", "hackrf_info.txt")) as f:
        info = f.read()
    say = "import sys\nsys.stdout.write({!r})\n".format
    for name, body in {"info": say(info), "transfer": FAKE_TRANSFER, "sweep": FAKE_SWEEP,
                       "clock": say("clock 0: on\n"), "debug": say("[  0] -> 0x11\n"),
                       "operacake": say("Opera Cakes found: None\n"),
                       "spiflash": FAKE_SPIFLASH, "cpldjtag": say("")}.items():
        path = os.path.join(h.tools_dir, "hackrf_" + name)
        body = f"SHORT = {short}\n" + body
        # conftest's launchers: a script on POSIX, name.bat -> name.py on Windows
        with open(path + ".py" if os.name == "nt" else path, "w") as f:
            f.write(body if os.name == "nt" else f"#!{sys.executable}\n{body}")
    return h.tools_dir


def _hrf_check(tools_dir, tmp_path, *args):
    mod = _load("hrf_check")
    # leave out what was already running, e.g. hackrf-web or another test run
    real = mod.system_hackrf_processes
    before = {re.findall(r"\d+", p)[0] for p in real() or []}
    mod.system_hackrf_processes = lambda: [
        p for p in real() or [] if re.findall(r"\d+", p)[0] not in before]
    rc = mod.main(["--tools-dir", tools_dir, "--out", str(tmp_path / "out"),
                   "--rate", "2", *args])
    folder = next(p for p in (tmp_path / "out").iterdir() if p.is_dir())
    report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    return rc, {c["id"]: c for c in report["checks"]}, folder


def test_hrf_check_passes_on_a_working_board(stub_device, tmp_path, monkeypatch):
    monkeypatch.delenv("HACKRFPY_TOOLS_DIR", raising=False)
    rc, checks, folder = _hrf_check(_fake_board(stub_device), tmp_path, "--reset")
    bad = {i: c["notes"] for i, c in checks.items() if c["status"] not in ("PASS", "INFO")}
    assert not bad and rc == 0, bad
    assert len(checks) == 15
    # never transmits, never writes: only dry runs and refusals may mention it
    for c in checks.values():
        for r in c["runs"]:
            cmd = r["command"].split()
            if cmd[1] in ("tx", "cpldjtag") or cmd[1:3] == ["spiflash", "write"]:
                assert "-h" in cmd or "--print-cmd" in cmd or r["exit"] == 2, r
    text = (folder / "report.json").read_text(encoding="utf-8")
    assert "457863c82b4f3f" not in text and "SERIAL1" in text
    assert folder.with_suffix(".zip").is_file()


def test_hrf_check_reports_what_is_broken(stub_device, tmp_path):
    rc, checks, _ = _hrf_check(_fake_board(stub_device, short=True), tmp_path,
                               "--only", "flash,rx,stdout")
    assert rc == 1 and set(checks) == {"board", "flash", "rx", "stdout"}
    assert "doesn't match" in str(checks["flash"]["notes"])
    assert "samples, not 1000000" in str(checks["rx"]["notes"])
    assert "expected 2000000" in str(checks["stdout"]["notes"])


def test_hrf_check_without_a_board(stub_device, tmp_path):
    h = stub_device(info=dict(stdout_lines=["No HackRF boards found.\n"], exit_code=1),
                    transfer={}, sweep={})
    rc, checks, _ = _hrf_check(h.tools_dir, tmp_path, "--only", "rx")
    assert rc == 2 and checks["rx"]["status"] == "SKIP"


def test_hrf_check_stopped_early_still_reports(stub_device, tmp_path, monkeypatch):
    mod = _load("hrf_check")

    def interrupted(s, c):
        s.hrf("mode")
        raise KeyboardInterrupt

    monkeypatch.setattr(mod, "check_rx", interrupted)
    mod.main(["--tools-dir", _fake_board(stub_device), "--out", str(tmp_path / "out"),
              "--only", "rx,scan"])
    report = json.loads(next((tmp_path / "out").glob("*/report.json")).read_text(encoding="utf-8"))
    assert [(c["id"], c["status"]) for c in report["checks"]] == [("board", "PASS"),
                                                                  ("rx", "SKIP")]
    assert len(report["checks"][1]["runs"]) == 1


def test_reports_hide_the_board_ids_in_every_form():
    redact = _load("hackrfpy_diagnostics").Redactor(True)
    redact.add_serials(["0000000000000000457863c82b4f3f"])
    for text in ("Serial number: 0000000000000000457863c82b4f3f\n"
                 "Part ID Number: 0xa0001234 0x00561234",
                 "{'serial_number': '0000000000000000457863c82b4f3f', "
                 "'part_id_number': '0xa0001234 0x00561234', 'index': '0'}"):
        out = redact(text)
        assert "457863c82b4f3f" not in out and "1234" not in out, out
    assert "'index': '0'" in out                    # and nothing else is eaten


def test_burst_detector_tells_a_burst_from_noise():
    import numpy as np

    from hackrfpy import load_iq
    path = os.path.join(os.path.dirname(TOOLS), "examples", "collect_sample_data.py")
    spec = importlib.util.spec_from_file_location("collect_sample_data", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rng = np.random.default_rng(0)
    iq = rng.normal(0, 0.012, 1_000_000) + 1j * rng.normal(0, 0.012, 1_000_000) + 0.02
    assert mod._burst_ratio_db(iq) < 1
    iq[500_000:510_000] = (iq[500_000:510_000] - 0.02) * 5 + 0.02        # 5 ms, +14 dB
    assert mod._burst_ratio_db(iq) > 10
    # the shipped recordings hold no burst, which is what their README says
    for name in ("ism433", "ism915"):
        assert mod._burst_ratio_db(load_iq(
            os.path.join(SAMPLE_DATA, f"{name}_2Msps.iq"))) < mod.BURST_DB


def test_diagnostics_redacts_names_before_escaping():
    # json.dumps writes the accent as \\u00e9; redacting afterwards missed it
    mod = _load("hackrfpy_diagnostics")
    s = mod.Session.__new__(mod.Session)
    s.red = mod.Redactor(False)
    s.red.subs = [(re.compile("José"), "USER")]
    assert "Jos" not in json.dumps(s.scrub({"p": ["/home/José/x.py"], "José": 1}))
