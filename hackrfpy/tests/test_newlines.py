#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_newlines.py'
#   Repair of the Windows newline translation on `-r -` streams.
#   The translated data is made with bytes.replace, which is what the Windows
#   C runtime does to binary written through a text-mode stdout.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import os
import random

import numpy as np
import pytest

from hackrfpy import _newlines
from hackrfpy._newlines import NewlineRepair


def _samples(n, rms, seed=1):
    rng = np.random.default_rng(seed)
    return np.clip(rng.normal(0, rms, n), -128, 127).astype(np.int8).tobytes()


def _translate(raw):
    return raw.replace(b"\n", b"\r\n")


def _run(data, enabled=True, seed=0, max_chunk=70000):
    rng = random.Random(seed)
    fix, out, i = NewlineRepair(enabled), [], 0
    while i < len(data):
        n = rng.randint(1, max_chunk)
        out.append(fix.feed(data[i:i + n]))
        i += n
    out.append(fix.flush())
    return b"".join(out), fix


@pytest.mark.parametrize("rms", [2.3, 4.3, 30.0])
@pytest.mark.parametrize("seed", range(4))
def test_translated_stream_is_restored_exactly(rms, seed):
    raw = _samples(2_000_000, rms, seed)
    got, fix = _run(_translate(raw), seed=seed)
    assert fix.translated is True
    assert got == raw
    assert fix.bytes_removed == raw.count(b"\n")


@pytest.mark.parametrize("rms", [2.3, 4.3, 30.0])
@pytest.mark.parametrize("seed", range(4))
def test_clean_stream_is_left_alone(rms, seed):
    raw = _samples(2_000_000, rms, seed)
    got, fix = _run(raw, seed=seed)
    assert fix.translated is False and got == raw and fix.bytes_removed == 0


def test_original_crlf_pairs_survive():
    raw = b"ab\r\ncd\r\r\n" * 50 + b"\n\nx\r"
    for size in (1, 2, 3, 7, 1000):
        got, fix = _run(_translate(raw), max_chunk=size)
        assert got == raw and fix.translated is True


def test_weak_signal_without_newline_bytes_is_not_held():
    # rms 1.6 had no 0x0A at all in a real 2 Msps capture: nothing to repair,
    # and nothing may be held back
    raw = bytes(b % 10 for b in range(100_000))
    fix = NewlineRepair(True)
    assert fix.feed(raw) == raw and fix.translated is None


def test_holds_only_from_the_first_crlf():
    fix = NewlineRepair(True)
    assert fix.feed(b"abc\r") == b"abc"
    assert fix.feed(b"\ndef") == b""            # undecided: held
    assert fix.feed(b"g\nh") == b"\r\ndefg\nh"  # one bare 0x0A: clean


def test_trailing_cr_carried_across_chunks():
    raw = _samples(400_000, 4.3)
    data = _translate(raw)
    cuts = [i + 1 for i in range(len(data) - 1) if data[i] == 0x0D][:200]
    fix, out, prev = NewlineRepair(True), [], 0
    for c in cuts + [len(data)]:
        out.append(fix.feed(data[prev:c]))
        prev = c
    assert b"".join(out) + fix.flush() == raw


def test_disabled_off_windows_by_default(monkeypatch):
    monkeypatch.setattr(_newlines, "ENABLED", False)
    raw = _translate(_samples(100_000, 30))
    fix = NewlineRepair()
    assert fix.feed(raw) == raw and fix.translated is False


def test_rare_newlines_decide_at_the_cap(monkeypatch):
    monkeypatch.setattr(_newlines, "_HOLD_CAP", 1000)
    data = b"x\r\n" + b"y" * 2000 + b"\r\nz"
    got, fix = _run(data, max_chunk=500)
    assert fix.translated is True and got == b"x\n" + b"y" * 2000 + b"\nz"


def test_a_stream_that_ends_undecided_is_repaired():
    # 1 to 7 0x0A bytes, each after a 0x0D: too few to decide on the way, but
    # one that didn't follow a 0x0D would have settled it as clean
    fix = NewlineRepair(True)
    assert fix.feed(b"a\r\nb") == b"a"
    assert fix.flush() == b"\nb"
    assert fix.report() == {"translated": True, "bytes_removed": 1}


def test_flush_keeps_a_trailing_cr_and_leaves_no_evidence_alone():
    fix = NewlineRepair(True)
    assert fix.feed(b"a\r\nb\r") + fix.flush() == b"a\nb\r"
    fix = NewlineRepair(True)                      # no 0x0A at all
    assert fix.feed(b"ab\r") + fix.flush() == b"ab\r"
    assert fix.report() == {"translated": None, "bytes_removed": 0}
    fix = NewlineRepair(True)                      # one clean 0x0A decides it
    assert fix.feed(b"a\r\nb\nc") + fix.flush() == b"a\r\nb\nc"
    assert fix.translated is False


@pytest.mark.parametrize("sigma, size", [(3, 4_000), (2.0, 2_000_000)])
def test_short_and_weak_streams_survive_translation(sigma, size):
    # what 1.3.0 got wrong: few 0x0A bytes, whether the stream is short or long
    few = 0
    for seed in range(6):
        raw = np.round(np.random.default_rng(seed).normal(0, sigma, size)
                       ).astype(np.int8).tobytes()
        few += 1 <= raw.count(b"\n") < _newlines._EVIDENCE
        fix, sent = NewlineRepair(True), _translate(raw)
        got = b"".join(fix.feed(sent[i:i + 65536]) for i in range(0, len(sent), 65536))
        assert got + fix.flush() == raw
    assert few >= 2, "the case under test didn't occur"


# ---- through the library ---------------------------------------------------
@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(_newlines, "ENABLED", True)


def test_a_repair_decided_at_the_end_warns_and_is_reported(stub_device, windows, caplog):
    raw = bytes([1, 2, 10, 4, 5, 6, 10, 8]) + bytes([3, 4]) * 100
    h = stub_device(transfer=dict(emit_bytes=_translate(raw)))
    iq = h.capture_array(1e8, 8e6, num_samples=len(raw) // 2)
    assert h.encode_iq(iq) == raw
    assert h.last_newline_repair == {"translated": True, "bytes_removed": 2}
    assert "text mode" in caplog.text


def test_capture_array_repairs(stub_device, windows, caplog):
    raw = _samples(400_000, 30)
    h = stub_device(transfer=dict(emit_bytes=_translate(raw)))
    iq = h.capture_array(100e6, 8e6, 200_000)
    assert h.encode_iq(iq) == raw
    assert h.last_newline_repair == {"translated": True,
                                     "bytes_removed": raw.count(b"\n")}
    assert caplog.text.count("text mode") == 1


def test_capture_stream_and_receiver_repair(stub_device, windows):
    raw = _samples(400_000, 30)
    h = stub_device(transfer=dict(emit_bytes=_translate(raw)))
    with h.capture_stream(100e6, 8e6) as blocks:
        got = np.concatenate(list(blocks))
    assert h.encode_iq(got) == raw
    with h.open_receiver(100e6, 8e6) as rx:
        assert h.encode_iq(rx.read(200_000)) == raw
    assert rx.newline_repair["translated"] is True


def test_fixed_tool_untouched(stub_device, windows):
    raw = _samples(400_000, 30)
    h = stub_device(transfer=dict(emit_bytes=raw))
    assert h.encode_iq(h.capture_array(100e6, 8e6, 200_000)) == raw
    assert h.last_newline_repair["translated"] is False


def test_real_windows_capture():
    # first 64 KB of a real 20 Msps `-r -` capture from hackrf-tools
    # git-b1dbb47 on Windows 10: every 0x0A preceded by 0x0D
    import pathlib
    p = pathlib.Path(__file__).parent / "fixtures" / "windows_pipe_20Msps.bin"
    data = p.read_bytes()
    got, fix = _run(data, max_chunk=4096)
    assert fix.translated is True
    assert len(data) - len(got) == data.count(b"\r\n")
    assert _translate(got) == data


@pytest.mark.skipif(os.name != "nt", reason="the C runtime's text mode is Windows-only")
def test_real_crt_text_mode_is_repaired(stub_device):
    # No forcing: on Windows the repair must switch itself on. The stub writes
    # through the real C runtime in text mode, the way hackrf_transfer.exe does.
    h = stub_device(transfer=dict(honor_n=True, crt_text=True))
    n = 100_000
    want = (bytes(range(256)) * (2 * n // 256 + 1))[:2 * n]
    raw = b"".join(h._run(["transfer", "-r", "-", "-n", n], mode="stream"))
    assert raw != want and raw.replace(b"\r\n", b"\n") == want   # bug reproduced
    got = np.concatenate(list(h.capture(100e6, 8e6, to_stdout=True, num_samples=n)))
    assert h.encode_iq(got) == want
    assert h.last_newline_repair == {"translated": True,
                                     "bytes_removed": want.count(b"\n")}
