#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/conftest.py'
#   Shared pytest fixtures + the hardware-marker self-skip + the
#   CROSS-PLATFORM stub-binary factory (so lifecycle/handle/stream tests
#   run on Windows, not just where bash exists).
#
#
#   Author(s): Lauren Linkous
#   Last Update: December 22, 2026
##--------------------------------------------------------------------\

import os
import stat
import subprocess
import sys

import pytest

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def _hackrf_present():
    try:
        # as the library finds it: HACKRFPY_TOOLS_DIR counts, not just PATH
        from hackrfpy import HackRF
        out = subprocess.run([HackRF().resolve("info")], capture_output=True, text=True,
                             timeout=5).stdout
    except Exception:
        return False
    return "Serial number" in out or "Found HackRF" in out


def pytest_collection_modifyitems(config, items):
    if _hackrf_present():
        return
    skip = pytest.mark.skip(reason="no HackRF detected")
    for item in items:
        if "hardware" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def fixtures_dir():
    return FIXTURES


# =====================================================================
# Cross-platform stub binaries
# =====================================================================
# The old per-file stubs were bash scripts, so every lifecycle/handle/
# stream test skipped on Windows -- the platform this library targets and
# the code (_run's lifecycle, the SIGINT / CTRL_BREAK reap) most worth
# proving before hardware. This factory renders a stub as a PYTHON script
# plus a platform launcher resolve()/Popen can execute:
#   POSIX  : shebang'd executable file `<name>`        (chmod +x)
#   Windows: `<name>.bat` -> `python <name>.py`        (.bat on PATHEXT)
# Behavior is declarative so the same spec runs identically on both OSes.

_STUB_TEMPLATE = '''\
import os, signal, sys, time

MARKER = {marker!r}
STDOUT_LINES = {stdout_lines!r}
STDERR_LINES = {stderr_lines!r}
STDERR_FLOOD = {stderr_flood!r}
IDLE = {idle!r}
EXIT_CODE = {exit_code!r}
EMIT_BYTES = {emit_bytes!r}
EMIT_CHUNK_SIZES = {emit_chunk_sizes!r}
TAIL_ON_INTERRUPT = {tail_on_interrupt!r}
IGNORE_INTERRUPT = {ignore_interrupt!r}
BUSY_FAILS = {busy_fails!r}
STDOUT_FLOOD = {stdout_flood!r}
HELP_TEXT = {help_text!r}
REJECT_B = {reject_b!r}
ARGV_LOG = {argv_log!r}
WRITE_SAMPLES = {write_samples!r}
FLOW_THEN_STDERR = {flow_then_stderr!r}
HONOR_N = {honor_n!r}
CRT_TEXT = {crt_text!r}
PID_FILE = {pid_file!r}
SINK = {sink!r}

if ARGV_LOG:
    with open(ARGV_LOG, "a") as fh:
        fh.write(repr(sys.argv[1:]) + "\\n")

if HELP_TEXT and "-h" in sys.argv:
    sys.stdout.write(HELP_TEXT)
    sys.exit(0)

if REJECT_B and "-B" in sys.argv:
    # what hackrf_transfer really does with an option it does not know: getopt
    # complains on stderr, the usage text goes to STDOUT, and it exits ZERO
    sys.stderr.write("hackrf_transfer: invalid option -- 'B'\\n")
    sys.stdout.write(HELP_TEXT or "Usage:\\n")
    sys.exit(0)

if HONOR_N and "-r" in sys.argv:
    # exactly -n samples, a byte pattern holding every value (0x0A included)
    # An interrupt doesn't kill the real tool before its summary is out, and a
    # consumer that has enough samples sends one, so don't let it here either.
    for _s in ("SIGINT", "SIGBREAK"):
        if hasattr(signal, _s):
            signal.signal(getattr(signal, _s), lambda *a: None)
    _n = int(sys.argv[sys.argv.index("-n") + 1]) if "-n" in sys.argv else 65536
    _data = (bytes(range(256)) * (2 * _n // 256 + 1))[:2 * _n]
    _target = sys.argv[sys.argv.index("-r") + 1]
    if _target == "-":
        if CRT_TEXT and os.name == "nt":
            # what hackrf_transfer.exe does by omission: stdout in the C
            # runtime's text mode. Python sets it binary at startup, so undo
            # that; os.write goes through the CRT's _write, which translates.
            import msvcrt
            msvcrt.setmode(sys.stdout.fileno(), os.O_TEXT)
        _mv = memoryview(_data)
        while _mv:
            _mv = _mv[os.write(sys.stdout.fileno(), _mv[:65536]):]
    else:
        with open(_target, "wb") as fh:
            fh.write(_data)
    if "-B" in sys.argv:
        sys.stderr.write("Transfer statistics:\\n%d bytes transferred by M0\\n"
                         "%d bytes transferred by M4\\n0 overruns, longest 0 bytes\\n"
                         % (2 * _n, 2 * _n))
    sys.exit(0)

if SINK and sys.argv[sys.argv.index("-t") + 1] == "-":
    # hackrf_transfer -t - : what arrives, as the C runtime delivers it. The
    # real tool leaves stdin in text mode on Windows; Python made it binary.
    if os.name == "nt":
        import msvcrt
        msvcrt.setmode(sys.stdin.fileno(), os.O_TEXT)
    with open(SINK, "wb") as fh:
        for _b in iter(lambda: os.read(sys.stdin.fileno(), 65536), b""):
            fh.write(_b)
    sys.exit(0)

if WRITE_SAMPLES is not None:
    # a fixed amount whatever -n says (a tool that stops early); "-r -" is
    # stdout, as with the real tool
    _target = sys.argv[sys.argv.index("-r") + 1]
    if _target == "-":
        _mv = memoryview(b"\\x01\\x02" * WRITE_SAMPLES)
        while _mv:
            _mv = _mv[os.write(sys.stdout.fileno(), _mv[:65536]):]
    else:
        with open(_target, "wb") as fh:
            fh.write(b"\\x01\\x02" * WRITE_SAMPLES)

if FLOW_THEN_STDERR:
    if os.name == "nt":
        import msvcrt
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
    # hackrf_transfer's real shutdown order: the interrupt only sets a flag,
    # the write in progress has to finish, and only then is the summary
    # printed. If nobody reads the pipe, the summary never appears.
    _stop = []
    for _s in ("SIGINT", "SIGBREAK"):
        if hasattr(signal, _s):
            signal.signal(getattr(signal, _s), lambda *a: _stop.append(1))
    _until = time.monotonic() + 30.0
    while not _stop and time.monotonic() < _until:
        # os.write in a loop, not sys.stdout: Python's buffered writer gives up
        # on a blocked write when a signal arrives, C's fwrite does not
        _block = memoryview(b"\\x01\\x02" * 131072)
        while _block:
            try:
                _block = _block[os.write(sys.stdout.fileno(), _block):]
            except OSError:
                sys.exit(1)                 # reader went away: no summary
    sys.stderr.write(FLOW_THEN_STDERR)
    sys.stderr.flush()
    sys.exit(0)

if BUSY_FAILS:
    # simulate hackrf_open()'s stale-claim race: fail with the Resource
    # busy signature the first N invocations, then behave normally. State
    # lives in a counter file next to the stub so it survives respawns.
    _cf = __file__ + ".busycount"
    try:
        _n = int(open(_cf).read())
    except (OSError, ValueError):
        _n = 0
    if _n < BUSY_FAILS:
        open(_cf, "w").write(str(_n + 1))
        sys.stderr.write("hackrf_open() failed: Resource busy (-1000)\\n")
        sys.stderr.flush()
        sys.exit(1)

def _on_signal(signum, frame):
    # record WHICH signal arrived, so tests can distinguish the clean
    # interrupt (SIGINT / SIGBREAK from CTRL_BREAK_EVENT) from the
    # terminate() escalation -- "the child died" is not "the child was
    # interrupted cleanly"
    if MARKER:
        try:
            with open(MARKER, "w") as fh:
                fh.write(signal.Signals(signum).name)
        except (OSError, ValueError):
            try:
                open(MARKER, "w").close()
            except OSError:
                pass
    if TAIL_ON_INTERRUPT:
        # the hackrf_transfer contract: flush buffered output BEFORE dying,
        # so the capture file is never truncated mid-sample-pair
        sys.stdout.write(TAIL_ON_INTERRUPT + "\\n")
        sys.stdout.flush()
    sys.exit(0)

if IGNORE_INTERRUPT:
    # deaf child: exercises the stop() grace-timeout -> terminate() path
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)
else:
    signal.signal(signal.SIGINT, _on_signal)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _on_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _on_signal)

for line in STDERR_LINES:
    sys.stderr.write(line + "\\n")
sys.stderr.flush()

if PID_FILE:              # the handlers above are in place by now
    with open(PID_FILE, "w") as fh:
        fh.write("%d\\n" % os.getpid())

if STDERR_FLOOD:
    sys.stderr.buffer.write(b"\\x00" * STDERR_FLOOD)
    sys.stderr.flush()

if EMIT_BYTES:
    if EMIT_CHUNK_SIZES:
        # write + flush in the given piece sizes (cycled), so the parent's
        # read1() can observe a pipe boundary inside an I/Q pair
        _raw, _pos, _k = bytes(EMIT_BYTES), 0, 0
        while _pos < len(_raw):
            _n = EMIT_CHUNK_SIZES[_k % len(EMIT_CHUNK_SIZES)]; _k += 1
            sys.stdout.buffer.write(_raw[_pos:_pos + _n]); _pos += _n
            sys.stdout.buffer.flush()
    else:
        sys.stdout.buffer.write(bytes(EMIT_BYTES))
        sys.stdout.buffer.flush()

for line in STDOUT_LINES:
    sys.stdout.write(line + "\\n")
sys.stdout.flush()

if STDOUT_FLOOD:
    # keep writing far past pipe capacity so a consumer that stops reading
    # leaves this child BLOCKED inside write() -- the frozen-writer state
    # that held the USB claim on real hardware
    _w = 0
    while _w < STDOUT_FLOOD:
        sys.stdout.buffer.write(b"\\x2a" * 4096)
        _w += 4096
    sys.stdout.buffer.flush()

if IDLE:
    _idle_until = time.monotonic() + 30.0    # safety ceiling: never leak a
    while time.monotonic() < _idle_until:    # stub child on CI, even one
        if STDERR_LINES:                     # that ignores interrupts
            sys.stderr.write(STDERR_LINES[-1] + "\\n")
            sys.stderr.flush()
        time.sleep(0.02)

sys.exit(EXIT_CODE)
'''


def _write_stub(tools_dir, name, *, stdout_lines=(), stderr_lines=(),
                stderr_flood=0, idle=False, exit_code=0, marker=None,
                emit_bytes=None, tail_on_interrupt=None,
                ignore_interrupt=False, busy_fails=0, stdout_flood=0,
                emit_chunk_sizes=None, help_text=None, reject_b=False,
                argv_log=None, write_samples=None, flow_then_stderr=None,
                honor_n=False, crt_text=False,
                pid_file=None, sink=None):
    py_path = os.path.join(tools_dir, name + ".py")
    body = _STUB_TEMPLATE.format(
        marker=marker, stdout_lines=list(stdout_lines),
        stderr_lines=list(stderr_lines), stderr_flood=stderr_flood,
        idle=idle, exit_code=exit_code,
        emit_bytes=list(emit_bytes) if emit_bytes else None,
        emit_chunk_sizes=list(emit_chunk_sizes) if emit_chunk_sizes else None,
        tail_on_interrupt=tail_on_interrupt,
        ignore_interrupt=ignore_interrupt, busy_fails=busy_fails,
        stdout_flood=stdout_flood, help_text=help_text, reject_b=reject_b,
        argv_log=argv_log, write_samples=write_samples,
        flow_then_stderr=flow_then_stderr, honor_n=honor_n, crt_text=crt_text,
        pid_file=pid_file, sink=sink)
    with open(py_path, "w") as f:
        f.write(body)

    if os.name == "nt":
        launcher = os.path.join(tools_dir, name + ".bat")
        with open(launcher, "w") as f:
            f.write(f'@echo off\r\n"{sys.executable}" "{py_path}" %*\r\n')
        return launcher
    launcher = os.path.join(tools_dir, name)
    with open(launcher, "w") as f:
        f.write(f"#!{sys.executable}\n")
        f.write(body)
    os.chmod(launcher, os.stat(launcher).st_mode | stat.S_IXUSR
             | stat.S_IXGRP | stat.S_IXOTH)
    return launcher


@pytest.fixture
def stub_device(tmp_path):
    """Factory: HackRF whose tools_dir holds cross-platform stub binaries.
        h = stub_device(transfer=dict(stdout_lines=[...], idle=True,
                                      marker=str(tmp_path/'stopped')))
    Keyword is the TOOLS key; value is the stub spec (see _write_stub).
    """
    from hackrfpy import HackRF
    from hackrfpy import constants as C

    def factory(**specs):
        for key, spec in specs.items():
            name = C.TOOLS[key]
            _write_stub(str(tmp_path), name, **spec)
        h = HackRF(tools_dir=str(tmp_path))
        h._tmp_path = str(tmp_path)
        return h
    return factory
