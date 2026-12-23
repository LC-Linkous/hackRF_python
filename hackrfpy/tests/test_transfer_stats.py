#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_transfer_stats.py'
#   Lost-sample reporting (hackrf_transfer -B), the file length check, strict
#   mode, and the provenance in the SigMF sidecar. No device needed; the stderr
#   samples follow the format strings in hackrf_transfer.c.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import ast
import hashlib
import math
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from hackrfpy import parse_transfer_stats, read_sigmf_meta, write_sigmf_meta
from hackrfpy.exceptions import HackRFDeviceError, HackRFValueError

SEC = ("16.0 MB / 1.000 sec = 16.0 MB/second, average power -21.3 dBfs, "
       "14336 bytes free in buffer, {n} overruns, longest {b} bytes\n")
SUMMARY = ("Transfer statistics:\n32000000 bytes transferred by M0\n"
           "31950848 bytes transferred by M4\n{n} overruns, longest {b} bytes\n")
HELP_B = "Usage:\n\t[-B] # Print buffer statistics during transfer\n"
HELP_OLD = "Usage:\n\t[-R] # Repeat TX mode (default is off)\n"


def _lines(text):
    return text.splitlines()


# ---- parser ----------------------------------------------------------------
def test_parse_seconds_and_summary():
    s = parse_transfer_stats(SEC.format(n=1, b=512) + SEC.format(n=3, b=16384)
                             + "\nExiting...\nTotal time: 2.00012 s\n"
                             + SUMMARY.format(n=3, b=16384))
    assert s["overruns"] == 3
    assert s["totals"] == {"m0_bytes": 32000000, "m4_bytes": 31950848,
                           "overruns": 3, "longest_bytes": 16384}
    assert [r["shortfalls"] for r in s["seconds"]] == [1, 3]
    assert s["seconds"][0] == {
        "mb": 16.0, "unit": "MB", "secs": 1.0, "mb_per_s": 16.0,
        "power_dbfs": -21.3, "buffer_bytes": 14336, "shortfalls": 1,
        "longest_bytes": 512}
    assert s["total_time_s"] == 2.00012
    assert s["stalled"] is False and s["dropped_frames"] == 0


def test_parse_counter_is_cumulative_max_not_sum():
    s = parse_transfer_stats(SEC.format(n=1, b=9) + SEC.format(n=3, b=9)
                             + SEC.format(n=3, b=9))
    assert s["totals"] is None
    assert s["overruns"] == 3


def test_parse_padded_mib_without_b_is_unknown_not_zero():
    s = parse_transfer_stats(
        " 3.9 MiB / 1.001 sec =  3.9 MiB/second, average power -30.1 dBfs\n")
    assert s["seconds"][0]["unit"] == "MiB"
    assert s["seconds"][0]["mb_per_s"] == 3.9
    assert s["overruns"] is None


def test_parse_line_from_2021_tools_without_power():
    s = parse_transfer_stats("15.7 MiB / 1.000 sec = 15.7 MiB/second\n")
    assert len(s["seconds"]) == 1 and s["seconds"][0]["power_dbfs"] is None


def test_parse_summary_only():
    # a capture under a second never prints a per-second line
    s = parse_transfer_stats(SUMMARY.format(n=0, b=0))
    assert s["overruns"] == 0 and s["seconds"] == []


def test_parse_transmit_wording():
    s = parse_transfer_stats(SEC.format(n=2, b=64).replace("free", "filled")
                             .replace("overruns", "underruns"))
    assert s["overruns"] == 2


@pytest.mark.parametrize("power", ["nan", "-nan", "-nan(ind)", "-inf"])
def test_parse_stall_line_keeps_the_counter(power):
    # zero bytes in a second makes the power 0/0; that line is also the last
    # one to carry the overrun count
    s = parse_transfer_stats(
        SEC.format(n=7, b=64).replace("-21.3", power).replace("16.0", " 0.0")
        + "\nCouldn't transfer any bytes for one second.\n")
    assert s["stalled"] is True
    assert s["overruns"] == 7
    assert not math.isfinite(s["seconds"][0]["power_dbfs"])


def test_parse_dropped_frames_sum_bytes_crlf_and_empty():
    assert parse_transfer_stats(
        "dropped frames: [2]\ndropped frames: [3]\n")["dropped_frames"] == 5
    assert parse_transfer_stats(SUMMARY.format(n=4, b=1)
                                .replace("\n", "\r\n").encode())["overruns"] == 4
    for empty in (None, "", b""):
        assert parse_transfer_stats(empty)["overruns"] is None


def test_parse_firmware_without_m0_state():
    # tools know -B, the board's firmware does not
    s = parse_transfer_stats(
        "16.0 MB / 1.000 sec = 16.0 MB/second, average power -21.3 dBfs"
        "\nhackrf_get_m0_state() failed: USB error (-1000)\n")
    assert len(s["seconds"]) == 1 and s["overruns"] is None


# ---- file captures ---------------------------------------------------------
def _file_device(stub_device, *, n=0, samples=1000, **spec):
    spec = {"help_text": HELP_B, "write_samples": samples,
            "stderr_lines": _lines(SUMMARY.format(n=n, b=16384 if n else 0)),
            **spec}
    return stub_device(transfer=spec)


def test_capture_passes_b_only_on_request(stub_device, tmp_path):
    log = tmp_path / "argv"
    h = _file_device(stub_device, argv_log=str(log))
    out = str(tmp_path / "a.iq")
    h.capture(100e6, 8e6, num_samples=1000, out=out)
    h.capture(100e6, 8e6, num_samples=1000, out=out, buffer_stats=True)
    h.capture(100e6, 8e6, num_samples=1000, out=out, buffer_stats=True)
    runs = [ast.literal_eval(ln) for ln in log.read_text().splitlines()]
    # the -h probe runs once, and only once someone asks for statistics
    assert [("-h" in r, "-B" in r) for r in runs] == [
        (False, False), (True, False), (False, True), (False, True)]


def test_capture_return_value_unchanged_and_stats_stored(stub_device, tmp_path,
                                                         caplog):
    h = _file_device(stub_device, n=3)
    res = h.capture(100e6, 8e6, num_samples=1000,
                    out=str(tmp_path / "a.iq"), buffer_stats=True)
    assert isinstance(res, tuple) and len(res) == 3 and res[2] == 0
    s = h.last_transfer_stats
    assert s["overruns"] == 3
    assert s["samples_written"] == s["samples_requested"] == 1000
    assert "3 overrun(s)" in caplog.text


def test_old_tool_without_b_reports_unknown(stub_device, tmp_path, caplog):
    h = _file_device(stub_device, help_text=HELP_OLD, reject_b=True,
                     stderr_lines=())
    for _ in range(2):
        h.capture(100e6, 8e6, num_samples=1000,
                  out=str(tmp_path / "a.iq"), buffer_stats=True)
    assert h.last_transfer_stats["overruns"] is None       # unknown, not 0
    assert h.last_transfer_stats["samples_written"] == 1000
    assert caplog.text.count("overrun count unavailable") == 1


def test_old_tool_usage_text_never_becomes_samples(stub_device):
    # the dangerous version: rejecting -B prints usage to stdout and exits 0,
    # which on `-r -` would decode as IQ
    h = stub_device(transfer=dict(help_text=HELP_OLD, reject_b=True,
                                  emit_bytes=b"\x40\x20" * 500))
    iq = h.capture_array(100e6, 8e6, 500, buffer_stats=True)
    assert len(iq) == 500 and np.all(iq == np.complex64(0.5 + 0.25j))
    assert h.last_transfer_stats["overruns"] is None
    with h.open_receiver(100e6, 8e6, buffer_stats=True) as rx:
        assert np.all(rx.read(500) == np.complex64(0.5 + 0.25j))
    assert rx.transfer_stats["overruns"] is None


def test_stats_survive_a_failed_run_and_reset_on_the_next(stub_device, tmp_path):
    h = _file_device(stub_device, exit_code=1, stderr_lines=_lines(
        SEC.format(n=5, b=1) + "\nCouldn't transfer any bytes for one second."))
    with pytest.raises(HackRFDeviceError):
        h.capture(100e6, 8e6, num_samples=1000, out=str(tmp_path / "a.iq"),
                  buffer_stats=True)
    assert h.last_transfer_stats["stalled"] is True
    assert h.last_transfer_stats["overruns"] == 5
    h.capture(100e6, 8e6, to_stdout=True).close()
    assert h.last_transfer_stats is None


def test_dry_run_shows_b_and_runs_nothing(stub_device, tmp_path, capsys):
    log = tmp_path / "argv"
    h = _file_device(stub_device, argv_log=str(log))
    h.capture(100e6, 8e6, num_samples=10, print_cmd=True, buffer_stats=True)
    assert "-B" in capsys.readouterr().out.split()
    assert not log.exists()


@pytest.mark.parametrize("written", [0, 600, 1400])
def test_wrong_length_warns(stub_device, tmp_path, caplog, written):
    h = _file_device(stub_device, samples=written)
    h.capture(100e6, 8e6, num_samples=1000, out=str(tmp_path / "a.iq"))
    assert h.last_transfer_stats["samples_written"] == written
    assert f"holds {written} samples, 1000 were requested" in caplog.text


def test_missing_file_is_a_mismatch(stub_device, tmp_path):
    h = _file_device(stub_device, samples=None)
    with pytest.raises(HackRFDeviceError, match="holds 0 samples"):
        h.capture(100e6, 8e6, num_samples=1000, strict=True,
                  out=str(tmp_path / "a.iq"))


def test_exact_length_is_silent(stub_device, tmp_path, caplog):
    h = _file_device(stub_device)
    h.capture(100e6, 8e6, num_samples=1000, out=str(tmp_path / "a.iq"),
              strict=True)
    assert caplog.text == ""


def test_strict_raises_on_overruns_but_keeps_file_and_sidecar(stub_device,
                                                              tmp_path):
    h = _file_device(stub_device, n=2)
    out = str(tmp_path / "a.iq")
    with pytest.raises(HackRFDeviceError, match="2 overrun"):
        h.capture(100e6, 8e6, num_samples=1000, out=out, strict=True)
    assert read_sigmf_meta(out)["global"]["hackrf:overruns"] == 2


def test_strict_refused_where_it_cannot_apply(stub_device):
    h = _file_device(stub_device)
    for kw in (dict(to_stdout=True, num_samples=10), dict()):
        with pytest.raises(HackRFValueError, match="strict"):
            h.capture(100e6, 8e6, strict=True, **kw)


def test_segmented_passes_b_and_strict_raises(stub_device, tmp_path):
    h = _file_device(stub_device, n=1)
    with pytest.raises(HackRFDeviceError, match="1 overrun"):
        h.capture(100e6, 8e6, segment_secs=0.001, strict=True,
                  out=str(tmp_path / "s.iq"))
    g = read_sigmf_meta(str(tmp_path / "s_000.iq"))["global"]
    assert g["hackrf:overruns"] == 1
    assert "hackrfpy:sha256" not in g          # off by default: widens the gap


def test_open_ended_handle_exposes_stats(stub_device, tmp_path):
    h = _file_device(stub_device, idle=True,
                     stderr_lines=_lines(SEC.format(n=4, b=8)))
    p = h.capture(100e6, 8e6, out=str(tmp_path / "a.iq"), buffer_stats=True)
    until = time.monotonic() + 10.0            # readable while it runs
    while p.transfer_stats()["overruns"] is None and time.monotonic() < until:
        time.sleep(0.02)
    p.stop()
    assert p.transfer_stats()["overruns"] == 4


# ---- stream paths ----------------------------------------------------------
def test_stream_paths_get_the_summary_after_interrupt(stub_device):
    # the stub prints its summary only once its blocked pipe write completes,
    # like the real tool, so this fails if teardown stops reading
    h = stub_device(transfer=dict(help_text=HELP_B, flow_then_stderr=(
        "Caught signal 2\n" + SUMMARY.format(n=3, b=16384))))
    iq = h.capture_array(100e6, 8e6, 1000, buffer_stats=True)
    assert len(iq) == 1000
    assert h.last_transfer_stats["totals"]["overruns"] == 3

    with h.open_receiver(100e6, 8e6, buffer_stats=True) as rx:
        rx.read(1000)
        assert rx.transfer_stats is None       # not until the stream ends
    assert rx.transfer_stats["overruns"] == 3

    with pytest.raises(HackRFDeviceError, match="3 overrun"):
        h.capture_array(100e6, 8e6, 1000, strict=True)


def test_strict_array_rejects_early_end(stub_device):
    h = stub_device(transfer=dict(help_text=HELP_B, emit_bytes=b"\x01\x02" * 50,
                                  stderr_lines=_lines(SUMMARY.format(n=0, b=0))))
    with pytest.raises(HackRFDeviceError, match="after 50 of 100"):
        h.capture_array(100e6, 8e6, 100, strict=True)


def test_stats_teardown_is_bounded_for_a_deaf_child(stub_device):
    h = stub_device(transfer=dict(help_text=HELP_B, stdout_flood=1 << 40,
                                  ignore_interrupt=True))
    t0 = datetime.now()
    h.capture_array(100e6, 8e6, 1000, buffer_stats=True)
    assert datetime.now() - t0 < timedelta(seconds=10)
    assert h.last_transfer_stats["overruns"] is None


# ---- receiver buffering ----------------------------------------------------
def _fed_receiver(stub_device, chunks):
    rx = stub_device(transfer={}).open_receiver(100e6, 8e6)
    rx._gen = iter(chunks)
    return rx


def test_read_does_not_copy_the_buffer_per_chunk(stub_device):
    # counts the bytes re-copied by `buf += chunk` rather than timing it, which
    # would be noise on CI
    chunk = bytes(1 << 16)
    copied = {"n": 0}

    class Counting(bytes):
        def __radd__(self, other):             # bytes + Counting lands here
            copied["n"] += len(other)
            return bytes(other) + bytes(self)
    rx = _fed_receiver(stub_device, [Counting(chunk) for _ in range(64)])
    assert len(rx.read(64 * (1 << 15))) == 64 * (1 << 15)
    assert copied["n"] == 0


def test_small_reads_do_not_grow_the_carry(stub_device):
    raw = bytes(i % 256 for i in range(4096))
    pulled = {"n": 0}

    def src():
        for _ in range(50):
            pulled["n"] += 1
            yield raw
    rx = _fed_receiver(stub_device, src())
    got = np.concatenate([rx.read(64) for _ in range(40)])   # 5120 bytes
    assert pulled["n"] == 2                    # used to pull one chunk per read
    assert rx._h.encode_iq(got) == (raw + raw)[:5120]


def test_read_after_stream_end_drains_the_carry(stub_device):
    rx = _fed_receiver(stub_device, [b"\x01\x02" * 100])
    assert [len(rx.read(60)) for _ in range(3)] == [60, 40, 0]


# ---- SigMF provenance ------------------------------------------------------
INFO = ["hackrf_info version: 2026.01.3", "libhackrf version: 2026.01.3 (0.9.2)",
        "Found HackRF", "Index: 0", "Serial number: 00000000000000001234abcd",
        "Board ID Number: 2 (HackRF One)",
        "Firmware Version: 2026.01.3 (API:1.10)"]


def test_sidecar_provenance(stub_device, tmp_path):
    import hackrfpy
    h = _file_device(stub_device, n=0)
    stub_device(info=dict(stdout_lines=INFO))      # same tools_dir
    out = str(tmp_path / "a.iq")
    before = datetime.now(timezone.utc)
    h.capture(100e6, 8e6, num_samples=1000, out=out, buffer_stats=True,
              sigmf_extra={"core:description": "bench", "sdr_dsp:run": 7})
    meta = read_sigmf_meta(out)
    g = meta["global"]
    data = open(out, "rb").read()
    assert g["hackrfpy:sha256"] == hashlib.sha256(data).hexdigest()
    assert g["hackrfpy:version"] == hackrfpy.__version__
    assert g["hackrf:baseband_filter_bw_hz"] == h.last_params["baseband_bw"]
    assert g["hackrf:serial"] == "00000000000000001234abcd"
    assert g["hackrf:firmware"].startswith("2026.01.3")
    assert g["hackrf:tools_version"] == "2026.01.3"
    assert g["hackrf:overruns"] == 0
    assert g["core:description"] == "bench"
    assert {e["name"] for e in g["core:extensions"]} == {
        "hackrf", "hackrfpy", "sdr_dsp"}
    assert datetime.fromisoformat(meta["captures"][0]["core:datetime"]) >= before

    sigmffile = pytest.importorskip("sigmf.sigmffile")
    (tmp_path / "a.sigmf-data").write_bytes(data)
    sigmffile.fromfile(str(tmp_path / "a.sigmf-meta")).validate()


def test_sidecar_time_is_the_start_not_the_end(stub_device, tmp_path):
    h = _file_device(stub_device, idle=True)
    out = str(tmp_path / "a.iq")
    t0 = datetime.now(timezone.utc)
    h.capture(100e6, 8e6, duration=1.5, out=out)
    took = datetime.now(timezone.utc) - t0
    stamp = datetime.fromisoformat(
        read_sigmf_meta(out)["captures"][0]["core:datetime"])
    assert took >= timedelta(seconds=1.5)
    assert stamp - t0 < timedelta(seconds=1.0)


def test_sidecar_omits_ambiguous_board(stub_device, tmp_path):
    # two boards and no serial= : which one recorded this is unknown
    h = _file_device(stub_device)
    stub_device(info=dict(stdout_lines=INFO + [
        "Found HackRF", "Index: 1", "Serial number: 000000000000000055556666",
        "Board ID Number: 2 (HackRF One)", "Firmware Version: 2024.02.1"]))
    out = str(tmp_path / "a.iq")
    h.capture(100e6, 8e6, num_samples=1000, out=out, sigmf_sha256=False)
    g = read_sigmf_meta(out)["global"]
    assert "hackrf:serial" not in g and "hackrf:firmware" not in g
    assert "hackrfpy:sha256" not in g
    assert g["hackrf:tools_version"] == "2026.01.3"
    h.serial = "55556666"
    h.capture(100e6, 8e6, num_samples=1000, out=out)
    assert read_sigmf_meta(out)["global"]["hackrf:firmware"] == "2024.02.1"


def test_writer_keeps_caller_extension_declaration(tmp_path):
    mine = {"name": "sdr_dsp", "version": "2.1.0", "optional": True}
    write_sigmf_meta(str(tmp_path / "a.iq"), 1e8, 8e6, lna=16, extra={
        "sdr_dsp:x": 1, "core:extensions": [mine]})
    exts = read_sigmf_meta(str(tmp_path / "a.iq"))["global"]["core:extensions"]
    assert mine in exts and {e["name"] for e in exts} == {"sdr_dsp", "hackrf"}


def test_segment_stamps_are_their_own_start(stub_device, tmp_path):
    # the hackrf_info run after the first segment must not move its stamp
    h = _file_device(stub_device)
    stub_device(info=dict(stdout_lines=INFO))
    real = h.detect

    def slow_detect():
        time.sleep(0.4)
        return real()
    h.detect = slow_detect
    left = {"n": 2}

    def est(*a, **k):
        if not left["n"]:
            raise KeyboardInterrupt
        left["n"] -= 1
        return {"total_bytes": 0, "bytes_per_sec": 1}
    h.estimate_capture = est
    h.capture(100e6, 8e6, segment_secs=0.001, out=str(tmp_path / "s.iq"))
    t = [datetime.fromisoformat(read_sigmf_meta(str(tmp_path / f"s_00{i}.iq"))
                                ["captures"][0]["core:datetime"]) for i in (0, 1)]
    assert t[1] - t[0] >= timedelta(seconds=0.4)
