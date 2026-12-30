#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy
#   'src/hackrfpy/_txfeed.py'
#
#   Feeds hackrf_transfer -t - : samples from memory, through a pipe, to a
#   transmitter that must neither run dry nor run on. Three threads:
#
#     producer   takes blocks from the caller's iterable into a queue
#     writer     queue -> pipe; the pipe is only read as fast as the board sends
#     caller     waits, and ends it all when the time is up, whatever the other
#                two are stuck in
#
#   What the tool does with a pipe, and what is done about it here:
#
#     - It holds four blocks of 256 KiB, 65 ms at 8 Msps. After that the board
#       sends zeros until more arrives, and only -B tells. -> queue, filled
#       before the start; -B; a warning.
#     - It takes the end of the data for an empty file if it falls on the end of
#       a block, and then stops without sending what it still holds. -> one more
#       sample.
#     - After a second without samples it gives up, and then hangs, waiting for
#       samples. -> close the pipe, raise.
#     - Before 2022 it drops the block in which the data ends, and what it still
#       holds. -> zeros to drop.
#     - On Windows it reads the pipe in text mode: byte 26 ends the data, and 13
#       10 loses the 13. -> avoid them, by one step of 128.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

from __future__ import annotations

import os
import queue
import threading
import time
from typing import Any, Callable, Iterable

import numpy as np

from .exceptions import HackRFDeviceError, HackRFValueError
from .transfer_stats import parse_transfer_stats

BLOCK = 262144                  # TRANSFER_BUFFER_SIZE in libhackrf
_PIECE = 32768
TEXT_MODE = os.name == "nt"
PIPE_MARGIN = 3.0               # seconds for the tool to open the board and end
_REPLAY = 4 * BLOCK             # enough to start again if the board was busy


def text_mode_safe(data: bytes, last: int = 0) -> tuple[bytes, int]:
    # Bytes that come through a Windows text-mode pipe unchanged, as close to
    # `data` as can be, and how many were altered. last: the byte before them.
    a = np.frombuffer(data, np.uint8).copy()
    end = a == 26                               # Ctrl-Z: end of file
    a[end] = 27
    before = np.concatenate([np.array([last], np.uint8), a[:-1]])
    pair = (before == 13) & (a == 10)           # CR LF: becomes LF
    a[pair] = 11
    return a.tobytes(), int(end.sum() + pair.sum())


def sample_bytes(block: Any, warn: Callable[[str], None]) -> bytes:
    # what a caller passes as samples -> int8 I/Q, or a reason why not
    if isinstance(block, (bytes, bytearray, memoryview)):
        data = bytes(block)
    else:
        a = np.asarray(block)
        if a.dtype == np.int8:
            data = a.tobytes()
        elif not (np.issubdtype(a.dtype, np.complexfloating)
                  or np.issubdtype(a.dtype, np.floating)):
            raise HackRFValueError(
                f"samples must be complex numbers or int8 I/Q, not {a.dtype}")
        else:
            peak = max(np.abs(a.real).max(initial=0), np.abs(a.imag).max(initial=0))
            if not np.isfinite(peak):
                raise HackRFValueError("samples must be finite numbers")
            if peak > 1.001:
                warn(f"samples reach {peak:.2f}; everything beyond +/-1 is "
                       f"clipped, which distorts the signal")
            from .core import encode_iq
            data = encode_iq(a)                 # 1-D only, or it raises
    if len(data) % 2:
        raise HackRFValueError("int8 I/Q with an odd number of bytes: the last "
                               "sample is only half there")
    return data


class _Stuck(Exception):
    pass


class Feed:
    # h is the HackRF, seen from its mixins
    def __init__(self, h: Any, blocks: Iterable[Any], *, sample_rate: float,
                 limit: int | None, buffer_secs: float) -> None:
        self.h = h
        self.blocks = blocks
        self.left = None if limit is None else 2 * limit
        n = max(_PIECE * 4, int(2 * sample_rate * buffer_secs))
        self.q: queue.Queue[bytes | None] = queue.Queue(n // _PIECE + 1)
        self.quit = threading.Event()
        self.error: BaseException | None = None
        self.warned = False
        self.adjusted = 0
        self.sent: list[bytes | None] | None = []      # for a second attempt
        self.producer = threading.Thread(target=self._produce, daemon=True,
                                         name="hackrfpy-tx-producer")

    def _warn_once(self, msg: str) -> None:
        if not self.warned:
            self.warned = True
            self.h.warn(msg)

    # ---- producer ----------------------------------------------------------
    def _put(self, item: bytes | None) -> None:
        while not self.quit.is_set():
            try:
                self.q.put(item, timeout=0.1)
                return
            except queue.Full:
                pass
        raise _Stuck

    def _produce(self) -> None:
        rest = b""          # small blocks are joined, so the queue has a length
        try:
            for block in self.blocks:
                data = sample_bytes(block, self._warn_once)
                if self.left is not None:
                    data = data[:self.left]
                    self.left -= len(data)
                data = rest + data
                whole = len(data) // _PIECE * _PIECE
                for i in range(0, whole, _PIECE):
                    self._put(data[i:i + _PIECE])
                rest = data[whole:]
                if self.left == 0 or self.quit.is_set():
                    break
            if rest:
                self._put(rest)
            self._put(None)
        except _Stuck:
            pass
        except BaseException as e:              # the caller's, to be raised there
            self.error = e
        finally:
            close = getattr(self.blocks, "close", None)
            if close is not None:
                try:
                    close()
                except Exception:
                    pass

    # ---- writer ------------------------------------------------------------
    def _items(self) -> Iterable[bytes | None]:
        yield from list(self.sent or [])
        while not self.quit.is_set():
            try:
                item = self.q.get(timeout=0.1)
            except queue.Empty:
                continue
            if self.sent is not None:
                self.sent.append(item)
                if sum(len(x) for x in self.sent if x) > _REPLAY:
                    self.sent = None            # long since transmitting
            yield item

    def _write(self, pipe: Any, lock: threading.Lock, old: bool) -> None:
        total, last = 0, 0
        self.adjusted = 0

        def put(data: bytes) -> None:
            nonlocal total, last
            if TEXT_MODE:
                data, n = text_mode_safe(data, last)
                self.adjusted += n
            with lock:
                pipe.write(data)
                pipe.flush()
            total += len(data)
            last = data[-1] if data else last
        try:
            for item in self._items():
                if item is not None:
                    put(item)
                    continue
                if old:
                    pad = -total % BLOCK + 5 * BLOCK
                else:
                    pad = 0 if total % BLOCK else 2
                for i in range(0, pad, _PIECE):
                    put(bytes(min(_PIECE, pad - i)))
                break
            with lock:
                pipe.close()
        except (OSError, ValueError):
            try:            # the tool is gone; its exit status says why
                pipe.close()
            except (OSError, ValueError):
                pass

    # ---- caller ------------------------------------------------------------
    def run(self, argv: list[Any], *, wall: float, late_is_error: bool) -> Any:
        h = self.h
        use_b = h._stats_supported()
        argv = [*argv, *(["-B"] if use_b else [])]
        h._reset_transfer()
        self.producer.start()
        try:
            t0 = time.monotonic()
            while (not self.q.full() and self.producer.is_alive()
                   and self.error is None):             # nothing on the air yet
                if time.monotonic() - t0 > max(wall, 5):
                    if self.q.empty():
                        raise HackRFDeviceError("no samples to transmit arrived")
                    break
                time.sleep(0.005)
            if self.error is not None:
                raise self.error
            if self.q.queue[0] is None:
                raise HackRFValueError("there are no samples to transmit")
            for attempt in range(max(0, int(h.busy_retries)) + 1):
                out, err, rc, cut = self._attempt(argv, wall, old=not use_b)
                text = h._text_of(err)
                if self.error is not None:
                    raise self.error
                from .core import _is_busy
                if (cut or rc in (0, None) or not _is_busy(text)
                        or self.sent is None or attempt == h.busy_retries):
                    break
                time.sleep(h.busy_backoff * 2 ** attempt)
        finally:
            self.quit.set()
        stats = parse_transfer_stats(text)
        stats["samples_adjusted"] = self.adjusted
        h.last_transfer_stats = stats
        if stats["stalled"]:
            raise HackRFDeviceError("no samples arrived for a second, so "
                                    "hackrf_transfer gave up")
        if not cut and rc not in (0, None):
            raise HackRFDeviceError(f"hackrf_transfer exited {rc}: {text.strip()}")
        if cut and late_is_error:
            raise HackRFDeviceError("hackrf_transfer did not finish in time")
        if stats["overruns"]:
            h.warn(f"the transmission has {stats['overruns']} gap(s): samples "
                   f"did not arrive in time. A longer buffer_secs, a lower "
                   f"sample rate or larger blocks may help.")
        return out, err, rc

    def _attempt(self, argv: list[Any], wall: float, old: bool) -> Any:
        handle = self.h._run(argv, mode="handle", kind="tx", feed_stdin=True)
        lock, pipe = threading.Lock(), handle._proc.stdin
        writer = threading.Thread(target=self._write, args=(pipe, lock, old),
                                  daemon=True, name="hackrfpy-tx-writer")
        t0, cut = time.monotonic(), False
        try:
            writer.start()
            while handle.is_alive() and self.error is None and not cut:
                time.sleep(0.01)
                # it has given up, but still waits for samples to end
                if b"Couldn't transfer" in b"".join(list(handle._err_chunks)):
                    break
                cut = time.monotonic() - t0 >= wall
        finally:
            if handle.is_alive():
                self.quit.set()
                # The tool may be waiting for samples and can't end before it
                # has some. If the writer has the lock it is not waiting.
                if lock.acquire(timeout=0.3):
                    try:
                        pipe.close()
                    except OSError:
                        pass
                    lock.release()
                handle.stop()
        out, err, rc = handle.wait()
        writer.join(timeout=2)
        return out, err, rc, cut
