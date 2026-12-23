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

from types import TracebackType
from typing import Any, Callable, Generator, Iterator, Literal

import numpy as np

from ._host import HostOps
from .exceptions import HackRFDeviceError


class PersistentReceiver:
    """A long-lived receive stream: one child process, many reads.

    Returned by HackRF.open_receiver(). Consecutive read(n) calls are
    gapless (back-to-back samples from one continuous stream). Use as a
    context manager, or call stop(), to guarantee the child is reaped;
    the atexit backstop and OS dead-man cover abnormal exits.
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
                 baseband_bw: float | None = None,
                 read_samples: int = 131072,
                 buffer_stats: bool = False) -> None:
        self._h = hackrf
        self.freq = freq
        self.sample_rate = sample_rate
        self.lna = lna
        self.vga = vga
        self.amp = amp
        self.baseband_bw = baseband_bw
        self.read_samples = read_samples
        self._gen: Generator[bytes, None, None] | None = None   # raw-bytes stream
        self._carry = b""           # leftover bytes between reads (odd splits)
        self._closed = False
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
                         amp=amp, baseband_bw=bw, mode="rx")
        argv = ["transfer", "-r", "-", "-f", int(freq), "-s", int(sample_rate),
                "-l", lna, "-g", vga, "-a", 1 if amp else 0, "-b", int(bw)]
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
                                    on_stderr=on_stderr),
                             self._fix, h._newline_detected)
        # register on the live backstop so a dying script reaps it
        from .core import _LIVE
        try:
            _LIVE.add(self)
        except Exception:
            pass
        return self._gen

    def _on_stderr(self, text: str) -> None:
        self._h._record_transfer_stats(text, expected=self._uses_b)
        self.transfer_stats = self._h.last_transfer_stats

    def __enter__(self) -> PersistentReceiver:
        self._ensure_open()
        return self

    def __exit__(self, exc_type: type[BaseException] | None,
                 exc: BaseException | None,
                 tb: TracebackType | None) -> Literal[False]:
        self.close()
        return False

    def close(self) -> None:
        """Alias of stop()."""
        if self._closed:
            return
        self._closed = True
        if self._gen is not None:
            try:
                self._gen.close()       # interrupts + reaps the child
                if self._fix is not None:
                    self.newline_repair = self._fix.report()
            except Exception:
                pass
            self._gen = None
        try:
            from .core import _LIVE
            _LIVE.discard(self)
        except Exception:
            pass

    def stop(self) -> None:
        """Interrupt the child cleanly and reap it; returns (out, err, rc)."""
        # alias so PersistentReceiver works with the _LIVE backstop, which
        # calls .stop() on whatever it holds
        self.close()

    def is_alive(self) -> bool:
        """Return whether the receiving child process is still running."""
        # Required by the _LIVE atexit backstop, which does `if h.is_alive():
        # h.stop()`. This was MISSING: the resulting AttributeError was swallowed
        # by the backstop's bare `except Exception`, so an orphaned persistent
        # receiver was silently never reaped on interpreter shutdown.
        return self._gen is not None and not self._closed

    # ---- data access -------------------------------------------------------
    def read(self, n_samples: int) -> np.ndarray:
        """Return up to n complex64 samples (fewer only if the stream ended).

        Consecutive reads are gapless: back-to-back samples from one
        continuous stream.
        """
        # Return EXACTLY n_samples complex64 (or fewer if the stream ends).
        # Pulls and decodes raw bytes from the persistent stream until it has
        # enough; carries any partial trailing pair between calls. No new
        # process is launched -- this is the whole point.
        gen = self._ensure_open()
        need_bytes = int(n_samples) * 2          # 2 int8 per complex sample
        # Collect chunks and join once: `bytes += chunk` copies everything read
        # so far on every append. Checking the carry first also means a small
        # read is served from it, instead of pulling another whole chunk each
        # time and growing the carry without bound.
        parts = [self._carry]
        have = len(self._carry)
        while have < need_bytes:
            chunk = next(gen, None)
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
        gen = self._ensure_open()
        for chunk in gen:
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
        for iq in self.blocks():
            cont = on_block(iq, self.total_samples)
            if cont is False:
                break
            if max_samples is not None and self.total_samples >= max_samples:
                break
        return self.total_samples
