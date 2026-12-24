#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy
#   'src/hackrfpy/_newlines.py'
#
#   Undo the newline translation hackrf_transfer.exe applies to `-r -`.
#
#   hackrf_transfer never puts stdout in binary mode, so on Windows the C
#   runtime writes every 0x0A byte as 0x0D 0x0A. Each inserted byte swaps I and
#   Q for everything after it. Files (-r <path>) are opened "wb" and are fine.
#   Confirmed on Windows 10 with hackrf-tools git-b1dbb47: undoing it gave back
#   exactly the bytes requested with -n, at 8, 10 and 20 Msps.
#
#   The translation is exactly reversible: replacing every 0x0D 0x0A with 0x0A
#   restores the original, including original 0x0D 0x0A pairs (written as
#   0x0D 0x0D 0x0A).
#
#   It is DETECTED, not assumed, so a fixed tool is left alone: translation
#   puts 0x0D before every 0x0A, while in real samples a 0x0A follows a 0x0D
#   only by chance. One 0x0A without a 0x0D proves the stream clean;
#   _EVIDENCE in a row with one counts as translated (chance: below 1e-12 for
#   typical signals). Bytes before the first 0x0A are the same either way, so
#   only data from that point on is held back while deciding.
#
#   A stream that ends with fewer (short, or a weak signal) counts as
#   translated too: every 0x0A it had followed a 0x0D, and one that didn't
#   would have settled it as clean. The cost is a rare wrong guess on a clean
#   stream whose only 0x0A follows a 0x0D by chance.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

from __future__ import annotations

import os
from typing import Any, Callable, Generator, Iterable

_EVIDENCE = 8
_HOLD_CAP = 16 << 20      # never hold more than this while deciding
# Only the Windows C runtime translates; a module flag so tests can turn it on
ENABLED = os.name == "nt"


class NewlineRepair:
    """Streaming filter: feed() raw chunks, get repaired bytes back."""

    def __init__(self, enabled: bool | None = None) -> None:
        if enabled is None:
            enabled = ENABLED
        # None: undecided, True: translated (repairing), False: clean
        self.translated: bool | None = None if enabled else False
        self.bytes_removed = 0
        self._held = b""
        self._scan = 0            # next index of _held to look for 0x0A
        self._seen = 0            # 0x0A bytes so far, all preceded by 0x0D

    def report(self) -> dict[str, Any]:
        return {"translated": self.translated,
                "bytes_removed": self.bytes_removed}

    def feed(self, chunk: bytes) -> bytes:
        if self.translated is False:
            return chunk
        buf = self._held + chunk
        self._held = b""
        if self.translated:
            return self._undo(buf)
        return self._decide(buf)

    def flush(self) -> bytes:
        # End of stream. Still undecided with a 0x0A seen: see the header.
        out = b""
        if self.translated is None and self._seen:
            self.translated = True
            buf, self._held = self._held, b""
            out = self._undo(buf)
        # a 0x0D held back in case a 0x0A followed is real data after all
        out, self._held = out + self._held, b""
        return out

    def _undo(self, buf: bytes) -> bytes:
        if buf.endswith(b"\r"):              # its 0x0A may be in the next chunk
            buf, self._held = buf[:-1], b"\r"
        out = buf.replace(b"\r\n", b"\n")
        self.bytes_removed += len(buf) - len(out)
        return out

    def _decide(self, buf: bytes) -> bytes:
        i = self._scan
        while True:
            j = buf.find(b"\n", i)
            if j < 0:
                break
            # j == 0 can't be translated: a trailing 0x0D is always held back
            if j == 0 or buf[j - 1] != 0x0D:
                self.translated = False
                return buf
            if self._seen == 0 and j > 1:
                # release what came before the first 0x0D 0x0A; the same
                # bytes either way. Hold the rest from that 0x0D on.
                out = buf[:j - 1]
                self._seen, self._scan = 1, 2
                return out + self._decide(buf[j - 1:])
            self._seen += 1
            if self._seen >= _EVIDENCE:
                self.translated = True
                return self._undo(buf)
            i = j + 1
        if self._seen == 0:
            keep = 1 if buf.endswith(b"\r") else 0
            self._held, self._scan = buf[len(buf) - keep:], 0
            return buf[:len(buf) - keep]
        if len(buf) >= _HOLD_CAP:            # rare 0x0A: go with what we have
            self.translated = True
            return self._undo(buf)
        self._held, self._scan = buf, len(buf)
        return b""

def repaired(inner: Iterable[bytes], repair: NewlineRepair,
             on_detect: Callable[[NewlineRepair], None] | None = None
             ) -> Generator[bytes, None, None]:
    """Wrap a raw `-r -` chunk stream; closing this closes the inner one."""
    announced = False

    def announce() -> None:
        nonlocal announced
        if repair.translated and not announced:
            announced = True
            if on_detect is not None:
                on_detect(repair)

    try:
        for chunk in inner:
            out = repair.feed(chunk)
            announce()
            if out:
                yield out
        tail = repair.flush()
        announce()                       # may only have been decided just now
        if tail:
            yield tail
    finally:
        close = getattr(inner, "close", None)
        if close is not None:
            close()
