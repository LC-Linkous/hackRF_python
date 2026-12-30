#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy  'tests/test_tuning_and_trigger.py'
#   Crystal correction, explicit tuning, the hardware trigger and hackrf_sweep's
#   FFTW options, as far as they can be checked without the real tools (see
#   test_real_tool.py for the rest). No device.
#
#
#   Author(s): Lauren Linkous
##--------------------------------------------------------------------\

import os
import sys

import numpy as np
import pytest

from hackrfpy import HackRF, cli, read_sigmf_meta
from hackrfpy.exceptions import HackRFDeviceError, HackRFValueError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "examples"))


@pytest.fixture
def ran(monkeypatch, tmp_path):
    h, calls = HackRF(), []

    def run(argv, **k):
        calls.append([str(a) for a in argv])
        return (x for x in ()) if k.get("mode") == "stream" else ("", "", 0)
    monkeypatch.setattr(h, "_run", run)
    monkeypatch.setattr(h, "detect", lambda: {})
    monkeypatch.setattr(h, "_tool_help", lambda key: "[-F force] [-H] # ")
    (tmp_path / "tx.iq").write_bytes(bytes(64))
    monkeypatch.chdir(tmp_path)
    return h, calls


def _opt(argv, name):
    return argv[argv.index(name) + 1] if name in argv else None


# ---- ppm -------------------------------------------------------------------
def test_ppm_reaches_every_kind_of_transfer(ran):
    h, calls = ran
    k = dict(ppm=10)
    h.capture(1e9, 8e6, num_samples=10, sigmf=False, **k)
    h.capture(1e9, 8e6, segment_secs=1, duration=1, sigmf=False, **k)
    list(h.capture(1e9, 8e6, to_stdout=True, **k))
    h.capture_array(1e9, 8e6, 10, **k)
    h.scan_frequencies([1e9], 8e6, 10, **k)
    with h.open_receiver(1e9, 8e6, **k) as rx:
        rx.read(1)
    h.set_mode("tx")
    h.transmit(1e9, 8e6, "tx.iq", **k)
    h.transmit_cw(1e9, 8e6, duration=1, **k)
    assert len(calls) == 8
    assert {(_opt(a, "-f"), _opt(a, "-s")) for a in calls} == {("999990000", "7999920")}
    assert not any("-C" in a for a in calls)


def test_ppm_native_leaves_it_to_the_tool(ran):
    h, calls = ran
    h.capture(1e9, 8e6, num_samples=10, sigmf=False, ppm=10, ppm_native=True)
    a = calls[0]
    assert (_opt(a, "-f"), _opt(a, "-s"), _opt(a, "-C")) == ("1000000000", "8000000", "10")


def test_no_ppm_changes_nothing(ran):
    h, calls = ran
    h.capture(433.92e6, 8e6, num_samples=10, sigmf=False)
    assert _opt(calls[0], "-f") == "433920000" and not {"-C", "-i", "-H"} & set(calls[0])


@pytest.mark.parametrize("k", [
    dict(ppm=float("nan")), dict(ppm="much"), dict(ppm=433e6), dict(ppm=1.5, ppm_native=True)])
def test_bad_ppm(ran, k):
    h, calls = ran
    with pytest.raises(HackRFValueError, match="ppm|whole"):
        h.capture(1e9, 8e6, num_samples=10, **k)
    assert calls == []


def test_ppm_may_move_a_valid_value_over_the_edge(ran):
    # 20 Msps on a slow crystal has to be asked for as 20000200, which the tool
    # refuses without -F
    h, calls = ran
    h.capture(6e9, 20e6, num_samples=10, sigmf=False, ppm=-10)
    assert _opt(calls[0], "-s") == "20000200" and "-F" in calls[0]


def test_sidecar_has_the_true_frequency_and_the_correction(stub_device, tmp_path):
    h = stub_device(transfer=dict(write_samples=10), info={})
    h.capture(1e9, 8e6, num_samples=10, out=str(tmp_path / "a.iq"), ppm=2.5, bias_tee=True)
    m = read_sigmf_meta(str(tmp_path / "a.iq"))
    assert m["captures"][0]["core:frequency"] == 1e9
    assert m["global"]["core:sample_rate"] == 8e6
    assert m["global"]["hackrfpy:ppm"] == 2.5 and m["global"]["hackrf:bias_tee"] is True


@pytest.mark.parametrize("error", [12.4, -7.8])
def test_the_example_measures_and_cancels_the_error(monkeypatch, capsys, error):
    # a board whose crystal is off: it tunes and samples that much too fast,
    # and doesn't know
    import crystal_correction as ex
    signal, k = 441e6, 1 + error / 1e6

    def board(self, argv, **_):
        argv = [str(a) for a in argv]
        tuned, rate = (float(_opt(argv, o)) for o in ("-f", "-s"))
        t = np.arange(1 << 20) / (rate * k)
        rng = np.random.default_rng(1)
        iq = 0.3 * np.exp(2j * np.pi * (signal - tuned * k) * t)
        iq += rng.normal(0, 0.05, len(t)) + 1j * rng.normal(0, 0.05, len(t))
        yield self.encode_iq(iq.astype(np.complex64))
    monkeypatch.setattr(HackRF, "_run", board)
    monkeypatch.setattr(HackRF, "_tool_help", lambda self, key: "[-F force]")
    monkeypatch.setattr(sys, "argv", ["x", "--signal", "441M"])
    assert ex.main() == 0
    out = capsys.readouterr().out
    assert abs(float(out.split("ppm=")[1]) - error) < 0.05
    assert abs(int(out.split("with it at")[1].split("(")[1].split(" Hz")[0])) <= 5


# ---- explicit tuning -------------------------------------------------------
@pytest.mark.parametrize("freq, tuning, expected", [
    (2.6e9, (2.6e9, 0, "bypass"), ["-i", "2600000000", "-m", "0"]),
    (100e6, (2.6e9, 2.5e9, "low"), ["-i", "2600000000", "-m", "1", "-o", "2500000000"]),
    (5e9, (2.6e9, 2.4e9, "high"), ["-i", "2600000000", "-m", "2", "-o", "2400000000"]),
])
def test_explicit_tuning(ran, freq, tuning, expected):
    h, calls = ran
    h.capture(freq, 8e6, num_samples=10, sigmf=False, explicit_tuning=tuning)
    i = calls[0].index("-i")
    assert calls[0][i:i + len(expected)] == expected


@pytest.mark.parametrize("tuning, k, why", [
    ((2.6e9, 2.5e9, "high"), {}, "tunes to 5100 MHz"),
    ((2.6e9, 2.5e9, "lowpass"), {}, "one of"),
    ((2.6e9, 2.5e9), {}, "is \\(if_hz"),
    ((2.6e9, 2.5e9, "low"), dict(ppm=1), "ppm"),
])
def test_bad_explicit_tuning(ran, tuning, k, why):
    h, calls = ran
    with pytest.raises(HackRFValueError, match=why):
        h.capture(100e6, 8e6, num_samples=10, explicit_tuning=tuning, **k)
    assert calls == []


# ---- trigger ---------------------------------------------------------------
@pytest.mark.parametrize("k", [{}, dict(num_samples=5, segment_secs=1),
                               dict(num_samples=5, to_stdout=True)])
def test_triggered_capture_needs_an_end_and_a_file(ran, k):
    h, calls = ran
    with pytest.raises(HackRFValueError, match="trigger"):
        h.capture(1e8, 8e6, trigger=True, **k)
    assert calls == []


def test_triggered_repeat_needs_an_end(ran):
    h, calls = ran
    h.set_mode("tx")
    with pytest.raises(HackRFValueError, match="needs an end"):
        h.transmit(1e8, 8e6, "tx.iq", repeat=True, trigger=True)
    with pytest.raises(HackRFValueError, match="needs an end"):
        h.transmit_cw(1e8, 8e6, trigger=True)
    h.set_mode("rx")
    with pytest.raises(Exception, match="(?i)mode"):
        h.transmit(1e8, 8e6, "tx.iq", trigger=True)
    assert calls == []


@pytest.mark.parametrize("bounds, n", [
    (dict(), "32"),                                     # the file
    (dict(repeat=True, max_duration=2), "16000000"),
    (dict(repeat=True, max_duration=2, duration=1), "8000000"),
    (dict(repeat=True, max_duration=2, num_samples=100), "100"),
])
def test_triggered_transmit_is_bounded_in_the_tool(ran, monkeypatch, bounds, n):
    # not by our clock: it doesn't know when the pulse came
    h, _ = ran
    seen = []
    monkeypatch.setattr(h, "_run_triggered", lambda argv, secs, **k: seen.append(
        ([str(a) for a in argv], secs, k)))
    h.set_mode("tx")
    h.transmit(1e8, 8e6, "tx.iq", trigger=True, trigger_timeout=7, **bounds)
    argv, secs, k = seen[0]
    assert _opt(argv, "-n") == n and secs == int(n) / 8e6
    assert k["kind"] == "tx" and k["timeout"] == 7


@pytest.mark.parametrize("bad", [0, -1, float("nan"), 1e30])
def test_bad_trigger_timeout(ran, bad):
    h, calls = ran
    with pytest.raises(HackRFValueError, match="trigger_timeout"):
        h.capture(1e8, 8e6, num_samples=5, trigger=True, trigger_timeout=bad)
    assert calls == []


def test_trigger_dry_run(capsys, stub_device):
    h = stub_device(transfer={})
    h.capture(1e8, 8e6, num_samples=5, trigger=True, print_cmd=True)
    assert capsys.readouterr().out.split()[-1] == "-H"


# ---- hackrf_sweep options --------------------------------------------------
def test_sweep_options(ran, monkeypatch):
    h, calls = ran
    k = dict(fft_plan="patient", wisdom_file="w.txt", pass_timestamps=True)
    monkeypatch.setattr(h, "_tool_help", lambda key: "[-P x] [-W x] [-n] #")
    list(h.sweep(88e6, 108e6, **k))
    h.sweep_to_file(88e6, 108e6, "s.csv", **k)
    for a in calls:
        assert (_opt(a, "-P"), _opt(a, "-W")) == ("patient", "w.txt") and "-n" in a
    with pytest.raises(HackRFValueError, match="fft_plan"):
        h.sweep(88e6, 108e6, fft_plan="quick")
    # 2021's usage text: -n is something else there
    monkeypatch.setattr(h, "_tool_help", lambda key: "[-n num_samples] # Number of samples")
    for name in k:
        with pytest.raises(HackRFDeviceError, match="2024.02.1"):
            h.sweep(88e6, 108e6, **{name: k[name]})
    assert len(calls) == 2


# ---- hrf -------------------------------------------------------------------
def test_hrf_options(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    seen = {}
    for name in ("capture", "transmit", "transmit_cw", "sweep"):
        monkeypatch.setattr(cli.HackRF, name,
                            lambda self, *a, _n=name, **k: seen.update({_n: k}))

    def hrf(*args):
        app = cli.HackRFCLI(list(args))
        app.main(app.getArgs())
    more = ["--ppm", "-2.5", "--explicit-tuning", "2.6G,2.5G,low", "--trigger",
            "--trigger-timeout", "0"]
    hrf("rx", "-f", "100M", "-n", "5", *more)
    hrf("tx", "-f", "100M", "x.iq", *more)
    hrf("tx", "-f", "100M", "--cw", "-d", "1", *more)
    for name in ("capture", "transmit", "transmit_cw"):
        k = seen[name]
        assert k["ppm"] == -2.5 and k["explicit_tuning"] == (2.6e9, 2.5e9, "low")
        assert k["trigger"] is True and k["trigger_timeout"] is None
    hrf("rx", "-f", "100M", "-n", "5", "--ppm", "3", "--ppm-native")
    assert seen["capture"]["ppm_native"] is True and "trigger" not in seen["capture"]
    with pytest.raises(HackRFValueError, match="--trigger"):
        hrf("rx", "-f", "100M", "-n", "5", "-o", "-", "--trigger")
    hrf("sweep", "--f-min", "88M", "--f-max", "108M", "--fft-plan", "estimate",
        "--wisdom", "w", "--pass-timestamps")
    k = seen["sweep"]
    assert (k["fft_plan"], k["wisdom_file"], k["pass_timestamps"]) == ("estimate", "w", True)
