#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_hardware.py'
#   Tests that need a connected HackRF. Auto-skip when absent (see conftest).
#
#   SAFETY: every test here is READ-ONLY / receive-only. None transmit, none
#   write firmware. They run automatically whenever a board is detected, so
#   they must never do anything that could affect hardware or the spectrum.
#
#   These exist to validate the real device paths -- the things stubs and
#   frozen fixtures can't prove: that hackrf_info output matches the parser,
#   that a real capture yields the right sample count, that hackrf_sweep -N
#   actually terminates, that the reap paths stop a real child cleanly.
#
#
#   Author(s): Lauren Linkous
#   Last Update: December 22, 2026
##--------------------------------------------------------------------\

import time

import numpy as np
import pytest

from hackrfpy import HackRF, load_iq, read_sigmf_meta
from hackrfpy.exceptions import HackRFDeviceError

# A small, USB-friendly capture config used across tests. 2 Msps keeps data
# volume low; FM center is always legal to receive and usually has signal.
RX_FREQ = 100_000_000
RX_RATE = 2_000_000
SWEEP_LO, SWEEP_HI = 88_000_000, 108_000_000


# ---- identity / detection --------------------------------------------------
@pytest.mark.hardware
def test_info_returns_board():
    h = HackRF()
    parsed = h.info()
    assert parsed["boards"], "expected a connected board"
    b = parsed["boards"][0]
    # real device must report a serial and a HackRF board id
    assert b.get("serial_number")
    assert "hackrf" in (b.get("board_id_number", "")).lower()


@pytest.mark.hardware
def test_detect_reports_ready():
    h = HackRF()
    det = h.detect()
    assert det["found"] is True
    assert det["ready"] is True
    assert det["count"] >= 1
    assert det["boards"][0]["is_hackrf"] is True
    # firmware should be reported (string like "2024.02.1 (API:1.08)")
    assert det["boards"][0]["firmware"]


@pytest.mark.hardware
def test_identify_matches_detect():
    h = HackRF()
    board = h.identify()
    assert board is not None
    assert board["is_hackrf"] is True
    # identify by the real serial substring should find the same board
    serial = board["serial"]
    again = h.identify(serial[-8:])
    assert again is not None
    assert again["serial"] == serial


@pytest.mark.hardware
def test_from_device_probes_ok():
    # fail-fast constructor: should succeed with a board present
    h = HackRF.from_device()
    assert h is not None


@pytest.mark.hardware
def test_features_reports_capabilities():
    h = HackRF()
    feats = h.features()
    # a real modern board/tools should support streaming + sweep -N
    assert feats["stdout_streaming"] is True
    assert feats["sweep_num_sweeps"] is True


# ---- doctor / preflight ----------------------------------------------------
@pytest.mark.hardware
def test_doctor_finds_tools():
    h = HackRF()
    report = h.doctor()
    assert report["tools"].get("hackrf_info")
    assert not report["problems"], report["problems"]


@pytest.mark.hardware
def test_preflight_clean_with_board():
    h = HackRF()
    report = h.preflight()
    # core tools present, board detected -> no problems
    assert not report["problems"], report["problems"]
    assert report["features"]["stdout_streaming"] is True


# ---- receive: the real capture path ---------------------------------------
@pytest.mark.hardware
def test_capture_array_returns_exact_count():
    h = HackRF()
    n = 100_000
    iq = h.capture_array(RX_FREQ, RX_RATE, n)
    assert iq.dtype == np.complex64
    assert len(iq) == n                      # EXACTLY the requested count
    # real samples should not be all-zero (we're receiving something)
    assert not np.all(iq == 0)
    # int8 full-scale normalized to ~[-1,1)
    assert np.max(np.abs(iq)) <= 1.5


@pytest.mark.hardware
def test_pipe_bytes_and_newline_repair():
    """The raw `-r -` pipe, and the library's repaired stream, byte for byte.

    On Windows, hackrf_transfer writes stdout in text mode: every 0x0A byte
    arrives as 0x0D 0x0A. So the raw pipe must be either exact, or exactly
    that translation; capture_array, which repairs it, must come out clean
    either way. That can only be judged when 0x0A bytes occur, which needs
    signal: so 10 Msps with high gain, and a skip (not a pass) when too few
    turn up. With -n the length is known, so extra bytes can't be lost samples.
    """
    h = HackRF()
    rate, n, gains = 10_000_000, 2_000_000, {"lna": 32, "vga": 40}
    raw = b"".join(h._run(["transfer", "-r", "-", "-f", RX_FREQ, "-s", rate,
                           "-l", gains["lna"], "-g", gains["vga"], "-n", n],
                          mode="stream"))
    lf = raw.count(b"\n")
    if lf < 100:
        pytest.skip(f"inconclusive: only {lf} 0x0A bytes in the raw pipe; "
                    "connect an antenna or tune RX_FREQ to a strong signal")
    translated = len(raw) != 2 * n
    if translated:
        assert raw.count(b"\r\n") == lf, (
            f"{len(raw) - 2 * n:+d} bytes, but not every 0x0A follows a 0x0D: "
            "wrong length for some other reason")
        assert len(raw.replace(b"\r\n", b"\n")) == 2 * n

    iq = h.capture_array(RX_FREQ, rate, n, **gains)
    data = h.encode_iq(iq)
    assert len(iq) == n
    lf2 = data.count(b"\n")
    if lf2 >= 100:
        # chance level is a few percent; translation left in would be 100%
        assert data.count(b"\r\n") < 0.5 * lf2, "newline translation left in"
    if translated:
        assert h.last_newline_repair["translated"] is True


@pytest.mark.hardware
def test_buffer_stats_reported_on_file_and_stream_paths(tmp_path):
    h = HackRF()
    if not h._stats_supported():
        pytest.skip("hackrf_transfer has no -B")
    h.capture(RX_FREQ, RX_RATE, num_samples=3_000_000, buffer_stats=True,
              out=str(tmp_path / "cap.iq"))
    assert h.last_transfer_stats["totals"] is not None
    assert h.last_transfer_stats["samples_written"] == 3_000_000
    # Over a second, so the per-second lines give a count even where the
    # interrupt ends the tool before its summary (Windows before 2026.01)
    h.capture_array(RX_FREQ, RX_RATE, 3_000_000, buffer_stats=True)
    assert h.last_transfer_stats["overruns"] is not None


@pytest.mark.hardware
def test_capture_to_file_with_sigmf(tmp_path):
    h = HackRF()
    out = str(tmp_path / "cap.iq")
    h.capture(RX_FREQ, RX_RATE, num_samples=50_000, out=out, sigmf=True)
    iq = load_iq(out)
    assert len(iq) == 50_000
    meta = read_sigmf_meta(out)
    assert meta["captures"][0]["core:frequency"] == RX_FREQ
    assert meta["global"]["core:sample_rate"] == RX_RATE


@pytest.mark.hardware
def test_capture_callback_fires_on_real_stream():
    h = HackRF()
    blocks = {"n": 0, "samples": 0}

    def on_block(iq, total):
        blocks["n"] += 1
        blocks["samples"] += len(iq)

    total = h.capture_callback(RX_FREQ, RX_RATE, on_block=on_block,
                               max_samples=200_000)
    assert blocks["n"] > 0                   # callback actually fired
    assert total >= 200_000


@pytest.mark.hardware
def test_capture_stream_context_reaps():
    # the stream context manager must yield real blocks and stop cleanly
    h = HackRF()
    got = 0
    with h.capture_stream(RX_FREQ, RX_RATE) as blocks:
        for iq in blocks:
            got += len(iq)
            if got >= 200_000:
                break                        # early exit must reap the child
    assert got >= 200_000


@pytest.mark.hardware
def test_scan_frequencies_real():
    h = HackRF()
    freqs = [100_000_000, 433_920_000]
    out = h.scan_frequencies(freqs, RX_RATE, num_samples=20_000)
    assert set(out.keys()) == set(freqs)
    assert all(len(v) == 20_000 for v in out.values())


# ---- sweep: the termination + ordering behavior ---------------------------
@pytest.mark.hardware
def test_sweep_collect_terminates():
    # the big one: a bounded sweep (-N) must actually TERMINATE, not hang.
    h = HackRF()
    t0 = time.time()
    rows = h.sweep_collect(SWEEP_LO, SWEEP_HI, num_sweeps=1)
    elapsed = time.time() - t0
    assert rows, "sweep returned no rows"
    assert elapsed < 30, "sweep did not terminate promptly"
    # each row has the expected structure
    r = rows[0]
    assert "hz_low" in r and "hz_high" in r and "db" in r
    assert isinstance(r["db"], list) and len(r["db"]) >= 1


@pytest.mark.hardware
def test_sweep_rows_share_timestamp_per_pass():
    # hackrf_sweep stamps each USB transfer; a pass over 20 MHz fits in one or two
    h = HackRF()
    rows = h.sweep_collect(SWEEP_LO, SWEEP_HI, num_sweeps=1)
    times = set(r["time"] for r in rows)
    # one pass -> ideally one timestamp; allow a little slack for boundary
    assert len(times) <= 2


@pytest.mark.hardware
def test_sweep_to_file_writes(tmp_path):
    h = HackRF()
    out = str(tmp_path / "sweep.csv")
    h.sweep_to_file(SWEEP_LO, SWEEP_HI, out, num_sweeps=1)
    import os
    assert os.path.getsize(out) > 0


# ---- read-only device management -------------------------------------------
@pytest.mark.hardware
def test_operacake_list_runs():
    # no Opera Cake attached is fine -- it just must run without error
    h = HackRF()
    try:
        h.resolve("operacake")
    except HackRFDeviceError:
        pytest.skip("hackrf_operacake is not installed")
    out = h.operacake_list()
    text = out[0] if isinstance(out, tuple) else str(out)
    assert isinstance(text, str)


@pytest.mark.hardware
def test_monitor_frequencies_real():
    # sweep-backed power monitoring across two real frequencies, one pass
    h = HackRF()
    updates = []
    h.monitor_frequencies([100_000_000, 433_920_000], span_hz=3_000_000,
                           on_update=lambda u: (updates.append(u), False)[1])
    assert updates, "expected at least one monitor update"
    u = updates[0]
    assert set(u.keys()) == {100_000_000, 433_920_000}
    assert all(v is not None for v in u.values())


@pytest.mark.hardware
def test_persistent_receiver_amortizes_startup():
    # the persistent receiver should serve multiple reads from ONE process,
    # paying the spin-up once. Verify exact counts come back on real hardware.
    h = HackRF()
    with h.open_receiver(RX_FREQ, RX_RATE) as rx:
        a = rx.read(100_000)
        b = rx.read(100_000)
    assert len(a) == 100_000
    assert len(b) == 100_000
    assert not np.all(a == 0)        # real signal
    assert a.dtype == np.complex64


@pytest.mark.hardware
@pytest.mark.parametrize("how", ["read", "blocks", "callback"])
def test_receiver_stops_from_another_thread(how):
    # the board must be free again the moment stop() returns
    import threading
    h = HackRF()
    for _ in range(2):
        rx, got = h.open_receiver(RX_FREQ, RX_RATE, buffer_stats=True), []

        def consume(rx=rx, got=got):
            if how == "read":
                while not got or got[-1] == 20_000:
                    try:
                        got.append(len(rx.read(20_000)))
                    except HackRFDeviceError:           # stopped between reads
                        break
            elif how == "blocks":
                for b in rx.blocks():
                    got.append(len(b))
            else:
                rx.callback(lambda b, n: got.append(len(b)))

        reader = threading.Thread(target=consume, daemon=True)
        reader.start()
        deadline = time.monotonic() + 10
        while not got and time.monotonic() < deadline:
            time.sleep(0.01)
        assert got, "no samples arrived"
        t0 = time.monotonic()
        rx.stop()
        assert time.monotonic() - t0 < 5
        assert not rx.is_alive() and rx.transfer_stats is not None
        reader.join(5)
        assert not reader.is_alive()
        assert len(h.capture_array(RX_FREQ, RX_RATE, 10_000)) == 10_000
