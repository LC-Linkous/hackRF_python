#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_tx_pipe.py'
#   transmit_array / transmit_stream: hackrf_transfer -t - , fed from memory.
#   The stub test runs on Windows too, where it reads through the C runtime's
#   text mode like the real tool.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import itertools
import os
import subprocess
import sys
import threading
import time

import numpy as np
import pytest

from hackrfpy import HackRF, encode_iq
from hackrfpy import _txfeed
from hackrfpy._txfeed import BLOCK, text_mode_safe
from hackrfpy.exceptions import (HackRFDeviceError, HackRFModeError,
                                 HackRFValueError)

NEW = os.environ.get("HACKRFPY_REAL_TOOL")
OLD = os.environ.get("HACKRFPY_REAL_TOOL_OLD")
real = pytest.mark.skipif(not NEW, reason="HACKRFPY_REAL_TOOL not set")
RATE = 8e6
SLOW = 2e6          # where no gap is allowed: a busy CI machine makes real ones
EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "examples")


def _noise(n, seed=0):
    return np.random.default_rng(seed).integers(0, 256, 2 * n, np.uint8).tobytes()


def _crt_text(data):
    # what a Windows C program reads from a pipe it left in text mode
    end = data.find(b"\x1a")
    return (data if end < 0 else data[:end]).replace(b"\r\n", b"\n")


# ---- Windows text mode ---------------------------------------------------
def test_text_mode_safe():
    data = _noise(200_000) + b"\r\n\r\r\n\x1a\r\x1a\n" * 50 + b"\r"
    # in pieces, as sent: a CR LF can be split between two of them
    last, out, changed = 0, b"", 0
    for i in range(0, len(data), 7):
        piece, n = text_mode_safe(data[i:i + 7], last)
        out, last, changed = out + piece, piece[-1], changed + n
    assert _crt_text(out) == out and _crt_text(data) != data
    a, b = (np.frombuffer(x, np.int8).astype(int) for x in (data, out))
    assert np.abs(a - b).max() == 1 and np.count_nonzero(a != b) == changed
    assert changed / len(data) < 0.01
    assert text_mode_safe(out)[1] == 0


def test_text_mode_safe_leaves_the_rest_alone():
    data = bytes(set(range(256)) - {26})
    assert text_mode_safe(data) == (data, 0)


def test_everything_arrives(stub_device, tmp_path):
    # on Windows: through a real text-mode pipe
    got = tmp_path / "got"
    h = stub_device(transfer=dict(sink=str(got), help_text="Usage: [-B]\n"))
    h.set_mode("tx")
    data = _noise(300_000) + b"\r\n\x1a\r" * 100
    h.transmit_array(433e6, 8e6, data)
    a, b = (np.frombuffer(x, np.int8).astype(int) for x in (data, got.read_bytes()))
    assert len(a) == len(b) and np.abs(a - b).max() <= 1
    assert np.count_nonzero(a != b) == h.last_transfer_stats["samples_adjusted"]
    if os.name != "nt":
        assert (a == b).all()


def test_split_line_ends_on_windows(stub_device, tmp_path, monkeypatch):
    # CR at the end of one write, LF at the start of the next
    monkeypatch.setattr(_txfeed, "TEXT_MODE", True)
    got = tmp_path / "got"
    h = stub_device(transfer=dict(sink=str(got), help_text="Usage: [-B]\n"))
    h.set_mode("tx")
    h.transmit_array(433e6, 8e6, b"\0" * (_txfeed._PIECE - 1) + b"\r\n\0")
    assert got.read_bytes()[_txfeed._PIECE - 1:] == b"\r\x0b\0"
    assert h.last_transfer_stats["samples_adjusted"] == 1


def test_workaround_can_be_switched_off(stub_device, tmp_path, monkeypatch):
    monkeypatch.setattr(_txfeed, "TEXT_MODE", True)
    got = tmp_path / "got"
    h = stub_device(transfer=dict(sink=str(got), help_text="Usage: [-B]\n"))
    assert h.tx_text_workaround is True and HackRF(tx_text_workaround=False
                                                   ).tx_text_workaround is False
    h.tx_text_workaround = False
    h.set_mode("tx")
    data = b"\x01\x1a\r\n" * 5000
    h.transmit_array(433e6, 8e6, data)
    assert h.last_transfer_stats["samples_adjusted"] == 0
    if os.name != "nt":         # there the stub reads as text, like the real tool
        assert got.read_bytes() == data


@pytest.mark.parametrize("off", [True, False])
def test_tool_that_ends_early_is_reported(stub_device, monkeypatch, caplog, off):
    # what an unfixed tool does without the workaround: exit status 0, no error
    monkeypatch.setattr(_txfeed, "TEXT_MODE", True)
    h = stub_device(transfer=dict(help_text="Usage: [-B]\n"))
    h.tx_text_workaround = not off
    h.set_mode("tx")
    h.transmit_array(433e6, 8e6, _noise(4_000_000))
    assert "ended before all samples" in caplog.text
    assert ("tx_text_workaround=True" in caplog.text) is off


def test_source_is_closed_when_the_tool_fails(stub_device):
    closed = threading.Event()

    def source():
        try:
            while True:
                yield bytes(65536)
        finally:
            closed.set()
    h = stub_device(transfer=dict(exit_code=1, stderr_lines=["bad"],
                                  help_text="[-B]"))
    h.set_mode("tx")
    with pytest.raises(HackRFDeviceError, match="bad"):
        h.transmit_stream(433e6, 2e6, source(), duration=30)
    assert closed.wait(2)


# ---- gates and refusals --------------------------------------------------
@pytest.fixture
def silent(stub_device, tmp_path):
    log = tmp_path / "log"
    h = stub_device(transfer=dict(argv_log=str(log), sink=str(tmp_path / "got")))
    yield h
    assert not log.exists() or "-t" not in log.read_text(), "something was sent"


def test_needs_tx_mode(silent):
    with pytest.raises(HackRFModeError):
        silent.transmit_array(433e6, 2e6, np.zeros(9, complex))
    with pytest.raises(HackRFModeError):
        silent.transmit_stream(433e6, 2e6, [], duration=1)


@pytest.mark.parametrize("iq, why", [
    (np.array([]), "no samples"), (b"", "no samples"), (b"123", "half"),
    (np.array([1, 2, 3]), "int64"), (np.array([1 + 0j, np.nan]), "finite"),
    (np.array([np.inf]), "finite"), (np.zeros((2, 2), complex), "1-D"),
])
def test_bad_samples(silent, iq, why):
    silent.set_mode("tx")
    if iq is not None and "int64" in why and np.asarray(iq).dtype != np.int64:
        why = "not int"                                 # int32 on old Windows
    with pytest.raises(HackRFValueError, match=why):
        silent.transmit_array(433e6, 2e6, iq)
    with pytest.raises(HackRFValueError, match=why):
        silent.transmit_stream(433e6, 2e6, iter([iq]), duration=1)


def test_other_refusals(silent):
    silent.set_mode("tx")
    one = np.ones(100, complex)
    with pytest.raises(HackRFValueError, match="duration"):
        silent.transmit_array(433e6, 2e6, one, repeat=True)
    with pytest.raises(HackRFValueError, match="duration"):
        silent.transmit_stream(433e6, 2e6, [one], duration=None)
    with pytest.raises(HackRFValueError):
        silent.transmit_stream(433e6, 2e6, [one], duration=0)
    with pytest.raises(HackRFValueError, match="buffer_secs"):
        silent.transmit_stream(433e6, 2e6, [one], duration=1, buffer_secs=-1)


def test_print_cmd_takes_nothing_from_the_source(silent, capsys):
    silent.set_mode("tx")

    def never():
        raise AssertionError
        yield
    silent.transmit_stream(433e6, 2e6, never(), duration=1, print_cmd=True)
    assert "-t -" in capsys.readouterr().out


def test_failure_before_the_start_sends_nothing(silent):
    silent.set_mode("tx")

    def broken():
        yield np.zeros(10, complex)
        raise KeyError("mine")
    with pytest.raises(KeyError, match="mine"):
        silent.transmit_stream(433e6, 2e6, broken(), duration=1)


def test_clipping_is_said_once(stub_device, tmp_path, caplog):
    h = stub_device(transfer=dict(sink=str(tmp_path / "g"), help_text="[-B]"))
    h.set_mode("tx")
    h.transmit_stream(433e6, 8e6, [np.full(10, 2 + 0j)] * 5, duration=1)
    assert caplog.text.count("clipped") == 1
    assert (tmp_path / "g").read_bytes() == b"\x7f\x00" * 50


def test_busy_board_is_tried_again_with_the_same_samples(stub_device, tmp_path):
    got = tmp_path / "got"
    h = stub_device(transfer=dict(busy_fails=2, sink=None,
                                  help_text="[-B]"))
    # the busy part of the stub comes after the sink: put it in front
    path = h.resolve("transfer")
    script = path if os.name != "nt" else os.path.splitext(path)[0] + ".py"
    text = open(script).read()
    a, b = text.index("if BUSY_FAILS:"), text.index("def _on_signal")
    busy = text[a:b]
    i = text.index("if SINK and")
    open(script, "w").write((text[:i] + busy + text[i:]).replace(
        "SINK = None", f"SINK = {str(got)!r}"))
    h.busy_backoff = 0.01
    h.set_mode("tx")
    data = _noise(50_000).replace(b"\x1a", b"\x1b").replace(b"\r\n", b"\r\r")
    h.transmit_stream(433e6, 8e6, iter([data]), duration=1)
    assert got.read_bytes() == data


# ---- the real hackrf_transfer --------------------------------------------
@pytest.fixture
def air(tmp_path, monkeypatch):
    p = tmp_path / "air"
    monkeypatch.setenv("FAKE_TX_DATA", str(p))
    monkeypatch.delenv("FAKE_OVR", raising=False)
    return p


def _tx(tools=NEW):
    h = HackRF(tools_dir=tools)
    h.set_mode("tx")
    return h


@real
@pytest.mark.parametrize("n", [1, 5000, BLOCK // 2, BLOCK // 2 + 1, 5 * BLOCK // 2,
                               2 * BLOCK - 77])
def test_all_of_it_is_sent(air, n):
    # whole blocks of the tool's included, where it would drop the end
    h, data = _tx(), _noise(n)
    h.transmit_array(433e6, RATE, data)
    sent = air.read_bytes()
    assert sent[:2 * n] == data and set(sent[2 * n:]) <= {0} and len(sent) <= 2 * n + 2
    assert h.last_transfer_stats["overruns"] == 0


@real
@pytest.mark.parametrize("rate", [2e6, 3.9e6, 4e6, 8e6])
@pytest.mark.parametrize("n", [5000, 8 * BLOCK // 2, 1_000_000])
def test_all_of_it_is_sent_by_development_builds(air, monkeypatch, rate, n):
    # found on a real board with git-b1dbb47: the end was cut below 4 Msps
    monkeypatch.setenv("FAKE_FLUSH_MS", "100")
    h, data = _tx(), _noise(n)
    h.transmit_array(433e6, rate, data)
    assert air.read_bytes()[:2 * n] == data
    assert h.last_transfer_stats["totals"]["m0_bytes"] >= 2 * n


@real
@pytest.mark.parametrize("k, warns", [
    ({}, True), (dict(num_samples=900_000), True), (dict(max_duration=9), True),
    (dict(max_duration=0.2), False), (dict(repeat=True, max_duration=0.5), False)])
@pytest.mark.parametrize("flush", ["100", None])
def test_file_whose_end_was_not_sent(air, tmp_path, monkeypatch, caplog, k, warns, flush):
    if flush:
        monkeypatch.setenv("FAKE_FLUSH_MS", flush)
    p = tmp_path / "x.iq"
    p.write_bytes(_noise(1_000_000))
    _tx().transmit(433e6, 2e6, str(p), **k)
    assert ("NOT transmitted" in caplog.text) is (warns and flush is not None)


@pytest.mark.skipif(not OLD, reason="HACKRFPY_REAL_TOOL_OLD not set")
@pytest.mark.parametrize("n", [1, BLOCK // 2, 2 * BLOCK - 77])
def test_all_of_it_is_sent_by_old_tools(air, n):
    h, data = _tx(OLD), _noise(n)
    h.transmit_array(433e6, RATE, data)
    sent = air.read_bytes()
    # and enough behind it for the four blocks the tool still holds
    assert sent[:2 * n] == data and set(sent[2 * n:]) <= {0}
    assert len(sent) - 2 * n >= 4 * BLOCK
    assert h.last_transfer_stats["overruns"] is None


@real
def test_repeat_is_seamless_and_ends(air):
    h, data = _tx(), _noise(3001)
    t0 = time.monotonic()
    h.transmit_array(433e6, SLOW, data, repeat=True, duration=1.0)
    assert 0.8 < time.monotonic() - t0 < 2.5
    n = int(2 * SLOW)
    sent = air.read_bytes()
    assert sent[:n] == (data * (n // len(data) + 1))[:n]
    assert set(sent[n:]) <= {0} and len(sent) <= n + 3 * BLOCK + 2


@real
def test_endless_source_ends_on_time_and_is_closed(air):
    closed = threading.Event()

    def source():
        try:
            for i in itertools.count():
                yield np.full(777, (i % 100) / 128, complex)
        finally:
            closed.set()
    h = _tx()
    h.transmit_stream(433e6, SLOW, source(), duration=1.0)
    want = b"".join(bytes([i % 100, 0]) * 777 for i in range(int(SLOW) // 777 + 1))
    assert air.read_bytes()[:int(2 * SLOW)] == want[:int(2 * SLOW)]
    assert h.last_transfer_stats["overruns"] == 0
    assert closed.wait(2)


@real
def test_a_pause_is_reported(air, caplog):
    def source():
        yield _noise(int(RATE * 0.6))
        time.sleep(1.2)                 # 0.6 s of it are covered
        yield _noise(int(RATE * 0.3))
    h = _tx()
    h.transmit_stream(433e6, RATE, source(), duration=3, buffer_secs=0.1)
    assert h.last_transfer_stats["overruns"] >= 1
    assert "gap" in caplog.text


@real
def test_buffer_covers_a_pause(air):
    def source():
        yield _noise(int(SLOW * 0.8))
        time.sleep(0.5)
        yield _noise(int(SLOW * 0.3))
    h = _tx()
    h.transmit_stream(433e6, SLOW, source(), duration=3, buffer_secs=0.8)
    assert h.last_transfer_stats["overruns"] == 0


@real
def test_source_that_stops_coming(air):
    def source():
        yield _noise(int(RATE * 0.3))
        time.sleep(60)
    h = _tx()
    t0 = time.monotonic()
    with pytest.raises(HackRFDeviceError, match="no samples arrived"):
        h.transmit_stream(433e6, RATE, source(), duration=20, buffer_secs=0.1)
    assert time.monotonic() - t0 < 6


@real
def test_source_that_fails_in_between(air):
    def source():
        yield _noise(int(RATE * 1.0))
        raise KeyError("mine")
    t0 = time.monotonic()
    with pytest.raises(KeyError, match="mine"):
        _tx().transmit_stream(433e6, RATE, source(), duration=30, buffer_secs=0.1)
    assert time.monotonic() - t0 < 4


@real
def test_ctrl_c_ends_it(air):
    code = ("import itertools, sys; from hackrfpy import HackRF\n"
            "h = HackRF(tools_dir=sys.argv[1]); h.set_mode('tx')\n"
            "print('go', flush=True)\n"
            "h.transmit_stream(433e6, 8e6, itertools.repeat(bytes(65536)), duration=30)")
    import signal
    p = subprocess.Popen([sys.executable, "-c", code, NEW], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    p.stdout.readline()
    time.sleep(1.5)
    p.send_signal(signal.SIGINT)
    _, err = p.communicate(timeout=8)
    assert "KeyboardInterrupt" in err and "Exception ignored" not in err


@real
def test_cli_pipe(tmp_path, air):
    env = dict(os.environ, HACKRFPY_TOOLS_DIR=NEW, HOME=str(tmp_path),
               XDG_CONFIG_HOME=str(tmp_path))
    data = _noise(400_001)

    def hrf(*a, **k):
        return subprocess.run([sys.executable, "-m", "hackrfpy.cli", *a],
                              capture_output=True, env=env, **k)
    refused = hrf("tx", "-", "-f", "433M", "-s", "8M", "-d", "1", input=data)
    assert refused.returncode != 0 and not air.exists()
    assert hrf("mode", "tx").returncode == 0
    r = hrf("tx", "-", "-f", "433M", "-s", "8M", input=data)
    assert r.returncode != 0 and b"duration" in r.stderr and not air.exists()
    r = hrf("tx", "-", "-f", "433M", "-s", "8M", "-d", "1", "--no-text-workaround",
            input=data)
    assert r.returncode == 0, r.stderr
    assert air.read_bytes()[:len(data)] == data


@real
def test_example(air, monkeypatch, capsys):
    monkeypatch.syspath_prepend(EXAMPLES)
    import transmit_generated as ex
    monkeypatch.setattr(sys, "argv", ["x", "--freq", "433.92M", "--seconds", "1",
                                      "--tools-dir", NEW])
    assert ex.main() == 0
    assert "gaps: 0" in capsys.readouterr().out
    a = np.frombuffer(air.read_bytes(), np.int8)[:2_000_000 * 2].astype(float)
    iq = a[0::2] + 1j * a[1::2]
    step = np.angle(iq[1:-1] * iq[:-2].conj())          # frequency of each sample
    assert np.abs(step).max() < 2 * np.pi * 50e3 / 2e6 + 0.05, "a jump in phase"
    assert 60 < np.abs(iq[:-1]).min() and np.abs(iq[:-1]).max() < 68


def test_example_limits(monkeypatch, capsys):
    monkeypatch.syspath_prepend(EXAMPLES)
    import transmit_generated as ex
    monkeypatch.setattr(sys, "argv", ["x", "--freq", "433.92M", "--seconds", "11"])
    assert ex.main() == 2


def test_encode_matches(stub_device, tmp_path):
    got = tmp_path / "g"
    h = stub_device(transfer=dict(sink=str(got), help_text="[-B]"))
    h.set_mode("tx")
    iq = 0.7 * np.exp(1j * np.arange(5000) / 9)
    h.transmit_array(433e6, 8e6, iq, txvga=0)
    want = encode_iq(iq)
    assert got.read_bytes() == (text_mode_safe(want)[0] if os.name == "nt" else want)
