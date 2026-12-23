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
                                  "verify_hackrf_stdout"])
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
