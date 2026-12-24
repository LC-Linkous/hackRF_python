#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_real_tool.py'
#   hackrfpy against the REAL hackrf_transfer, built from Great Scott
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
