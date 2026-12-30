#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'src/hackrfpy/_receiver.py'
#   Persistent fixed-frequency receiver. Opens ONE long-lived
#   hackrf_transfer stream and serves decoded complex64 segments on demand,
#   so you don't pay the ~1-2 s process spin-up for every capture. This is
#   the data-collection answer to the per-capture startup cost measured by
#   examples/benchmark.py.
#
#   ARCHITECTURAL HONESTY: hackrf_transfer cannot retune mid-stream, so this
#   is FIXED-FREQUENCY by design. It is "start once, drain over time at one
#   frequency", NOT "one process I can retune". For multiple frequencies use
#   scan_frequencies (separate captures) or monitor_frequencies (sweep). True
#   gapless retuning needs the C library.
#
#
#   Author(s): Lauren Linkous
#   Last Update: December 22, 2026
##--------------------------------------------------------------------\



from __future__ import annotations

import subprocess
import threading
import time
from types import TracebackType
from typing import Any, Callable, Generator, Iterator, Literal

import numpy as np

from ._host import HostOps
from .exceptions import HackRFDeviceError, HackRFValueError


class _Stopped(Exception):
    # raised inside the stream when a child starts after stop() was called
    pass


class PersistentReceiver:
    """A long-lived receive stream: one child process, many reads.

    Returned by HackRF.open_receiver(). Consecutive read(n) calls are
    gapless (back-to-back samples from one continuous stream). Use as a
    context manager, or call stop(), to guarantee the child is reaped;
    the atexit backstop covers a script that exits without doing so.

    stop() and close() may be called from any thread, including while another
    one is inside read(), blocks() or callback(). Reading itself is for one
    thread at a time.
    """
    # A long-lived RX stream at one frequency. Created via
    # HackRF.open_receiver(...); use as a context manager so the child is
    # always reaped:
    #
    #   with h.open_receiver(100e6, 8e6) as rx:
    #       a = rx.read(1_000_000)        # exactly 1e6 complex64 samples
    #       b = rx.read(1_000_000)        # again, NO new process spin-up
    #       for block in rx.blocks():     # or iterate raw decoded blocks
    #           ...
    #
    # The underlying hackrf_transfer is launched once on __enter__ (or first
    # use) and runs continuously until close()/__exit__.
    def __init__(self, hackrf: HostOps, freq: float, sample_rate: float, *,
                 lna: int = 16, vga: int = 20, amp: bool = False,
                 bias_tee: bool = False,
                 baseband_bw: float | None = None,
                 read_samples: int = 131072,
                 settle_secs: float | None = None,
                 buffer_stats: bool = False,
                 ppm: float = 0.0, ppm_native: bool = False,
                 explicit_tuning: tuple[float, float, str] | None = None
                 ) -> None:
        if settle_secs is not None and not 0 <= float(settle_secs) < 3600:
            raise HackRFValueError(
                f"settle_secs must be from 0 to 3600 seconds, got {settle_secs!r}")
        self._h = hackrf
        self.freq = freq
        self.sample_rate = sample_rate
        self.lna = lna
        self.vga = vga
        self.amp = amp
        self.bias_tee = bool(bias_tee)      # DC on the antenna connector
        self.baseband_bw = baseband_bw
        self.read_samples = read_samples
        self.settle_secs = settle_secs
        self.ppm, self.ppm_native = ppm, ppm_native
        self.explicit_tuning = explicit_tuning
        self._started = False       # start() has run
        self.settled_samples = 0    # samples start() threw away
        self._gen: Generator[bytes, None, None] | None = None   # raw-bytes stream
        self._carry = b""           # leftover bytes between reads (odd splits)
        self._closed = False        # stop requested: nobody may start reading
        # Held while the generator runs (or is being made). Python can't close
        # a generator that is running in another thread, so stop() ends the
        # child first, which makes the reader's pending read return.
        self._lock = threading.Lock()
        self._owner: int | None = None              # thread holding _lock
        self._proc: subprocess.Popen[bytes] | None = None
        self._flowed = self._ended = False     # got data; stream is over
        self._stopped_inside = False   # stop() ran in the reading thread itself
        self.total_samples = 0      # cumulative samples served
        self.buffer_stats = buffer_stats
        # parse_transfer_stats() output, filled in when the stream ends (so
        # normally after close()); stays None without buffer_stats=True
        self.transfer_stats: dict[str, Any] | None = None
        self._uses_b = False
        # {"translated", "bytes_removed"}: see hackrfpy._newlines
        self.newline_repair: dict[str, Any] | None = None
        self._fix: Any = None

    # ---- lifecycle ---------------------------------------------------------
    def _ensure_open(self) -> Generator[bytes, None, None]:
        with self._lock:
            self._owner = threading.get_ident()
            try:
                return self._open()
            finally:
                self._owner = None

    def _open(self) -> Generator[bytes, None, None]:
        if self._closed:
            raise HackRFDeviceError(
                "receiver is closed; construct a new PersistentReceiver "
                "(via HackRF.open_receiver) to start a new stream.")
        if self._gen is not None:
            return self._gen
        h = self._h
        # validate + snap exactly like capture() does, and record params so
        # relative_power_db() etc. can read the gains back. validate_rx returns
        # (freq, sample_rate, lna, vga); amp passes through untouched on RX.
        freq, sample_rate, lna, vga = h.validate_rx(
            self.freq, self.sample_rate, self.lna, self.vga)
        amp = bool(self.amp)
        bw = h._auto_baseband(sample_rate, self.baseband_bw)
        self.freq, self.sample_rate = freq, sample_rate
        self.lna, self.vga, self.amp = lna, vga, amp
        h._record_params(freq=freq, sample_rate=sample_rate, lna=lna, vga=vga,
                         amp=amp, bias_tee=self.bias_tee, baseband_bw=bw,
                         ppm=self.ppm, mode="rx")
        f_hw, sr_hw, extra = h._tuning(
            freq, sample_rate, ppm=self.ppm, ppm_native=self.ppm_native,
            explicit_tuning=self.explicit_tuning)
        argv = ["transfer", "-r", "-", "-f", f_hw, "-s", sr_hw,
                "-l", lna, "-g", vga, "-a", 1 if amp else 0, "-b", int(bw),
                # always explicit: 2026.01 firmware remembers "on" from an
                # earlier run and applies it again if nothing is sent
                "-p", 1 if self.bias_tee else 0,
                *extra]
        h._reset_transfer()
        on_stderr = None
        if self.buffer_stats:
            on_stderr = self._on_stderr     # even without -B: overruns=None
            if h._stats_supported():
                argv.append("-B")
                self._uses_b = True
        # one long-lived stream; large read granularity for sustained rate
        from ._newlines import NewlineRepair, repaired
        self._fix = NewlineRepair()
        self._gen = repaired(h._run(argv, mode="stream",
                                    read_samples=self.read_samples,
                                    on_stderr=on_stderr,
                                    on_start=self._on_start),
                             self._fix, h._newline_detected)
        # register on the live backstop so a dying script reaps it
        from .core import _LIVE
        try:
            _LIVE.add(self)
        except Exception:
            pass
        return self._gen

    def start(self) -> None:
        """Start receiving now, and drop what arrives during settle_secs.

        Without this the tool starts at the first read. Blocks until the first
        samples are in and settle_secs have passed since, so that an antenna
        amplifier powered by bias_tee is up before the samples you read. Raises
        HackRFDeviceError if the board can't be used. Called for you if
        settle_secs was given to open_receiver(); a second call does nothing.
        """
        gen = self._ensure_open()
        if self._started:
            return
        self._started = True
        settle, end = float(self.settle_secs or 0), None
        dropped = 0
        # Keep reading throughout: a full pipe would stall the tool, and what
        # it held would be old samples.
        while end is None or time.monotonic() < end:
            chunk = self._next(gen)
            if chunk is None:
                break
            if end is None:
                end = time.monotonic() + settle
                if not settle:                  # nothing to drop
                    self._carry = chunk
                    return
            dropped += len(chunk)
            # an odd byte is the I of the next sample: keep I and Q in step
            self._carry = chunk[-1:] if dropped % 2 else b""
        self.settled_samples = dropped // 2

    def _reader(self) -> Generator[bytes, None, None]:
        if self.settle_secs is not None and not self._started:
            self.start()
        return self._ensure_open()

    def _on_start(self, proc: subprocess.Popen[bytes]) -> None:
        # Publish the child, THEN check: stop() sets _closed and then looks for
        # a child, so whichever comes second sees the other. This also covers
        # a stop() during the wait between device-busy retries.
        self._proc = proc
        if self._closed:
            raise _Stopped

    def _next(self, gen: Generator[bytes, None, None]) -> bytes | None:
        # One raw chunk; None at the end of the stream or once stopped.
        with self._lock:
            if self._closed:
                return None
            self._owner = threading.get_ident()
            try:
                chunk = next(gen, None)
                self._flowed = True
                self._ended = chunk is None
                return chunk
            except BaseException as e:
                self._ended = True
                if not isinstance(e, (_Stopped, HackRFDeviceError)):
                    raise
                # after stop(), however the child ended is not a failure
                if self._closed:
                    return None
                raise
            finally:
                self._owner = None
                if self._stopped_inside:
                    self._finish()

    def _on_stderr(self, text: str) -> None:
        self._h._record_transfer_stats(text, expected=self._uses_b)
        self.transfer_stats = self._h.last_transfer_stats

    def __enter__(self) -> PersistentReceiver:
        try:
            self._reader()
        except BaseException:           # __exit__ won't be called
            self.close()
            raise
        return self

    def __exit__(self, exc_type: type[BaseException] | None,
                 exc: BaseException | None,
                 tb: TracebackType | None) -> Literal[False]:
        self.close()
        return False

    def _finish(self) -> None:
        # Call with _lock held, so the generator isn't running anywhere.
        if self._gen is not None:
            try:
                self._gen.close()       # interrupts + reaps the child
            except Exception:
                pass
            if self._fix is not None:
                self.newline_repair = self._fix.report()
            self._gen = None
        # only if that teardown was cut short, e.g. by a second Ctrl-C
        self._end_child()
        # keep the atexit backstop for as long as there is a child to stop
        if not self._child_running():
            try:
                from .core import _LIVE
                _LIVE.discard(self)
            except Exception:
                pass

    def _child_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _signal_child(self, step: int) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        from .core import _interrupt
        try:
            if step == 0:
                _interrupt(proc)
            elif step == 1:
                proc.terminate()
            else:
                proc.kill()
        except OSError:
            pass                        # it exited in between

    def _end_child(self) -> None:
        for step, wait in enumerate((2.0, 1.0, 1.0)):
            self._signal_child(step)
            until = time.monotonic() + wait
            while self._child_running() and time.monotonic() < until:
                time.sleep(0.02)
            if not self._child_running():
                return

    def close(self) -> None:
        """Alias of stop()."""
        self._closed = True             # before looking for a child: _on_start
        if self._owner == threading.get_ident():
            # Inside our own read(), e.g. from a signal handler. The read can't
            # move until we return, so end the child here and let the read
            # tidy up when it resumes.
            self._stopped_inside = True
            self._end_child()
            return
        # Normally nobody is reading, or data is flowing and the reader lets go
        # at the next chunk: then the generator does the usual clean teardown.
        # If the reader stays blocked the child has stalled, so end it.
        got = self._lock.acquire(timeout=0.25)
        for step, wait in enumerate((2.0, 1.0, 2.0)):
            if got:
                break
            self._signal_child(step)
            got = self._lock.acquire(timeout=wait)
        if not got:
            self._h.warn("receiver: the reading thread did not let go of the "
                         "stream in time; giving up waiting for it")
            return
        self._owner = threading.get_ident()
        try:
            self._finish()
        finally:
            self._owner = None
            self._lock.release()

    def stop(self) -> None:
        """Interrupt the child cleanly and reap it.

        Safe to call from another thread while one is reading: that read
        returns what it has, and blocks() and callback() end. Returns once the
        child has exited, normally well under a second and at most about 5 s.
        """
        # alias so PersistentReceiver works with the _LIVE backstop, which
        # calls .stop() on whatever it holds
        self.close()

    def is_alive(self) -> bool:
        """Return whether the receiving child process is still running."""
        # Required by the _LIVE atexit backstop, which does `if h.is_alive():
        # h.stop()`. This was MISSING: the resulting AttributeError was swallowed
        # by the backstop's bare `except Exception`, so an orphaned persistent
        # receiver was silently never reaped on interpreter shutdown.
        if self._closed:
            return self._child_running()
        if self._gen is None or self._ended:
            return False
        # not started yet, or between device-busy retries: still in business
        return not self._flowed or self._child_running()

    # ---- data access -------------------------------------------------------
    def read(self, n_samples: int) -> np.ndarray:
        """Return n complex64 samples (fewer if the stream ended or was stopped).

        Consecutive reads are gapless: back-to-back samples from one
        continuous stream.
        """
        # Return EXACTLY n_samples complex64 (or fewer if the stream ends).
        # Pulls and decodes raw bytes from the persistent stream until it has
        # enough; carries any partial trailing pair between calls. No new
        # process is launched -- this is the whole point.
        gen = self._reader()
        need_bytes = int(n_samples) * 2          # 2 int8 per complex sample
        # Collect chunks and join once: `bytes += chunk` copies everything read
        # so far on every append. Checking the carry first also means a small
        # read is served from it, instead of pulling another whole chunk each
        # time and growing the carry without bound.
        parts = [self._carry]
        have = len(self._carry)
        while have < need_bytes:
            chunk = self._next(gen)
            if chunk is None:
                break
            parts.append(chunk)
            have += len(chunk)
        buf = b"".join(parts)
        take = buf[:need_bytes]
        self._carry = buf[need_bytes:]
        # decode, dropping any odd trailing byte (shouldn't happen since we
        # cut on an even boundary, but be safe)
        iq = self._h.decode_iq(take)
        self.total_samples += len(iq)
        return iq

    def blocks(self) -> Iterator[np.ndarray]:
        """Yield decoded complex64 blocks as they arrive (generator)."""
        # Yield decoded complex64 blocks as they arrive (raw cadence), until
        # the stream ends or the caller stops iterating. Good for a continuous
        # consumer that doesn't need a fixed sample count per read.
        # An odd-length chunk splits an I/Q pair across two reads. decode_iq
        # DROPS an odd trailing byte, and dropping one byte here would swap
        # I and Q for every sample that follows (capture()'s stream path
        # carries the byte for exactly this reason). The read1() cap in
        # _run is even, but a pipe is free to return fewer bytes than
        # asked, so the odd case is real. Carry the byte in self._carry,
        # the same buffer read() uses, so blocks() and read() can be mixed.
        gen = self._reader()
        cut = len(self._carry) - (len(self._carry) % 2)
        if cut:                          # whole samples left over by read()
            buf, self._carry = self._carry, self._carry[cut:]
            iq = self._h.decode_iq(buf[:cut])
            self.total_samples += len(iq)
            yield iq
        while (chunk := self._next(gen)) is not None:
            buf = self._carry + chunk
            cut = len(buf) - (len(buf) % 2)
            self._carry = buf[cut:]
            if cut:
                iq = self._h.decode_iq(buf[:cut])
                self.total_samples += len(iq)
                yield iq

    def callback(self, on_block: Callable[[np.ndarray, int], Any], *,
                 max_samples: int | None = None) -> int:
        """Invoke on_block(iq) per block until it returns False or the stream ends."""
        # Inverted loop over blocks(): call on_block(iq, total) per block;
        # stop on False, on max_samples, or stream end.
        start = self.total_samples           # max_samples is for this call
        for iq in self.blocks():
            cont = on_block(iq, self.total_samples)
            if cont is False:
                break
            if max_samples is not None and self.total_samples - start >= max_samples:
                break
        return self.total_samples
