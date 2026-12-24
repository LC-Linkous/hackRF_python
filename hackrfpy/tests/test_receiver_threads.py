#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_receiver_threads.py'
#   PersistentReceiver.stop() while a read is in progress: from another
#   thread, from a signal handler, and from the atexit backstop. The child
#   must be gone when stop() returns, whatever state it is in.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import signal
import subprocess
import sys
import threading
import time

import pytest

from hackrfpy import core
from hackrfpy.exceptions import HackRFDeviceError

SUMMARY = ("Transfer statistics:\n2 bytes transferred by M0\n"
           "2 bytes transferred by M4\n3 overruns, longest 512 bytes\n")
FLOWING = dict(flow_then_stderr=SUMMARY, help_text="Usage:\n\t[-B]\n")
STALLED = dict(emit_bytes=[1, 2] * 4096, idle=True)       # 4096 samples, then nothing


@pytest.fixture
def children(monkeypatch):
    """Every stream child, launched as ONE process, as the real tool is.

    On Windows a stub is name.bat -> python name.py, and ending cmd.exe leaves
    the Python behind it holding the pipe. hackrf_transfer.exe has no such
    second process.
    """
    started, real = [], subprocess.Popen

    def popen(args, *a, **k):
        args = list(args)
        if args[0].lower().endswith(".bat"):
            args[:1] = [sys.executable, args[0][:-4] + ".py"]
        p = real(args, *a, **k)
        if "-r" in args:
            started.append(p)
        return p

    monkeypatch.setattr(core.subprocess, "Popen", popen)
    yield started
    for p in started:
        if p.poll() is None:
            p.kill()


class Reader(threading.Thread):
    """Consumes rx one way or another; .result says how it ended."""

    def __init__(self, rx, how):
        super().__init__(daemon=True)
        self.rx, self.how, self.blocks, self.result = rx, how, [], None

    def run(self):
        try:
            if self.how == "read":
                while not self.blocks or self.blocks[-1] == 65536:
                    self.blocks.append(len(self.rx.read(65536)))
            elif self.how == "blocks":
                for b in self.rx.blocks():
                    self.blocks.append(len(b))
            else:
                self.rx.callback(lambda b, n: self.blocks.append(len(b)))
            self.result = "ended"
        except HackRFDeviceError as e:                       # stopped between reads
            self.result = "ended" if "receiver is closed" in str(e) else e
        except Exception as e:                               # noqa: BLE001
            self.result = e


def _until(cond, what, limit=15):
    deadline = time.monotonic() + limit
    while not cond():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.01)


def _stop(rx, limit):
    t0 = time.monotonic()
    rx.stop()
    took = time.monotonic() - t0
    assert took < limit, f"stop() took {took:.1f} s"


def _check_stopped(rx, reader, children):
    assert children and all(p.poll() is not None for p in children), "child still running"
    assert not rx.is_alive() and rx not in core._LIVE
    reader.join(5)
    assert not reader.is_alive() and reader.result == "ended", reader.result
    with pytest.raises(HackRFDeviceError, match="receiver is closed"):
        rx.read(1)


@pytest.mark.parametrize("how", ["read", "blocks", "callback"])
@pytest.mark.parametrize("spec", [FLOWING, STALLED], ids=["flowing", "stalled"])
def test_stop_from_another_thread(stub_device, children, spec, how):
    rx = stub_device(transfer=spec).open_receiver(1e8, 8e6)
    reader = Reader(rx, how)
    reader.start()
    _until(lambda: children, "the child")
    time.sleep(0.5)                              # reading, or blocked on a stall
    _stop(rx, 5)
    _check_stopped(rx, reader, children)
    assert rx.newline_repair is not None
    if spec is STALLED:                          # what had arrived is not lost
        assert sum(reader.blocks) == 4096


def test_statistics_are_there_when_stop_returns(stub_device, children):
    rx = stub_device(transfer=FLOWING).open_receiver(1e8, 8e6, buffer_stats=True)
    reader = Reader(rx, "blocks")
    reader.start()
    _until(lambda: reader.blocks, "samples")
    _stop(rx, 5)
    assert rx.transfer_stats["overruns"] == 3
    _check_stopped(rx, reader, children)


def test_child_that_ignores_the_interrupt_is_ended(stub_device, children):
    rx = stub_device(transfer=dict(STALLED, ignore_interrupt=True)).open_receiver(1e8, 8e6)
    reader = Reader(rx, "blocks")
    reader.start()
    _until(lambda: reader.blocks, "samples")
    _stop(rx, 8)
    _check_stopped(rx, reader, children)


def test_stop_during_the_busy_retry_wait(stub_device, children):
    h = stub_device(transfer=dict(STALLED, busy_fails=1))
    h.busy_backoff = 1.0
    rx = h.open_receiver(1e8, 8e6)
    reader = Reader(rx, "blocks")
    reader.start()
    _until(lambda: children and children[0].poll() is not None, "the busy failure")
    time.sleep(0.2)                              # now in the wait before retrying
    _stop(rx, 5)
    time.sleep(1.2)                              # past the time of the retry
    _check_stopped(rx, reader, children)
    assert reader.blocks == []


def test_stop_while_another_thread_is_still_opening(stub_device, children):
    h = stub_device(transfer=FLOWING)
    opening, real = threading.Event(), h._stats_supported

    def slow_probe():
        opening.set()
        time.sleep(0.6)
        return real()

    h._stats_supported = slow_probe
    rx = h.open_receiver(1e8, 8e6, buffer_stats=True)
    reader = Reader(rx, "read")
    reader.start()
    assert opening.wait(5)
    _stop(rx, 5)
    reader.join(5)
    assert reader.result == "ended" and reader.blocks == [0]
    assert not children and not rx.is_alive()


def test_two_threads_stopping_at_once(stub_device, children):
    rx = stub_device(transfer=FLOWING).open_receiver(1e8, 8e6)
    reader = Reader(rx, "blocks")
    reader.start()
    _until(lambda: reader.blocks, "samples")
    states = []
    stoppers = [threading.Thread(target=lambda: (rx.stop(), states.append(
        children[0].poll()))) for _ in range(3)]
    for t in stoppers:
        t.start()
    for t in stoppers:
        t.join(10)
    assert len(states) == 3 and None not in states       # gone for each of them
    _check_stopped(rx, reader, children)


def test_atexit_backstop_ends_a_receiver_that_is_being_read(stub_device, children):
    rx = stub_device(transfer=STALLED).open_receiver(1e8, 8e6)
    reader = Reader(rx, "blocks")
    reader.start()
    _until(lambda: reader.blocks, "samples")
    core._stop_all_live()                        # what interpreter exit runs
    _check_stopped(rx, reader, children)


def test_a_failed_child_is_still_an_error_when_not_stopped(stub_device, children):
    h = stub_device(transfer=dict(emit_bytes=[1, 2] * 10, stderr_lines=["no board\n"],
                                  exit_code=1))
    with h.open_receiver(1e8, 8e6) as rx, pytest.raises(HackRFDeviceError, match="no board"):
        rx.read(1000)


@pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")
def test_a_second_stop_finishes_an_interrupted_one(stub_device, children, monkeypatch):
    rx = stub_device(transfer=STALLED).open_receiver(1e8, 8e6)
    assert len(rx.read(100)) == 100

    def ctrl_c(proc):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(core, "_interrupt", ctrl_c)
        with pytest.raises(KeyboardInterrupt):
            rx.stop()
    assert rx.is_alive() and rx in core._LIVE            # honest, and backstopped
    _stop(rx, 6)
    assert children[0].poll() is not None and rx not in core._LIVE


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="needs POSIX timers")
def test_stop_from_a_signal_handler_inside_the_read(stub_device, children):
    rx = stub_device(transfer=STALLED).open_receiver(1e8, 8e6)
    old = signal.signal(signal.SIGALRM, lambda *_: rx.stop())
    signal.setitimer(signal.ITIMER_REAL, 1.0)
    t0 = time.monotonic()
    try:
        iq = rx.read(10**9)                      # blocks: the child has stalled
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
    assert time.monotonic() - t0 < 6
    assert len(iq) == 4096
    assert children[0].poll() is not None
    assert rx.newline_repair is not None and rx not in core._LIVE and not rx.is_alive()
