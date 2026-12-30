#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_wav.py'
#   WAV recordings: made here, by hackrf_transfer -w, and converted.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import json
import os
import re
import subprocess
import sys
import wave

import numpy as np
import pytest

from hackrfpy import (HackRF, encode_iq, iq_to_wav, load_iq, read_sigmf_meta,
                      wav_info, wav_to_iq, write_sigmf_meta)
from hackrfpy import wav as W
from hackrfpy.exceptions import (HackRFDeviceError, HackRFEnvironmentError,
                                 HackRFValueError)

NEW = os.environ.get("HACKRFPY_REAL_TOOL")
OLD = os.environ.get("HACKRFPY_REAL_TOOL_OLD")
real = pytest.mark.skipif(not NEW, reason="HACKRFPY_REAL_TOOL not set")
ALL = bytes(range(256)) * 40
HELP = "Usage: [-B] [-w]\n"


@pytest.fixture
def iq(tmp_path):
    p = tmp_path / "a.iq"
    p.write_bytes(ALL)
    return str(p)


def test_wav_is_readable_by_others_and_back(iq, tmp_path):
    out = iq_to_wav(iq, sample_rate=8e6)
    assert out == str(tmp_path / "a.wav")
    with wave.open(out) as w:                       # not our own reader
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate(),
                w.getnframes()) == (2, 1, 8_000_000, len(ALL) // 2)
        got = np.frombuffer(w.readframes(10**6), np.uint8).astype(int) - 128
    assert (got == np.frombuffer(ALL, np.int8)).all()
    back = wav_to_iq(out, str(tmp_path / "b.iq"))
    assert open(back, "rb").read() == ALL


def test_load_iq_reads_both_alike(iq):
    out = iq_to_wav(iq, sample_rate=2e6)
    for k in ({}, dict(count=7), dict(offset_samples=100, count=50),
              dict(offset_samples=5100, count=50), dict(offset_samples=9999)):
        if k != dict(offset_samples=9999):
            assert np.array_equal(load_iq(out, **k), load_iq(iq, **k)), k
    assert load_iq(out, offset_samples=9999).size == 0


def test_raw_samples_named_wav_still_load(tmp_path):
    # what capture(out="x.wav") used to make
    p = tmp_path / "x.wav"
    p.write_bytes(ALL)
    assert encode_iq(load_iq(str(p))) == ALL


def test_sidecar_goes_along(iq):
    write_sigmf_meta(iq, 98.1e6, 2e6, lna=16, extra={"hackrfpy:sha256": "x",
                                                     "core:description": "roof"})
    before = read_sigmf_meta(iq)
    out = iq_to_wav(iq)                 # rate from the sidecar
    m = read_sigmf_meta(out)
    assert m["global"]["core:datatype"] == "cu8"
    assert m["global"]["core:dataset"] == "a.wav"
    assert m["global"]["core:description"] == "roof"
    assert "hackrfpy:sha256" not in m["global"]         # of the other file
    assert m["captures"][0]["core:header_bytes"] == 44
    assert m["captures"][0]["core:datetime"] == before["captures"][0]["core:datetime"]
    assert read_sigmf_meta(iq) == before, "the original's sidecar was replaced"
    back = read_sigmf_meta(wav_to_iq(out, iq[:-4] + "2.iq"))
    assert back["global"]["core:datatype"] == "ci8"
    assert "core:header_bytes" not in back["captures"][0]


def test_refusals(iq, tmp_path):
    with pytest.raises(HackRFValueError, match="sample_rate"):
        iq_to_wav(iq)
    with pytest.raises(HackRFValueError, match="itself"):
        iq_to_wav(iq, iq, sample_rate=2e6)
    assert open(iq, "rb").read() == ALL
    with pytest.raises(HackRFValueError, match="not a WAV"):
        wav_info(iq)
    p = str(tmp_path / "music.wav")
    with wave.open(p, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"1234")
    with pytest.raises(HackRFValueError, match="16 bits"):
        wav_to_iq(p)


def test_extra_chunks_are_skipped(tmp_path):
    p = tmp_path / "sdr.wav"            # SDR# puts its own chunk before the data
    body = W._header(4, 2e6)
    p.write_bytes(body[:36] + b"auxi\x03\x00\x00\x00abc\x00" + body[36:]
                  + bytes([128, 129, 127, 0]) + b"LISTxxxx")
    assert encode_iq(load_iq(str(p))) == bytes([0, 1, 255, 128])


def test_unfinished_header(tmp_path):
    p = tmp_path / "cut.wav"
    p.write_bytes(W._header(0, 0) + bytes(b ^ 0x80 for b in ALL))
    assert wav_info(str(p)) == {"sample_rate": None, "data_offset": 44,
                                "samples": len(ALL) // 2, "complete": False}
    assert open(wav_to_iq(str(p)), "rb").read() == ALL


def test_capture_to_wav(stub_device, tmp_path):
    log = tmp_path / "log"
    h = stub_device(transfer=dict(honor_n=True, help_text=HELP, argv_log=str(log)))
    out = str(tmp_path / "fm.wav")
    h.capture(98e6, 2e6, num_samples=5000, out=out, strict=True)
    assert encode_iq(load_iq(out)) == (bytes(range(256)) * 40)[:10000]
    assert wav_info(out)["complete"] and wav_info(out)["sample_rate"] == 2_000_000
    assert h.last_transfer_stats["samples_written"] == 5000
    g = read_sigmf_meta(out)["global"]
    assert g["core:datatype"] == "cu8"
    from hackrfpy.sigmf import file_sha256
    assert g["hackrfpy:sha256"] == file_sha256(out)
    assert not [f for f in os.listdir(tmp_path) if "tmp" in f], "left behind"


def test_segments_to_wav(stub_device, tmp_path):
    h = stub_device(transfer=dict(honor_n=True, help_text=HELP))
    files = h.capture(98e6, 2e6, segment_secs=0.001, num_samples=5000,
                      out=str(tmp_path / "s.wav"))
    assert [os.path.basename(f) for f in files] == ["s_000.wav", "s_001.wav", "s_002.wav"]
    assert [wav_info(f)["samples"] for f in files] == [2000, 2000, 1000]
    assert not [f for f in os.listdir(tmp_path) if "tmp" in f]


@pytest.mark.parametrize("k, why", [
    (dict(out="a.wav"), "open-ended"),
    (dict(out="a.wav", duration=300), "4.3 GB"),
    (dict(out="a.wav", segment_secs=300), "4.3 GB"),
    (dict(wav_native=True, num_samples=1, out="b.wav"), "out="),
    (dict(wav_native=True, to_stdout=True), "out="),
    (dict(wav_native=True, segment_secs=1), "out="),
    (dict(wav_native=True, duration=300), "GB"),
])
def test_capture_refusals(stub_device, tmp_path, k, why):
    log = tmp_path / "log"
    h = stub_device(transfer=dict(argv_log=str(log)))
    with pytest.raises(HackRFValueError, match=why):
        h.capture(98e6, 8e6, **k)
    assert not log.exists()


def test_long_segmented_wav_is_allowed(stub_device, tmp_path, capsys):
    # the limit is per file
    h = stub_device(transfer={})
    h.capture(98e6, 8e6, duration=3600, segment_secs=60, out=str(tmp_path / "a.wav"),
              print_cmd=True)
    assert "a_000.wav" in capsys.readouterr().out


def test_space_for_both_files(stub_device, tmp_path, monkeypatch):
    import collections
    import shutil
    usage = collections.namedtuple("u", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: usage(0, 0, 25000))
    h = stub_device(transfer=dict(honor_n=True))
    with pytest.raises(HackRFEnvironmentError, match="for a moment"):
        h.capture(98e6, 2e6, num_samples=7000, out=str(tmp_path / "a.wav"))
    h.capture(98e6, 2e6, num_samples=7000, out=str(tmp_path / "a.iq"))


def test_wav_is_not_transmitted_as_it_is(iq, stub_device):
    h = stub_device(transfer={})
    h.set_mode("tx")
    with pytest.raises(HackRFValueError, match="wav_to_iq"):
        h.transmit(433e6, 2e6, iq_to_wav(iq, sample_rate=2e6))


def test_cli(iq, tmp_path):
    def hrf(*a):
        return subprocess.run([sys.executable, "-m", "hackrfpy.cli", *a],
                              capture_output=True, text=True, cwd=tmp_path)
    r = hrf("wav", iq, "-s", "2M")
    assert r.returncode == 0 and r.stdout.strip().endswith("a.wav"), r.stderr
    r = hrf("wav", str(tmp_path / "a.wav"), "back.iq")
    assert r.returncode == 0 and (tmp_path / "back.iq").read_bytes() == ALL
    assert "sample_rate" in hrf("wav", iq).stderr
    for a in (["--wav-native"], ["--wav-native", "-n", "9", "-o", "-"]):
        r = hrf("rx", "-f", "98M", *a)
        assert r.returncode != 0 and "--wav-native" in r.stderr


# ---- the real hackrf_transfer --------------------------------------------
@real
@pytest.mark.parametrize("which", ["new", "old"])
def test_native(which, tmp_path, monkeypatch):
    tools = NEW if which == "new" else OLD
    if not tools:
        pytest.skip("HACKRFPY_REAL_TOOL_OLD not set")
    monkeypatch.chdir(tmp_path)
    h = HackRF(tools_dir=tools)
    h.capture(98.1e6, 8e6, num_samples=300_000, wav_native=True)
    name = h.last_params["out"]
    assert re.fullmatch(r"HackRF_\d{8}_\d{6}Z_98100kHz_IQ\.wav", name)
    assert h.last_transfer_stats["samples_written"] == 300_000
    native = (tmp_path / name).read_bytes()
    assert read_sigmf_meta(name)["captures"][0]["core:header_bytes"] == 44
    # ours is the same, byte for byte
    h.capture(98.1e6, 8e6, num_samples=300_000, out="ours.wav")
    assert (tmp_path / "ours.wav").read_bytes() == native


@real
def test_native_name_is_local_time_despite_the_z(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TZ", "XYZ+6")
    h = HackRF(tools_dir=NEW)
    h.capture(98.1e6, 8e6, num_samples=1000, wav_native=True)
    utc = read_sigmf_meta(h.last_params["out"])["captures"][0]["core:datetime"]
    hour = int(h.last_params["out"].split("_")[2][:2])
    assert (int(utc[11:13]) - hour) % 24 in (6, 7)      # 7: across an hour


@real
def test_native_killed(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    h = HackRF(tools_dir=NEW)
    handle = h.capture(98.1e6, 8e6, wav_native=True)
    import time
    time.sleep(0.6)
    handle._proc.kill()
    handle.wait()
    name, = [f for f in os.listdir(".") if f.endswith(".wav")]
    assert not wav_info(name)["complete"]
    assert load_iq(name).size > 100_000
    # a timed one that had to be killed says so
    monkeypatch.setattr(HackRF, "_sigint_and_reap",
                        staticmethod(lambda p, grace=5: (p.kill(), p.communicate())[1]))
    h.capture(98.1e6, 8e6, duration=0.6, wav_native=True)
    assert "wav_to_iq" in caplog.text


@real
def test_native_timed_is_complete(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    h = HackRF(tools_dir=NEW)
    h.capture(98.1e6, 8e6, duration=0.6, wav_native=True)
    assert wav_info(h.last_params["out"])["complete"]


@real
def test_triggered_wav_leaves_nothing_without_a_trigger(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_TRIGGER", str(tmp_path / "wire"))
    h = HackRF(tools_dir=NEW)
    with pytest.raises(HackRFDeviceError, match="no trigger"):
        h.capture(98e6, 8e6, num_samples=1000, out=str(tmp_path / "a.wav"),
                  trigger=True, trigger_timeout=0.5)
    assert os.listdir(tmp_path) == []


def test_sidecar_is_valid_json(iq):
    write_sigmf_meta(iq, 1e8, 2e6)
    json.loads(open(iq_to_wav(iq) + ".sigmf-meta").read())
