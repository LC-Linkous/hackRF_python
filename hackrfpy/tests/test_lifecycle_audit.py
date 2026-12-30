#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_lifecycle_audit.py'
#   Regression tests for the process-handling bugs found in the December 2026
#   audit: children that were left running, or stopped when they shouldn't be.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import gc
import os
import signal
import subprocess
import sys
import threading
import time

import pytest

from hackrfpy import HackRF, core
from hackrfpy.exceptions import HackRFValueError

SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
posix = pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
linux = pytest.mark.skipif(not sys.platform.startswith("linux"),
                           reason="PR_SET_PDEATHSIG is Linux")


@pytest.fixture
def children(monkeypatch):
    seen = []
    popen = subprocess.Popen

    class Spy(popen):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            seen.append(self)
    monkeypatch.setattr(subprocess, "Popen", Spy)
    yield seen
    for p in seen:
        if p.poll() is None:
            p.kill()
            p.wait()


def _tx(h, tmp_path):
    (tmp_path / "tx.iq").write_bytes(bytes(64))
    h.restore_mode("tx")
    return str(tmp_path / "tx.iq")


@pytest.mark.parametrize("bad", ["soon", float("nan"), float("inf"), -1])
def test_bad_duration_never_launches(stub_device, children, tmp_path, bad):
    h = stub_device(transfer=dict(idle=True))
    src = _tx(h, tmp_path)
    for rate in (8e6, 2e6):
        with pytest.raises(HackRFValueError):
            h.transmit(100e6, rate, src, duration=bad)
    with pytest.raises(HackRFValueError):
        h.transmit_cw(100e6, 8e6, max_duration=bad)
    assert children == []


@posix
@pytest.mark.parametrize("exc", [SystemExit, KeyboardInterrupt])
def test_any_exception_stops_the_transmitter(stub_device, children, exc):
    # e.g. a SIGTERM handler that calls sys.exit()
    h = stub_device(transfer=dict(idle=True))
    h.restore_mode("tx")

    def handler(*_):
        raise exc
    old = signal.signal(signal.SIGALRM, handler)
    signal.alarm(1)
    try:
        with pytest.raises(exc):
            h.transmit_cw(100e6, 8e6, duration=20)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
    assert children[0].poll() is not None


@posix          # test_forwarding.py has one for every platform
def test_timed_run_kills_a_deaf_child(stub_device, children, monkeypatch):
    h = stub_device(transfer=dict(idle=True, ignore_interrupt=True))
    h.restore_mode("tx")
    reap = HackRF._sigint_and_reap
    monkeypatch.setattr(h, "_sigint_and_reap", lambda p: reap(p, grace=0.3))
    # deaf to SIGTERM as well, like a hung hackrf_transfer
    monkeypatch.setattr(subprocess.Popen, "terminate", lambda self: None)
    t0 = time.monotonic()
    h.transmit_cw(100e6, 8e6, duration=0.5)
    assert time.monotonic() - t0 < 10 and children[0].poll() is not None


def test_stop_without_a_console(stub_device, children, monkeypatch):
    # Windows can't send Ctrl-Break from a program that has no console
    h = stub_device(transfer=dict(idle=True))

    def refuse(self, sig):
        raise OSError(6, "The handle is invalid")
    monkeypatch.setattr(subprocess.Popen, "send_signal", refuse)
    monkeypatch.setattr(subprocess.Popen, "terminate", subprocess.Popen.kill
                        if os.name == "nt" else lambda self: os.kill(self.pid, 15))
    h.capture(100e6, 8e6, out=os.devnull, sigmf=False).stop()
    assert children[0].poll() is not None


@linux
def test_capture_outlives_the_thread_that_started_it(stub_device, tmp_path):
    h = stub_device(transfer=dict(idle=True))
    got = []
    t = threading.Thread(target=lambda: got.append(
        h.capture(100e6, 8e6, out=str(tmp_path / "a.iq"))))
    t.start()
    t.join()
    time.sleep(0.5)
    assert got[0].is_alive()
    got[0].stop()
    assert not got[0].is_alive()


@linux
def test_worker_thread_goes_on_after_the_main_thread(tmp_path, stub_device):
    # the helper that forks must not end when the main thread does
    marker = tmp_path / "sig"
    h = stub_device(transfer=dict(idle=True, marker=str(marker)))
    code = f"""
import sys, threading, time
sys.path.insert(0, {SRC!r})
from hackrfpy import HackRF
def work():
    time.sleep(0.5)                      # the main thread is done by now
    p = HackRF(tools_dir={h.tools_dir!r}).capture(1e8, 8e6, out={os.devnull!r}, sigmf=False)
    time.sleep(1)
    print("alive", p.is_alive())
    p.stop()
threading.Thread(target=work).start()
"""
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert r.stdout == "alive True\n", r.stderr


@linux
def test_parent_with_pid_1(monkeypatch):
    # as in a container: the check for a parent that died must not misfire
    if subprocess.run(["unshare", "--pid", "--fork", "--mount-proc", "true"],
                      capture_output=True).returncode:
        pytest.skip("unshare not permitted")
    code = (f"import sys, os, subprocess; sys.path.insert(0, {SRC!r})\n"
            "from hackrfpy import core\nassert os.getpid() == 1\n"
            "p = subprocess.Popen(['sleep', '0.5'], preexec_fn=core._deadman_preexec())\n"
            "sys.exit(p.wait())")
    r = subprocess.run(["unshare", "--pid", "--fork", "--mount-proc", sys.executable, "-c", code],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_dropped_handle_stays_on_the_backstop(stub_device, children, tmp_path):
    h = stub_device(transfer=dict(idle=True))
    h.transmit(100e6, 8e6, _tx(h, tmp_path), repeat=True)       # handle not kept
    gc.collect()
    held = [p for p in core._LIVE if getattr(p, "_proc", None) is children[0]]
    assert len(held) == 1
    held[0].stop()
    assert held[0] not in core._LIVE and held[0] not in core._KEEP


@pytest.mark.parametrize("bias", [False, True])
def test_script_that_ends_with_an_open_stream(tmp_path, stub_device, bias):
    # with bias_tee this hung on Python 3.11 and left the power on later:
    # generator cleanup at exit can't start the thread that drains the pipe
    h = stub_device(transfer=dict(flow_then_stderr="closed\n"))
    code = (f"import sys; sys.path.insert(0, {SRC!r})\n"
            "from hackrfpy import HackRF\n"
            f"g = HackRF(tools_dir={h.tools_dir!r}).capture(1e8, 8e6, to_stdout=True, "
            f"bias_tee={bias})\nnext(g)\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and r.stderr == ""


def test_second_ctrl_c_does_not_leave_a_stream_running(stub_device, children, monkeypatch):
    h = stub_device(transfer=dict(flow_then_stderr="closed\n"))
    gen = h.capture(1e8, 8e6, to_stdout=True)
    next(gen)

    def ctrl_c(proc):
        raise KeyboardInterrupt
    monkeypatch.setattr(core, "_interrupt", ctrl_c)
    with pytest.raises(KeyboardInterrupt):
        gen.close()
    assert children[0].poll() is not None


def test_antenna_warning_from_a_file_capture(stub_device, children, caplog):
    h = stub_device(transfer=dict(idle=True, stdout_lines=["started"]))
    p = h.capture(1e8, 8e6, out=os.devnull, sigmf=False, bias_tee=True)
    until = time.monotonic() + 10
    while not p._out_chunks and time.monotonic() < until:
        time.sleep(0.02)                # its signal handlers are in place now
    p.stop()
    assert "antenna power" not in caplog.text
    if os.name != "nt":
        p = h.capture(1e8, 8e6, out=os.devnull, sigmf=False, bias_tee=True)
        children[-1].kill()
        children[-1].wait()
        p.stop()
        assert "antenna power may still be ON" in caplog.text


# ---- PersistentReceiver ----------------------------------------------------
def test_receiver_is_not_alive_once_the_tool_has_ended(stub_device):
    h = stub_device(transfer=dict(emit_bytes=[1, 2] * 500))
    with h.open_receiver(1e8, 8e6) as rx:
        assert rx.is_alive()                    # not started: nothing is wrong
        assert len(rx.read(10_000)) == 500
        assert not rx.is_alive()


def test_blocks_yields_what_read_left_over(stub_device):
    h = stub_device(transfer=dict(emit_bytes=[1, 2] * 1000))
    with h.open_receiver(1e8, 8e6) as rx:
        assert len(rx.read(1)) == 1
        assert sum(len(b) for b in rx.blocks()) == 999
        assert rx.total_samples == 1000


def test_callback_max_samples_is_per_call(stub_device):
    h = stub_device(transfer=dict(honor_n=True))        # 65536 samples
    with h.open_receiver(1e8, 8e6, read_samples=1024) as rx:
        rx.read(20_000)
        before = rx.total_samples
        assert rx.callback(lambda iq, n: None, max_samples=20_000) - before >= 20_000
