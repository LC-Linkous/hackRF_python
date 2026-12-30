#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_real_tool.py'
#   hackrfpy against the REAL hackrf_transfer and hackrf_sweep, built from Great Scott
#   Gadgets' source with tests/realtool/fakelib.c standing in for the board.
#   The stubs elsewhere imitate the tool; these use its actual shutdown order,
#   statistics output and option handling. Run by the linux-real-tool CI job:
#
#     tests/realtool/build.sh <hackrf checkout at a new tag> /tmp/rt/new
#     tests/realtool/build.sh <hackrf checkout at v2021.03.1> /tmp/rt/old
#     HACKRFPY_REAL_TOOL=/tmp/rt/new HACKRFPY_REAL_TOOL_OLD=/tmp/rt/old \
#         pytest tests/test_real_tool.py
#
#   Skipped when those variables aren't set.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import json
import os
import subprocess
import sys
import time
from datetime import datetime

import numpy as np
import pytest

from hackrfpy import HackRF, read_sigmf_meta
from hackrfpy.exceptions import HackRFDeviceError

NEW = os.environ.get("HACKRFPY_REAL_TOOL")
OLD = os.environ.get("HACKRFPY_REAL_TOOL_OLD")
pytestmark = pytest.mark.skipif(not NEW, reason="HACKRFPY_REAL_TOOL not set")
RATE = 8e6
PATTERN = bytes(range(256))           # what fakelib.c sends, repeated


def _pattern(nbytes):
    return (PATTERN * (nbytes // 256 + 1))[:nbytes]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("FAKE_OVR", raising=False)


def test_file_capture_exact_with_summary(tmp_path):
    h = HackRF(tools_dir=NEW)
    out = tmp_path / "a.iq"
    h.capture(100e6, RATE, num_samples=2_000_000, out=str(out), buffer_stats=True)
    s = h.last_transfer_stats
    assert s["samples_written"] == 2_000_000 and out.read_bytes() == _pattern(4_000_000)
    assert s["overruns"] == 0 and s["totals"] is not None
    assert s["total_time_s"] is not None


def test_stream_gets_summary_after_interrupt_and_bytes_intact():
    h = HackRF(tools_dir=NEW)
    n = int(RATE * 1.5)
    iq = h.capture_array(100e6, RATE, n, buffer_stats=True)
    assert h.encode_iq(iq) == _pattern(2 * n)
    s = h.last_transfer_stats
    assert s["totals"] is not None, "end-of-run summary lost at shutdown"
    assert s["overruns"] == 0
    assert h.last_newline_repair["translated"] is False     # no text mode here


def test_summary_survives_closing_after_a_pause():
    # read, stop reading for a while, then close: the usual open_receiver
    # pattern. The pipe is full by then and hackrf_transfer is stuck in a
    # write inside its USB callback; its summary only comes if hackrfpy keeps
    # draining the pipe while it shuts down (closing the pipe kills it).
    h = HackRF(tools_dir=NEW)
    with h.open_receiver(100e6, RATE, buffer_stats=True) as rx:
        rx.read(int(RATE * 0.1))
        time.sleep(0.3)
    assert rx.transfer_stats["totals"] is not None, "summary lost at shutdown"


def test_receiver_pause_is_counted():
    h = HackRF(tools_dir=NEW)
    with h.open_receiver(100e6, RATE, buffer_stats=True) as rx:
        rx.read(int(RATE * 0.2))
        time.sleep(0.5)                  # far past the ~130 ms libhackrf holds
        rx.read(int(RATE * 1.0))
    assert rx.transfer_stats["overruns"] >= 1


def test_strict_raises_and_sidecar_records_it(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_OVR", "2")
    h = HackRF(tools_dir=NEW)
    out = str(tmp_path / "a.iq")
    with pytest.raises(HackRFDeviceError, match="2 overrun"):
        h.capture(100e6, RATE, num_samples=1_000_000, out=out, strict=True)
    assert read_sigmf_meta(out)["global"]["hackrf:overruns"] == 2


def test_segment_start_times(tmp_path):
    class Two(HackRF):
        left = 2

        def estimate_capture(self, *a, **k):
            if not self.left:
                raise KeyboardInterrupt
            self.left -= 1
            return super().estimate_capture(*a, **k)
    files = Two(tools_dir=NEW).capture(100e6, 2e6, segment_secs=0.5,
                                       out=str(tmp_path / "s.iq"))
    t = [datetime.fromisoformat(read_sigmf_meta(f)["captures"][0]["core:datetime"])
         for f in files]
    gap = (t[1] - t[0]).total_seconds() - 0.5
    assert 0 <= gap < 0.5, gap


INFO = """#!/bin/sh
echo 'hackrf_info version: 2026.01.3
libhackrf version: 2026.01.3 (0.9)
Found HackRF
Index: 0
Serial number: 0000000000000000457863c82f3a1b5f
Board ID Number: 2 (HackRF One)
Firmware Version: 2026.01.3 (API:1.10)
Part ID Number: 0xa000cb3c 0x00614f5e'
"""


@pytest.mark.parametrize("answers, sends", [("", False), ("wired\ndummy load\nno\n", True)])
def test_new_features_check(tmp_path, monkeypatch, answers, sends):
    # the hardware check itself, on the simulated board. It transmits and powers
    # the antenna port only after its question is answered.
    import zipfile
    if sends:                   # a wire: any board that starts gives the pulse
        monkeypatch.setenv("FAKE_TRIGGER", str(tmp_path / "wire"))
    tools = tmp_path / "bin"
    tools.mkdir()
    for f in os.listdir(NEW):
        os.symlink(os.path.join(NEW, f), tools / f)
    (tools / "hackrf_info").write_text(INFO)
    (tools / "hackrf_info").chmod(0o755)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = subprocess.run([sys.executable, "tools/new_features_check.py", "--tools-dir",
                        str(tools), "--out", str(tmp_path / "out"), "--tx", "433.92M",
                        "--bias-tee", "--trigger-from", "1b5f"],
                       input=answers, capture_output=True, text=True, cwd=root, timeout=300)
    with zipfile.ZipFile(next((tmp_path / "out").glob("*new_features*.zip"))) as z:
        report = json.loads(z.read("report.json"))
        text = "".join(z.read(n).decode() for n in z.namelist() if not n.startswith("iq/"))
        assert "iq/ours.wav" in z.namelist()
    assert "457863c82f3a1b5f" not in text and "0xa000cb3c" not in text
    state = {c["id"]: (c["status"], c["notes"]) for c in report["checks"]}
    assert r.returncode == 0 and not [v for v in state.values() if v[0] == "FAIL"], state
    argvs = [p["argv"] for c in report["checks"] for p in c["data"].get("processes", [])]
    assert any("-t" in a or "-c" in a for a in argvs if "transfer" in a[0]) is sends
    assert ("tx_stream" in state) is sends
    pulse = [c for c in report["checks"] if c["id"] == "trigger_pulse"]
    assert len(pulse) == sends
    if pulse:                   # it waited, and the other board started it
        assert pulse[0]["data"]["armed_s"] <= pulse[0]["data"]["other_started_s"]
        assert pulse[0]["data"]["lag_samples"] is not None
    assert "bias_tee" not in state
    assert not [a for a in argvs if "-p" in a and a[a.index("-p") + 1] != "0"]


@pytest.mark.skipif(not OLD, reason="HACKRFPY_REAL_TOOL_OLD not set")
def test_old_tools_without_b(tmp_path):
    h = HackRF(tools_dir=OLD)
    out = tmp_path / "a.iq"
    h.capture(100e6, RATE, num_samples=1_000_000, out=str(out), buffer_stats=True)
    assert out.stat().st_size == 2_000_000
    assert h.last_transfer_stats["overruns"] is None        # unknown, not 0
    iq = h.capture_array(100e6, RATE, 500_000, buffer_stats=True)
    assert h.encode_iq(iq) == _pattern(1_000_000)          # no usage text in it


def test_verify_script_finds_no_translation(tmp_path):
    tools = os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools")
    r = subprocess.run([sys.executable, os.path.join(tools, "verify_hackrf_stdout.py"),
                        "--tool", os.path.join(NEW, "hackrf_transfer"),
                        "--rates", "2,8", "--seconds", "0.25"],
                       capture_output=True, text=True, cwd=tmp_path, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    rows = json.loads(next(tmp_path.glob("verify_*/result.json")).read_text())["rows"]
    assert {x["verdict"] for x in rows} == {"CLEAN"}


@pytest.mark.parametrize("stats", [False, True])
def test_receiver_stopped_from_another_thread(stats):
    import threading
    for tool in filter(None, (NEW, OLD)):
        rx = HackRF(tools_dir=tool).open_receiver(100e6, RATE, buffer_stats=stats)
        got = []
        reader = threading.Thread(target=lambda: got.extend(len(b) for b in rx.blocks()),
                                  daemon=True)
        reader.start()
        deadline = time.monotonic() + 10
        while not got and time.monotonic() < deadline:
            time.sleep(0.01)
        t0 = time.monotonic()
        rx.stop()
        assert time.monotonic() - t0 < 5
        assert got and rx._proc.poll() is not None and not rx.is_alive()
        reader.join(5)
        assert not reader.is_alive()
        if stats and tool == NEW:
            assert rx.transfer_stats["totals"] is not None      # the real summary


@pytest.mark.parametrize("pause", [0, 0.5])
def test_antenna_power_is_off_after_closing(tmp_path, monkeypatch, pause):
    # The board only drops antenna power when the tool tells it to go idle.
    # After a pause the pipe is full and the tool is stuck in a write, so a
    # teardown that closes the pipe kills it first and the power stays on.
    state = tmp_path / "bias"
    monkeypatch.setenv("FAKE_BIAS", str(state))
    for tool in filter(None, (NEW, OLD)):
        h = HackRF(tools_dir=tool)
        with h.open_receiver(100e6, RATE, bias_tee=True) as rx:
            rx.read(100_000)
            assert state.read_text() == "1"
            time.sleep(pause)
        assert state.read_text() == "0"
        with h.capture_stream(100e6, RATE, bias_tee=True) as blocks:
            next(iter(blocks))
            assert state.read_text() == "1"
            time.sleep(pause)
        assert state.read_text() == "0"


def test_antenna_power_is_switched_off_by_default(tmp_path, monkeypatch):
    # switched off, not just left alone: the board may remember an earlier "on"
    state = tmp_path / "bias"
    monkeypatch.setenv("FAKE_BIAS", str(state))
    for tool in filter(None, (NEW, OLD)):
        state.write_text("1")
        with HackRF(tools_dir=tool).open_receiver(100e6, RATE) as rx:
            rx.read(100_000)
            assert state.read_text() == "0"


def test_out_of_spec_is_accepted_by_the_real_tool(tmp_path):
    # new tools want -F for this, old ones don't know -F and would answer it
    # with their usage text, exit 0 and no file
    for tool in filter(None, (NEW, OLD)):
        h = HackRF(tools_dir=tool)
        h.allow_out_of_spec = True
        for freq, rate in ((500e3, 8e6), (100e6, 1e6)):
            out = tmp_path / "a.iq"
            h.capture(freq, rate, num_samples=100_000, out=str(out))
            assert out.stat().st_size == 200_000
            out.unlink()


def test_sigmf_reader_opens_a_recording(tmp_path):
    sigmffile = pytest.importorskip("sigmf.sigmffile")
    out = tmp_path / "a.iq"
    h = HackRF(tools_dir=NEW)
    h.capture(100e6, RATE, num_samples=100_000, out=str(out))
    f = sigmffile.fromfile(str(tmp_path / "a.sigmf-meta"))
    assert len(f.read_samples()) == 100_000


@pytest.mark.parametrize("bound", [{"duration": 0.5}, {"num_samples": 4_000_000}])
def test_segments_stop_at_the_total(tmp_path, bound):
    files = HackRF(tools_dir=NEW).capture(100e6, RATE, segment_secs=0.2, sigmf=False,
                                          out=str(tmp_path / "s.iq"), **bound)
    assert [os.path.getsize(f) // 2 for f in files] == [1_600_000, 1_600_000, 800_000]


def test_stream_honours_duration():
    got = sum(len(b) for b in HackRF(tools_dir=NEW).capture(
        100e6, RATE, to_stdout=True, duration=0.25))
    assert got == 2_000_000


def test_antenna_power_is_off_after_ctrl_c(tmp_path):
    # as in a terminal: the whole process group gets the interrupt
    import signal
    state = tmp_path / "bias"
    code = ("from hackrfpy import HackRF\n"
            f"with HackRF(tools_dir={NEW!r}).open_receiver(100e6, 8e6, bias_tee=True) as rx:\n"
            "    rx.read(100_000); print('up', flush=True)\n"
            "    while True: rx.read(100_000)\n")
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, start_new_session=True,
                         env={**os.environ, "FAKE_BIAS": str(state)})
    assert p.stdout.readline().strip() == b"up" and state.read_text() == "1"
    os.killpg(p.pid, signal.SIGINT)
    _, err = p.communicate(timeout=30)
    assert b"KeyboardInterrupt" in err
    assert state.read_text() == "0"


@pytest.mark.parametrize("body", [
    "keep = h.capture(1e8, 8e6, out='/dev/null', bias_tee=True); time.sleep(0.5)",
    "threading.Thread(target=h.capture, args=(1e8, 8e6), kwargs=dict(out='/dev/null', "
    "duration=60, bias_tee=True), daemon=True).start(); time.sleep(0.5)",
    "h.set_mode('tx'); keep = h.transmit(1e8, 8e6, SRC, repeat=True, bias_tee=True); "
    "time.sleep(0.5)",
    "keep = h.open_receiver(1e8, 8e6, bias_tee=True); keep.read(1000)"],
    ids=["file", "timed", "tx", "stream"])
def test_killed_parent_lets_the_tool_close_the_board(tmp_path, body):
    # with nobody left to read its messages, the tool used to die of SIGPIPE
    # before hackrf_close(), and antenna power stayed on
    state, src = tmp_path / "bias", tmp_path / "s.iq"
    src.write_bytes(bytes(2000))
    p = subprocess.Popen([sys.executable, "-c",
                          "import threading, time\nfrom hackrfpy import HackRF\n"
                          f"SRC = {str(src)!r}\nh = HackRF(tools_dir={NEW!r})\n{body}\n"
                          "print('up', flush=True)\ntime.sleep(60)"],
                         stdout=subprocess.PIPE, env={**os.environ, "FAKE_BIAS": str(state)})
    while p.stdout.readline().strip() != b"up":
        assert p.poll() is None
    assert state.read_text() == "1"
    p.kill()
    p.wait()
    until = time.monotonic() + 5
    while state.read_text() != "0" and time.monotonic() < until:
        time.sleep(0.05)
    assert state.read_text() == "0", "the tool died before hackrf_close()"


def test_fire_and_forget_outlives_its_parent(tmp_path):
    out = tmp_path / "a.iq"
    code = ("from hackrfpy import HackRF; import time\n"
            f"h = HackRF(tools_dir={NEW!r}); h.backstop_rx = False\n"
            f"p = h.capture(1e8, 2e6, out={str(out)!r}, sigmf=False)\n"
            "time.sleep(0.5); print(p._proc.pid, flush=True)")
    pid = int(subprocess.run([sys.executable, "-c", code], capture_output=True,
                             timeout=30).stdout)
    try:
        time.sleep(2.5)                       # it prints a line every second
        size = out.stat().st_size
        time.sleep(1)
        assert out.stat().st_size > size
    finally:
        os.kill(pid, 2)


# ---- hackrf_sweep ----------------------------------------------------------
@pytest.fixture(params=["new", "old"])
def sweeper(request, monkeypatch):
    tools = {"new": NEW, "old": OLD}[request.param]
    if not tools or not os.path.exists(os.path.join(tools, "hackrf_sweep")):
        pytest.skip("hackrf_sweep was not built")
    monkeypatch.setenv("FAKE_TONES", "98.4,433.9,915.3")
    return HackRF(tools_dir=tools)


def test_sweep_finds_the_tone(sweeper):
    p = list(sweeper.sweep_passes(88e6, 108e6, bin_width=100e3, num_sweeps=2))
    assert len(p) == 2 and p[0]["contiguous"]
    peak = p[0]["start"] + (int(np.argmax(p[0]["level"])) + 0.5) * p[0]["bin_width"]
    assert abs(peak - 98.4e6) < 200e3


def test_split_ranges_reads_the_same_and_faster(sweeper):
    freqs, got, rate = [98.4e6, 433.9e6, 915.3e6], {}, {}
    for split in (False, True):
        times, updates = [], []
        sweeper.monitor_frequencies(
            freqs, split_ranges=split,
            on_update=lambda u: (times.append(time.monotonic()), updates.append(u),
                                 len(updates) < 10)[-1])
        assert all(None not in u.values() for u in updates)
        got[split], rate[split] = updates[0], 9 / (times[-1] - times[0])
    assert all(abs(got[True][f] - got[False][f]) < 3 for f in freqs)
    assert rate[True] > 3 * rate[False]


def test_sweep_switches_antenna_power_off(sweeper, tmp_path, monkeypatch):
    state = tmp_path / "bias"
    monkeypatch.setenv("FAKE_BIAS", str(state))
    with sweeper.sweep_stream(88e6, 108e6, bias_tee=True) as rows:
        next(rows)
        until = time.monotonic() + 5            # the tool sends it after starting
        while not state.exists() and time.monotonic() < until:
            time.sleep(0.01)
        assert state.read_text() == "1"
        time.sleep(0.5)
    assert state.read_text() == "0"


# ---- crystal correction and explicit tuning --------------------------------
def _settings(res):
    # what the tool says it set
    return [ln for ln in res[1].decode().splitlines() if "set_sample_rate" in ln
            or "set_freq" in ln]


@pytest.mark.parametrize("ppm", [1, 10, 37, -5, -20])
def test_our_correction_is_the_tools_correction(tmp_path, ppm):
    for tool in filter(None, (NEW, OLD)):
        h, out = HackRF(tools_dir=tool), str(tmp_path / "a.iq")
        for freq, rate in ((1e9, 8e6), (433_920_001, 2.4e6), (5_999_999_999, 19_999_999)):
            a, b, plain = (_settings(h.capture(freq, rate, num_samples=1000, out=out,
                                               sigmf=False, **k))
                           for k in (dict(ppm=ppm), dict(ppm=ppm, ppm_native=True), {}))
            assert a == b != plain and len(a) == 2


def test_explicit_tuning_is_understood(tmp_path):
    for tool in filter(None, (NEW, OLD)):
        h = HackRF(tools_dir=tool)
        for freq, tuning in ((100e6, (2.6e9, 2.5e9, "low")), (5e9, (2.6e9, 2.4e9, "high")),
                             (2.6e9, (2.6e9, 0, "bypass"))):
            err = h.capture(freq, RATE, num_samples=1000, out=str(tmp_path / "a.iq"),
                            sigmf=False, explicit_tuning=tuning)[1].decode()
            assert f"explicit tuning specified for {int(freq)}" in err.replace("/", " ")


# ---- hardware trigger ------------------------------------------------------
@pytest.fixture(params=["new", "old"])
def wired(request, tmp_path, monkeypatch):
    # two boards, trigger output to trigger input
    tools = {"new": NEW, "old": OLD}[request.param]
    if not tools:
        pytest.skip("no old tools")
    monkeypatch.setenv("FAKE_TRIGGER", str(tmp_path / "wire"))
    monkeypatch.chdir(tmp_path)
    return HackRF(tools_dir=tools), HackRF(tools_dir=tools), tmp_path


def _in_background(f):
    import threading
    result = []

    def run():
        try:
            result.append(f())
        except Exception as e:
            result.append(e)
    t = threading.Thread(target=run)
    t.start()
    return t, result


@pytest.mark.parametrize("secs", [0.2, 1.5])
def test_one_board_starts_another(wired, secs):
    import threading
    a, b, tmp = wired
    armed = threading.Event()
    t, result = _in_background(lambda: a.capture(
        100e6, RATE, duration=secs, out="a.iq", trigger=True, on_armed=armed.set))
    assert armed.wait(10)
    time.sleep(0.5)
    assert t.is_alive() and os.path.getsize("a.iq") == 0        # really waiting
    started = datetime.now().astimezone()
    b.capture(100e6, RATE, num_samples=1000, out="b.iq")
    t.join(20)
    assert result[0][2] == 0, result
    assert os.path.getsize("a.iq") == 2 * int(secs * RATE)
    at = datetime.fromisoformat(read_sigmf_meta("a.iq")["captures"][0]["core:datetime"]
                                .replace("Z", "+00:00"))
    assert abs((at - started).total_seconds()) < 1.5     # the pulse, not the arming


def test_no_trigger_gives_up(wired):
    a, _, tmp = wired
    t0 = time.monotonic()
    with pytest.raises(HackRFDeviceError, match="no trigger within 1.5 s"):
        a.capture(100e6, RATE, num_samples=1000, out="a.iq", trigger=True, trigger_timeout=1.5)
    assert time.monotonic() - t0 < 6
    assert os.listdir(tmp) == []                                # no empty recording


def test_triggered_transmit(wired, monkeypatch):
    import threading
    a, b, tmp = wired
    sent, armed = tmp / "sent", threading.Event()
    monkeypatch.setenv("FAKE_TX", str(sent))
    (tmp / "s.iq").write_bytes(bytes(1000))
    a.set_mode("tx")
    t, result = _in_background(lambda: a.transmit(
        100e6, RATE, "s.iq", repeat=True, max_duration=0.5, trigger=True, on_armed=armed.set))
    assert armed.wait(10) and not sent.exists()
    monkeypatch.delenv("FAKE_TX")
    b.capture(100e6, RATE, num_samples=1000, out="b.iq")
    t.join(20)
    assert result[0][2] == 0, result
    want = int(2 * 0.5 * RATE)
    # hackrf-tools of 2021 lose the last block
    assert want - 262144 <= int(sent.read_text()) <= want


def test_ctrl_c_while_waiting_for_a_trigger(wired):
    import signal
    a, _, tmp = wired
    old = signal.signal(signal.SIGALRM, lambda *x: (_ for _ in ()).throw(KeyboardInterrupt()))
    procs, popen = [], subprocess.Popen
    subprocess.Popen = lambda *x, **k: procs.append(popen(*x, **k)) or procs[-1]
    try:
        signal.setitimer(signal.ITIMER_REAL, 1.5)
        with pytest.raises(KeyboardInterrupt):
            a.capture(100e6, RATE, num_samples=1000, out="a.iq", trigger=True)
    finally:
        subprocess.Popen = popen
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
    assert procs and all(p.poll() is not None for p in procs)


def test_triggered_capture_example(wired, monkeypatch, capsys):
    a, _, tmp = wired
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "examples"))
    import triggered_capture as ex
    base = ["x", "--tools-dir", a.tools_dir, "--seconds", "0.2"]
    monkeypatch.setattr(sys, "argv", [*base, "--waiting", "aa", "--starting", "bb"])
    assert ex.main() == 0
    assert "trigger_starting.iq written" in capsys.readouterr().out
    os.remove(tmp / "wire")
    monkeypatch.setattr(sys, "argv", [*base, "--timeout", "1"])
    assert ex.main() == 4
    assert "no trigger" in capsys.readouterr().err


# ---- the small tools -------------------------------------------------------
def test_biast_understands_us(tmp_path, monkeypatch, capsys):
    log = tmp_path / "log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    h = HackRF(tools_dir=NEW)

    def did(f, **k):
        log.write_text("")
        f(**k)
        return log.read_text().split("\n")[:-1]
    # rules: 0 = leave, 1 = off, 2 = on
    assert did(h.bias_tee_reset) == ["power 0", "rx 0", "tx 0", "off 1"]
    assert did(h.bias_tee_power, on=True) == ["power 1"]
    assert did(h.bias_tee_power, on=False) == ["power 0"]
    assert did(h.bias_tee_rules, rx="on", tx="off", confirm=True) == ["rx 2", "tx 1"]
    assert did(h.bias_tee_rules, off="leave", confirm=True) == ["off 0"]
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "examples"))
    import antenna_power_off as ex
    monkeypatch.setattr(sys, "argv", ["x", "--tools-dir", NEW])
    assert did(ex.main) == ["power 0", "rx 0", "tx 0", "off 1"]


def test_clock_understands_us(tmp_path, monkeypatch):
    log = tmp_path / "log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    h = HackRF(tools_dir=NEW)
    h.set_clkout(True)
    h.set_clkout(False)
    assert log.read_text() == "clkout 1\nclkout 0\n"
    assert h.clkin_detected() is False
    monkeypatch.setenv("FAKE_CLKIN", "1")
    assert h.clkin_detected() is True
    from hackrfpy import constants as C
    for s in C.P1_SIGNALS:
        h.set_p1(s)
    for s in C.P2_SIGNALS:
        h.set_p2(s)


def test_flash_status_is_parsed():
    for tool in filter(None, (NEW, OLD)):
        s = HackRF(tools_dir=tool).spiflash_status()
        assert len(s) == 12 and s["BP"] == 7 and s["QE"] == 1 and s["WEL"] == 0


def test_sweep_fft_options(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_TONES", "98.4")
    k = dict(num_sweeps=2, fft_plan="estimate", wisdom_file=str(tmp_path / "w"),
             pass_timestamps=True)
    rows = HackRF(tools_dir=NEW).sweep_collect(88e6, 408e6, **k)
    assert (tmp_path / "w").exists() and len(rows) == 128
    assert len({r["time"] for r in rows[:64]}) == 1
    if OLD:
        with pytest.raises(HackRFDeviceError, match="2024.02.1"):
            HackRF(tools_dir=OLD).sweep_collect(88e6, 108e6, **k)
