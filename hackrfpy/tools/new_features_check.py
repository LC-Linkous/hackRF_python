#! /usr/bin/python3
"""new_features_check.py -- try hackrfpy's newer features on a real board.

Plug in the board (any antenna, or none) and run this from the hackrfpy/ folder:

    uv run python tools/new_features_check.py                    # 1 to 2 minutes

That part ONLY RECEIVES, with antenna power off: receiver start, WAV files, split
sweeps, ppm, explicit tuning, trigger timeout, Ctrl-C, clock and flash status.
Two more parts have to be asked for, and ask again before they start:

    ... --tx 433.92M        TRANSMITS, at the lowest gain, about 20 seconds in all.
                            Connect a DUMMY LOAD, not an antenna.
    ... --bias-tee          puts 3.3 V DC on the antenna connector. Connect a
                            VOLTMETER and nothing else; it asks for the readings.

    ... --trigger           EXPERIMENTAL: records on a real pulse at the trigger
                            input, from other equipment
    ... --trigger-from SERIAL   the same, with a second HackRF giving the pulse
                            (the first one needs --serial then). Wiring:
                            examples/triggered_capture.py. Both only receive.

    ... --carrier 162.55M   also measures the effect of ppm= on a steady carrier
                            you can receive (here a US weather station)

It never writes firmware. It does run `hackrf_biast -b 0 -R`, which switches
antenna power off and puts rules set with bias_tee_rules() back to normal.

LOCAL: nothing is uploaded. Writes diagnostics/<timestamp>/ and a .zip of it with
report.md, report.json, log.txt, the tools' own output and short recordings.
Serial numbers, user name, home folder and computer name are replaced
(--keep-ids turns that off). The recordings hold what was on the air at --freq.
Exit code 1 if a check failed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hackrfpy_diagnostics as D                                    # noqa: E402

import hackrfpy                                                     # noqa: E402
from hackrfpy import (HackRF, HackRFDeviceError, iq_to_wav, load_iq,  # noqa: E402
                      read_sigmf_meta, wav_info, wav_to_iq)
from hackrfpy import _txfeed                                        # noqa: E402

GAINS = D.GAINS
RATE = 2_000_000
BLOCK_SAMPLES = _txfeed.BLOCK // 2
TX_GAIN = 0
FAR_APART = [100e6, 433.92e6, 915e6]


class Session(D.Session):
    def _markdown(self):
        return super()._markdown().replace("# hackrfpy diagnostics",
                                           "# hackrfpy new features check", 1)

    def bundle(self):
        path = super().bundle()
        new = path.with_name(path.name.replace("diagnostics", "new_features"))
        path.replace(new)
        return new

    def child(self, code, *args):
        # our own Python code in another process, with the same board and tools
        head = ("import sys, time, threading, _thread\n"
                "from hackrfpy import HackRF\n"
                f"h = HackRF(tools_dir={self.args.tools_dir!r}, "
                f"serial={self.args.serial!r})\n")
        return subprocess.Popen([sys.executable, "-u", "-c", head + code, *args],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace")


def ours(argv, name):
    return name in os.path.basename(argv[0]) and "-h" not in argv


def option(argv, flag):
    return argv[argv.index(flag) + 1] if flag in argv else None


def level_db(iq):
    return round(float(10 * np.log10(np.mean(np.abs(iq) ** 2) + 1e-12)), 2)


def none_left(seconds=4.0):
    """hackrf programs still running after a moment; None if that can't be told."""
    end = time.monotonic() + seconds
    while True:
        now = D.system_hackrf_processes()
        if not now or time.monotonic() > end:
            return now
        time.sleep(0.2)


# ===========================================================================
# receive only
# ===========================================================================
def check_options(s, c):
    """What each installed tool says it can do. Explains most differences."""
    texts = {}
    for key, path in s.env["tools"].items():
        if not path or key in ("info", "cpldjtag"):
            continue
        r = subprocess.run([path, "-h"], capture_output=True, text=True,
                           errors="replace", timeout=20)
        texts[key] = r.stdout + r.stderr
    c.data["help"] = texts
    c.info(f"tools: {', '.join(k for k, v in s.env['tools'].items() if v)}")
    missing = [k for k, v in s.env["tools"].items() if not v]
    if missing:
        c.info(f"not installed: {', '.join(missing)}")
    for sub in ("info", "doctor", "detect"):
        r = subprocess.run([sys.executable, "-m", "hackrfpy.cli", sub, "--json"],
                           capture_output=True, text=True, errors="replace", timeout=60,
                           env=dict(os.environ, **({"HACKRFPY_TOOLS_DIR": s.args.tools_dir}
                                                   if s.args.tools_dir else {})))
        try:
            keys = sorted(json.loads(r.stdout))
            c.data[f"hrf_{sub}_json"] = keys
            c.ok(f"hrf {sub} --json is valid JSON")
        except ValueError:
            c.data[f"hrf_{sub}_json"] = {"stdout": r.stdout[-2000:], "stderr": r.stderr[-2000:]}
            c.fail(f"hrf {sub} --json did not print valid JSON")


def check_status(s, c):
    """Clock input, clock registers, flash status bits, antenna power reset."""
    good = []
    for name, tool, fn in (("clkin_detected", "clock", s.h.clkin_detected),
                           ("clock -a", "clock", lambda: s.h.clock("-a")[0]),
                           ("spiflash_status", "spiflash", s.h.spiflash_status),
                           ("operacake_list", "operacake", lambda: s.h.operacake_list()[0]),
                           ("bias_tee_reset", "biast", s.h.bias_tee_reset)):
        if not s.env["tools"].get(tool):
            c.info(f"{name}: hackrf_{tool} is not installed")
            continue
        try:
            got = fn()
            c.data[name] = got
            good.append(name)
            short = str(got).strip().splitlines()
            c.ok(f"{name}: {short[0][:90] if short else 'done'}")
            if name == "spiflash_status" and not got:
                c.fail("spiflash_status returned nothing: the tool's output was not "
                       "understood")
        except Exception as e:                                      # noqa: BLE001
            c.data[name] = f"{type(e).__name__}: {e}"
            c.warn(f"{name}: {type(e).__name__}: {str(e)[:200]}")
    s.confirm("Clock, flash, antenna power tools", "confirmed" if len(good) == 5 else "partly",
              ", ".join(good) or "none")


def check_receiver(s, c):
    """open_receiver(settle_secs=), start(), and antenna power explicitly off."""
    f = s.args.freq
    t0 = time.perf_counter()
    with s.h.open_receiver(f, RATE, buffer_stats=True, **GAINS) as rx:
        first = rx.read(1000)
        c.data["lazy_first_read_s"] = round(time.perf_counter() - t0, 3)
    c.expect(len(first) == 1000 and rx.settled_samples == 0,
             "without settle_secs nothing is dropped")
    t0 = time.perf_counter()
    with s.h.open_receiver(f, RATE, settle_secs=0.5, buffer_stats=True, **GAINS) as rx:
        rx.start()
        t1 = time.perf_counter()
        iq = rx.read(RATE // 2)
        t2 = time.perf_counter()
        dropped = rx.settled_samples
    c.data.update(start_s=round(t1 - t0, 3), read_half_second_s=round(t2 - t1, 3),
                  settled_samples=dropped, level_dbfs=level_db(iq),
                  stats=D.brief(rx.transfer_stats))
    good = c.expect(0.45 * RATE <= dropped <= 0.9 * RATE,
                    f"settle_secs=0.5 dropped {dropped / RATE:.2f} s of signal before the "
                    f"first read; start() took {t1 - t0:.2f} s")
    good &= c.expect(len(iq) == RATE // 2, "the read after it is complete")
    D.judge_overruns(c, "receiver", rx.transfer_stats)
    s.confirm("Receiver start and settling", "confirmed" if good else "NOT CONFIRMED",
              f"{dropped} samples dropped")


def check_filter(s, c):
    """The baseband filter is rounded down: 15 Msps -> 10 MHz, 11.25 allowed."""
    s.h.capture_array(s.args.freq, 15e6, 100_000, **GAINS)
    bw = s.h.last_params["baseband_bw"]
    sent = option(D.PROCS[-1].diag_argv, "-b")
    c.data.update(baseband_bw=bw, sent=sent)
    c.expect(bw == 10e6 and int(sent) == 10_000_000, f"15 Msps uses {bw / 1e6:g} MHz")


def check_wav(s, c):
    """WAV files, by hackrfpy and by hackrf_transfer -w."""
    f, t = s.args.freq, s.tmp
    n = RATE
    out = str(t / "ours.wav")
    s.h.capture(f, RATE, num_samples=n, out=out, buffer_stats=True, **GAINS)
    info = wav_info(out)
    c.data["ours"] = {**info, "stats": D.brief(s.h.last_transfer_stats),
                      "sidecar": read_sigmf_meta(out)}
    good = c.expect(info["samples"] == n and info["complete"], f"name.wav holds {n} samples")
    s.save_iq("ours.wav", Path(out).read_bytes(), limit=10_000_000)

    back = wav_to_iq(out, str(t / "back.iq"))
    again = iq_to_wav(back, str(t / "again.wav"), sample_rate=RATE)
    good &= c.expect(Path(again).read_bytes() == Path(out).read_bytes()
                     and np.array_equal(load_iq(back), load_iq(out)),
                     "converting to .iq and back changes nothing")
    files = s.h.capture(f, RATE, segment_secs=0.25, num_samples=RATE // 2 + 1000,
                        out=str(t / "seg.wav"), **GAINS)
    sizes = [wav_info(x)["samples"] for x in files]
    good &= c.expect(sizes == [RATE // 4, RATE // 4, 1000], f"segments hold {sizes} samples")
    left = [p.name for p in t.iterdir() if ".tmp." in p.name]
    good &= c.expect(not left, "no temporary files left", f"left behind: {left}")
    s.confirm("WAV recording", "confirmed" if good else "NOT CONFIRMED", f"{info}")

    # the tool chooses the folder: wherever we are
    here, natives = os.getcwd(), {}
    os.chdir(t)
    try:
        for how, k in (("num_samples", dict(num_samples=n)), ("duration", dict(duration=1.5))):
            s.h.capture(f, RATE, wav_native=True, buffer_stats=True, **k, **GAINS)
            name = s.h.last_params.get("out")
            if not name:
                c.fail(f"-w, {how}: the tool's file name was not found in its output")
                continue
            natives[how] = {"name": name, **wav_info(name),
                            "returncode": D.PROCS[-1].returncode,
                            "sidecar_time": read_sigmf_meta(name)["captures"][0]
                            ["core:datetime"], "local_time": time.strftime("%H:%M:%S %z")}
            with open(name, "rb") as fh:
                natives[how]["header"] = fh.read(44).hex()
            time.sleep(1.1)                     # its names are only good to a second
        handle = s.h.capture(f, RATE, wav_native=True, **GAINS)
        time.sleep(1.5)
        _, err, rc = handle.stop()
        found = re.search(rb"Receive wav file: (\S+\.wav)", err)
        if found:
            name = found[1].decode()
            natives["stopped"] = {"name": name, "returncode": rc, **wav_info(name)}
    finally:
        os.chdir(here)
    c.data["native"] = natives
    one = natives.get("num_samples", {})
    ok = c.expect(one.get("samples") == n and one.get("complete"),
                  f"-w with num_samples: {one.get('name')} is complete")
    c.expect(one.get("header", "x")[:88] == Path(out).read_bytes()[:44].hex(),
             "its header is the same as ours")
    for how in ("duration", "stopped"):
        x = natives.get(how, {})
        if x.get("complete"):
            c.ok(f"-w, {how}: header complete")
        else:
            c.info(f"-w, {how}: header NOT complete, exit status {x.get('returncode')}. "
                   "Expected on Windows with tools before 2026.01.1, not otherwise")
    s.confirm("WAV by the tool (-w)", "confirmed" if ok else "NOT CONFIRMED",
              "; ".join(f"{k}: complete={v.get('complete')}" for k, v in natives.items()))


def check_split_sweep(s, c):
    """monitor_frequencies over three far apart bands, with and without split_ranges."""
    speed, median = {}, {}
    for split in (False, True):
        t0 = time.perf_counter()
        rows = list(s.h.monitor_frequencies(FAR_APART, duration=4.0, split_ranges=split,
                                            **GAINS))
        secs = time.perf_counter() - t0
        speed[split] = round(len(rows) / secs, 2)
        median[split] = [None if not rows else
                         round(float(np.nanmedian([r.get(f, np.nan) for r in rows])), 1)
                         for f in FAR_APART]
        c.data["split" if split else "whole"] = {
            "updates": len(rows), "seconds": round(secs, 2), "per_second": speed[split],
            "median_db": dict(zip([f"{f / 1e6:g} MHz" for f in FAR_APART], median[split])),
            "argv": D.PROCS[-1].diag_argv[1:]}
    good = c.expect(speed[True] > 1.5 * speed[False] > 0,
                    f"{speed[False]:g} updates/s for the whole range, {speed[True]:g} split")
    if None not in (*median[False], *median[True]):
        diff = [round(a - b, 1) for a, b in zip(median[True], median[False])]
        c.data["difference_db"] = diff
        (c.ok if max(map(abs, diff)) < 3 else c.warn)(
            f"median readings differ by {diff} dB (split minus whole)")
    rows = list(s.h.sweep(88e6, 108e6, extra_ranges=[(430e6, 440e6)], num_sweeps=2, **GAINS))
    seen = [any(lo <= r["hz_low"] < hi for r in rows)
            for lo, hi in ((88e6, 108e6), (430e6, 450e6))]
    between = sum(130e6 < r["hz_low"] < 420e6 for r in rows)
    good &= c.expect(all(seen) and not between, f"extra_ranges: {len(rows)} rows, both bands, "
                                                "nothing between them")
    s.confirm("Split sweeps", "confirmed" if good else "NOT CONFIRMED",
              f"{speed[False]:g} -> {speed[True]:g} updates/s")


def check_tuning(s, c):
    """ppm both ways gives the same setting; explicit tuning receives the same band."""
    f = s.args.freq
    base = s.h.capture_array(f, RATE, RATE // 4, **GAINS)
    s.h.capture_array(f, RATE, 100_000, ppm=20, **GAINS)
    mine = D.PROCS[-1].diag_argv
    s.h.capture_array(f, RATE, 100_000, ppm=20, ppm_native=True, **GAINS)
    tool = D.PROCS[-1].diag_argv
    c.data.update(ppm_argv=mine[1:], ppm_native_argv=tool[1:])
    moved = None
    good = c.expect(int(option(mine, "-f")) == round(f * (1 - 20e-6))
                    or abs(int(option(mine, "-f")) - f * (1 - 20e-6)) <= 1,
                    f"ppm=20 tunes to {option(mine, '-f')} for {f:.0f}")
    good &= c.expect(option(tool, "-C") == "20" and int(option(tool, "-f")) == int(f),
                     "ppm_native=True leaves it to the tool (-C 20)")
    if f < 2.1e9:
        s.h.last_params = None
        iq = s.h.capture_array(f, RATE, RATE // 4,
                               explicit_tuning=(2.6e9, 2.6e9 - f, "low"), **GAINS)
        c.data["level_dbfs"] = {"default": level_db(base), "explicit": level_db(iq)}
        c.ok(f"explicit tuning ran: {level_db(iq)} dBFS against {level_db(base)} by default")
    if s.args.carrier:
        moved = _carrier(s, c)
        good &= moved is not False
    s.confirm("ppm and explicit tuning", "confirmed" if good else "NOT CONFIRMED",
              "settings compared" + (", carrier measured" if moved else
                                     "; effect on a real signal not measured (--carrier)"))


def _middle(iq, offset, f):
    """Mean frequency of the signal near `offset`, against it; dB over the noise."""
    n = len(iq)
    spec = np.fft.fft(iq)
    hz = np.fft.fftfreq(n, 1 / RATE) - offset
    power = np.abs(spec) ** 2
    noise = np.median(power[(np.abs(hz) > 120e3) & (np.abs(hz) < 180e3)])
    # as far as a 50 ppm crystal, the 30 tried here and some more can move it
    near = np.abs(hz) < 100e-6 * f + 2000
    k = int(np.argmax(np.where(near, power, 0)))
    db = 10 * np.log10(power[k] / noise)
    middle, half, kind = hz[k], 8e3, "carrier"
    narrow = power[np.abs(hz - middle) < half].sum() / power[np.abs(hz) < 75e3].sum()
    if narrow < 0.9:                        # spread out: a broadcast FM station?
        middle, half, kind = 0.0, 110e3, "FM station"
        db = 10 * np.log10(np.mean(power[np.abs(hz) < 75e3]) / noise)
    only = np.fft.ifft(np.where(np.abs(hz - middle) < half, spec, 0))
    # speech and music go both ways, so the mean frequency is the carrier's
    step = np.angle(only[1:] * only[:-1].conj() * np.exp(-2j * np.pi * offset / RATE))
    return round(float(step.mean() * RATE / (2 * np.pi)), 1), round(float(db), 1), kind


def _carrier(s, c):
    f, seen, strong = s.args.carrier, {}, {}
    for ppm in (0, 30, -30):
        # tuned 200 kHz beside it, away from the DC spike in the middle
        iq = s.h.capture_array(f - 200e3, RATE, RATE, ppm=ppm, **GAINS)[RATE // 5:]
        seen[ppm], strong[ppm], kind = _middle(iq, 200e3, f)
    moved, want = seen[30] - seen[-30], 60e-6 * f
    c.data["carrier"] = {"hz": f, "kind": kind, "peak_offset_hz": seen, "above_noise_db": strong,
                         "moved_hz": moved, "expected_hz": want,
                         "ppm_of_this_board": round(HackRF.ppm_error(f, f + seen[0]), 2)}
    if min(strong.values()) < 10:
        c.warn(f"no steady carrier or FM station at {f / 1e6:g} MHz ({strong} dB above the "
               "noise): ppm not measured")
        return None
    if kind == "carrier":
        c.info(f"this board looks {c.data['carrier']['ppm_of_this_board']} ppm off, if "
               f"{f / 1e6:g} MHz is exact")
    said = f"ppm +30 against -30 moved it by {moved:.0f} Hz, {want:.0f} expected"
    if kind != "carrier":       # music shifts the mean of a second a little
        good = abs(moved - want) < 0.5 * want
        (c.ok if good else c.warn)(f"{said} (an FM station, so roughly)")
        return good or None
    return c.expect(abs(moved - want) < max(1000.0, 0.15 * want), said)


def check_trigger(s, c):
    """Nothing is wired up, so it has to wait, say so, and give up on time."""
    armed, out = [], str(s.tmp / "trigger.iq")
    t0 = time.perf_counter()
    try:
        s.h.capture(s.args.freq, RATE, num_samples=RATE // 10, out=out, trigger=True,
                    trigger_timeout=4, on_armed=lambda: armed.append(time.perf_counter() - t0),
                    **GAINS)
        c.info("something triggered the board. With nothing connected, the input picks up "
               "noise; with a wire connected, this is fine")
        result = "triggered"
    except HackRFDeviceError as e:
        secs = time.perf_counter() - t0
        c.data["error"] = str(e)
        good = c.expect("no trigger" in str(e) and 3.9 < secs < 9,
                        f"gave up after {secs:.1f} s: {e}")
        result = "confirmed" if good else "NOT CONFIRMED"
        c.expect(not os.path.exists(out), "no empty recording left behind")
    c.data["armed_after_s"] = armed
    if result != "triggered":
        c.expect(len(armed) == 1, f"on_armed() called after {armed[0] if armed else 0:.1f} s",
                 f"on_armed() called {len(armed)} times")
    got = len(s.h.capture_array(s.args.freq, RATE, 100_000, **GAINS))
    c.expect(got == 100_000, "the board receives normally afterwards")
    s.confirm("Trigger timeout", result, f"armed after {armed}")


def check_trigger_pulse(s, c):
    """A real pulse starts the recording. With a second board, compare the two."""
    other, wait = s.args.trigger_from, 60
    out, out2 = str(s.tmp / "waiting.iq"), str(s.tmp / "starting.iq")
    times, failed, threads = {}, [], []
    k = dict(num_samples=RATE // 2, sigmf=False, **GAINS)
    t0 = time.perf_counter()

    def start_other():
        times["other_started_s"] = round(time.perf_counter() - t0, 3)
        try:
            HackRF(serial=other, tools_dir=s.args.tools_dir).capture(
                s.args.freq, RATE, out=out2, **k)
        except Exception as e:                                      # noqa: BLE001
            failed.append(f"{type(e).__name__}: {e}")

    def armed():
        times["armed_s"] = round(time.perf_counter() - t0, 3)
        if other:
            threads.append(threading.Thread(target=start_other, daemon=True))
            threads[0].start()
        else:
            print(f"    ARMED: give the pulse now ({wait} s)", flush=True)
    try:
        s.h.capture(s.args.freq, RATE, out=out, trigger=True, trigger_timeout=wait,
                    on_armed=armed, **k)
        error = None
    except HackRFDeviceError as e:
        error = str(e)
    times["finished_s"] = round(time.perf_counter() - t0, 3)
    for t in threads:
        t.join(20)
    c.data.update(times, error=error, other_board=failed, pulse="board" if other else "equipment")
    if error or failed:
        c.warn(f"not recorded: {error or ''} {' '.join(failed)}. Check the wiring and ground")
        s.confirm("Trigger on a pulse (experimental)", "NOT CONFIRMED", error or failed[0])
        return
    n = os.path.getsize(out) // 2
    good = c.expect(n == RATE // 2, f"recorded {n} samples; armed after {times.get('armed_s')} s, "
                                    f"done after {times['finished_s']} s")
    if "armed_s" not in times:
        good = False
        c.warn("it started before the board was reported as waiting. The input may be floating "
               "or already high, so this doesn't show that your pulse did it")
    elif other:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "examples"))
        from triggered_capture import offset
        lag, clear = offset(load_iq(out2), load_iq(out))
        c.data.update(lag_samples=lag, match=round(clear, 1))
        if clear > 10:
            (c.ok if abs(lag) <= 2 else c.warn)(f"the two recordings are {lag} samples apart")
        else:
            c.info("no common signal strong enough to compare the timing: try --freq with a "
                   "strong station")
    s.confirm("Trigger on a pulse (experimental)", "confirmed" if good else "NOT CONFIRMED",
              f"{n} samples, {times}")


def check_interrupt(s, c):
    """Ctrl-C during capture(duration=30), as Python sees it, in another process."""
    out = str(s.tmp / "interrupted.iq")
    p = s.child("threading.Timer(2.5, _thread.interrupt_main).start()\n"
                "t = time.monotonic()\n"
                "try:\n"
                f"    h.capture({s.args.freq}, {RATE}, duration=30, out=sys.argv[1])\n"
                "    print('FINISHED')\n"
                "except KeyboardInterrupt:\n"
                "    print('INTERRUPTED', round(time.monotonic() - t, 2))\n", out)
    _ended(s, c, p, "INTERRUPTED", "Ctrl-C while recording", 12)


def _ended(s, c, p, want, title, limit):
    try:
        said, err = p.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        p.kill()
        said, err = p.communicate()
        c.fail(f"still running after {limit} s")
    left = none_left()
    c.data.update(stdout=said[-2000:], stderr=err[-4000:], left_running=left)
    line = next((x for x in said.splitlines() if x.startswith(want)), None)
    good = c.expect(line is not None, f"stopped after {(line or ' ?').split()[-1]} s",
                    f"expected {want}, got: {(said + err).strip()[-300:]}")
    if left is not None:
        good &= c.expect(not left, "no hackrf program left running",
                         f"still running: {left}")
    s.confirm(title, "confirmed" if good else "NOT CONFIRMED", line or "")


def check_antenna_off(s, c):
    """Every receive and sweep command so far had to say -p 0."""
    argvs = [p.diag_argv for p in D.PROCS
             if ours(p.diag_argv, "hackrf_transfer") or ours(p.diag_argv, "hackrf_sweep")]
    wrong = [a[1:] for a in argvs if option(a, "-p") != "0"]
    c.data["wrong"] = wrong
    good = c.expect(argvs and not wrong, f"all {len(argvs)} commands switched antenna power off",
                    f"{len(wrong)} of {len(argvs)} commands did not send -p 0")
    s.confirm("Antenna power off by default", "confirmed" if good else "NOT CONFIRMED",
              f"{len(argvs)} commands")


# ===========================================================================
# --tx
# ===========================================================================
def _noise(n, seed=1):
    # quiet, but with every byte value that Windows pipes damage (10, 13, 26)
    a = np.random.default_rng(seed).normal(0, 12, 2 * n)
    return np.clip(np.rint(a), -40, 40).astype(np.int8)


def _sent(s, c, label, n):
    """Did the board play n samples? From its own counter, so the pipe is included."""
    st = s.h.last_transfer_stats or {}
    total = (st.get("totals") or {}).get("m0_bytes")
    c.data[label] = {**(D.brief(st) or {}), "samples_expected": n,
                     "samples_adjusted": st.get("samples_adjusted"),
                     "process": D.PROCS[-1].diag(),
                     "argv": D.PROCS[-1].diag_argv[1:]}
    if total is None:
        c.warn(f"{label}: the board's count is not available")
        return False
    # it also plays what fills up its last buffers
    good = c.expect(2 * n <= total <= 2 * n + 2_000_000,
                    f"{label}: the board played {total} bytes, at least {2 * n} expected",
                    f"{label}: the board played {total} bytes instead of {2 * n}")
    D.judge_overruns(c, label, st)
    return good


def check_tx_array(s, c):
    k, h = dict(txvga=TX_GAIN), s.h
    good = True
    # the last one ends exactly on a block, where the tool alone drops the end
    for label, n in (("array, 0.5 s", RATE // 2), ("array, whole blocks", 8 * BLOCK_SAMPLES)):
        h.transmit_array(s.args.tx, RATE, _noise(n), **k)
        good &= _sent(s, c, label, n)
    t0 = time.perf_counter()
    h.transmit_array(s.args.tx, RATE, _noise(5000), repeat=True, duration=2, **k)
    c.data["repeat_seconds"] = round(time.perf_counter() - t0, 2)
    good &= _sent(s, c, "array, repeated for 2 s", 2 * RATE)
    s.confirm("transmit_array", "confirmed" if good else "NOT CONFIRMED",
              f"{h.last_transfer_stats.get('samples_adjusted')} samples adjusted")

    if os.name == "nt":         # is the workaround needed with this tool?
        h.tx_text_workaround = False
        try:
            h.transmit_array(s.args.tx, RATE, _noise(RATE), **k)
            total = (h.last_transfer_stats["totals"] or {}).get("m0_bytes")
            # not counting the zeros that follow
            total = total and min(total, 2 * RATE)
        except HackRFDeviceError as e:
            total = f"{e}"
        finally:
            h.tx_text_workaround = True
        c.data["windows_without_workaround"] = total
        c.info(f"without the workaround for text mode the board played {total} of "
               f"{2 * RATE} bytes" + (
                   ". This hackrf_transfer doesn't need it: HackRF(tx_text_workaround=False)"
                   if total == 2 * RATE else ""))


def check_tx_stream(s, c):
    h, good, block = s.h, True, _noise(65536)
    for rate in (2e6, 8e6):
        def endless(b=block):
            while True:
                yield b
        t0 = time.perf_counter()
        h.transmit_stream(s.args.tx, rate, endless(), duration=2, txvga=TX_GAIN)
        label = f"stream, {rate / 1e6:g} Msps"
        good &= _sent(s, c, label, int(2 * rate))
        c.data[label]["seconds"] = round(time.perf_counter() - t0, 2)

    def pausing():
        yield _noise(RATE)
        # about 0.6 s longer than what is made in advance and held by the tool;
        # it gives up after a full second
        time.sleep(1.0)
        yield _noise(RATE // 2)
    h.transmit_stream(s.args.tx, RATE, pausing(), duration=4, buffer_secs=0.1, txvga=TX_GAIN)
    gaps = h.last_transfer_stats["overruns"]
    c.data["paused"] = D.brief(h.last_transfer_stats)
    if gaps is None:
        c.warn("a pause in the source: this tool can't count gaps")
    else:
        good &= c.expect(gaps > 0, f"a pause in the source was reported as {gaps} gap(s)",
                         "a pause in the source was not reported")

    def stopping():
        yield _noise(RATE)
        time.sleep(30)
    t0 = time.perf_counter()
    try:
        h.transmit_stream(s.args.tx, RATE, stopping(), duration=20, buffer_secs=0.1,
                          txvga=TX_GAIN)
        said = "no error"
    except HackRFDeviceError as e:
        said = str(e)
    secs = time.perf_counter() - t0
    c.data["stopped_source"] = {"seconds": round(secs, 2), "error": said}
    good &= c.expect(secs < 10 and "no samples" in said,
                     f"a source that stops ends the transmission after {secs:.1f} s: {said}")
    s.confirm("transmit_stream", "confirmed" if good else "NOT CONFIRMED", f"{gaps} gap(s) seen")


def check_tx_modes(s, c):
    path = s.tmp / "tx.iq"
    path.write_bytes(_noise(RATE // 2).tobytes())
    rows = {}
    for label, fn, secs in (
            ("file", lambda: s.h.transmit(s.args.tx, RATE, str(path), txvga=TX_GAIN), 0.5),
            ("file, repeated, max_duration=1.5",
             lambda: s.h.transmit(s.args.tx, RATE, str(path), txvga=TX_GAIN, repeat=True,
                                  max_duration=1.5), 1.5),
            ("constant wave, duration=1",
             lambda: s.h.transmit_cw(s.args.tx, RATE, amplitude=20, txvga=TX_GAIN,
                                     duration=1), 1.0)):
        t0 = time.perf_counter()
        fn()
        took = time.perf_counter() - t0
        rows[label] = {"seconds": round(took, 2), "process": D.PROCS[-1].diag()}
        c.expect(took < secs + 4, f"{label}: {took:.1f} s")
        if label == "file":
            total = ((s.h.last_transfer_stats or {}).get("totals") or {}).get("m0_bytes")
            rows[label]["played"] = total
            if total is not None and total < RATE:
                c.warn(f"{label}: this hackrf_transfer cuts off the end of a file: {total} of "
                       f"{RATE} bytes were sent, and hackrfpy says so")
    c.data["rows"] = rows


CW = ("h.set_mode('tx')\nprint('GO')\n{0}"
      "t = time.monotonic()\n"
      "try:\n"
      "    h.transmit_cw({1}, 2e6, amplitude=20, txvga=0, duration=20)\n"
      "    print('FINISHED')\n"
      "except KeyboardInterrupt:\n"
      "    print('INTERRUPTED', round(time.monotonic() - t, 2))\n")


def check_tx_interrupt(s, c):
    p = s.child(CW.format("threading.Timer(2, _thread.interrupt_main).start()\n", s.args.tx))
    _ended(s, c, p, "INTERRUPTED", "Ctrl-C while transmitting", 12)


def check_tx_killed(s, c):
    """Kill Python in the middle of a transmission. The transmitter must stop too."""
    p = s.child(CW.format("", s.args.tx))
    time.sleep(3)
    during = D.system_hackrf_processes()
    p.kill()
    t0 = time.monotonic()
    left = none_left(6)
    c.data.update(during=during, left_running=left, seconds=round(time.monotonic() - t0, 2))
    p.communicate()
    if during is None:
        return c.skip("can't list processes here")
    good = c.expect(during, "it was transmitting", "the transmission had not started")
    good = good and c.expect(not left, f"it stopped {c.data['seconds']} s after Python was killed",
                             f"STILL TRANSMITTING: {left}. Unplug the board")
    s.confirm("Killed Python stops the transmitter", "confirmed" if good else "NOT CONFIRMED",
              f"{c.data['seconds']} s")


# ===========================================================================
# --bias-tee
# ===========================================================================
def _volts(c, label, high):
    while True:
        said = input(f"    {label}. Volts on the meter (Enter = don't know): ").strip()
        try:
            v = float(re.sub(r"[vV\s]", "", said.replace(",", "."))) if said else None
            break
        except ValueError:
            print("    a number, please, such as 3.3")
    c.data[label] = v
    if v is None:
        c.info(f"{label}: not measured")
        return True
    good = 2.5 < v < 3.8 if high else abs(v) < 0.5
    return c.expect(good, f"{label}: {v:g} V", f"{label}: {v:g} V, expected "
                                               f"{'about 3.3' if high else 'about 0'}")


def _receiving(s, bias_tee, ask):
    """Receive in the background, as a meter needs a while, and ask meanwhile."""
    stop = threading.Event()
    with s.h.open_receiver(s.args.freq, RATE, bias_tee=bias_tee, **GAINS) as rx:
        rx.read(1000)

        def go():
            while not stop.is_set():
                rx.read(50_000)
        t = threading.Thread(target=go, daemon=True)
        t.start()
        try:
            return ask()
        finally:
            stop.set()
            t.join(5)


def check_bias_tee(s, c):
    h, good = s.h, True
    try:
        good &= _volts(c, "1. Nothing running", False)
        good &= _receiving(s, True, lambda: _volts(c, "2. Receiving with bias_tee=True", True))
        good &= _volts(c, "3. Receiver closed", False)
        good &= _receiving(s, False, lambda: _volts(c, "4. Receiving without bias_tee", False))
        if s.env["tools"].get("biast"):
            h.bias_tee_power(True)
            # the firmware versions differ here, so this one is not judged
            said = input("    5. After bias_tee_power(True). Volts: ").strip()
            c.data["5. bias_tee_power(True)"] = said
            c.info(f"5. after bias_tee_power(True): {said or 'not measured'}")
            h.bias_tee_power(False)
            good &= _volts(c, "6. After bias_tee_power(False)", False)
    finally:
        if s.env["tools"].get("biast"):
            h.bias_tee_reset()
        else:
            h.info()                    # opening and closing the board does it too
    s.confirm("Antenna power", "confirmed" if good else "NOT CONFIRMED", "voltmeter readings")


def agreed(what, word):
    print(f"\n{what}")
    try:
        return input(f"Type {word!r} to go on, anything else to leave this part out: "
                     ).strip().lower() == word
    except EOFError:
        return False


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Receives only, unless --tx or --bias-tee is given.")
    freq = hackrfpy.parse_freq
    p.add_argument("--freq", type=freq, default=100e6,
                   help="receive frequency, e.g. 98.1M (default 100M)")
    p.add_argument("--tx", type=freq, metavar="FREQ",
                   help="also TRANSMIT at this frequency; needs a DUMMY LOAD")
    p.add_argument("--bias-tee", action="store_true",
                   help="also put 3.3 V DC on the antenna connector; needs a voltmeter")
    p.add_argument("--trigger", action="store_true",
                   help="also record on a pulse from other equipment at the trigger input "
                        "(experimental)")
    p.add_argument("--trigger-from", metavar="SERIAL",
                   help="the same, with this second HackRF giving the pulse (experimental)")
    p.add_argument("--carrier", type=freq, metavar="FREQ",
                   help="also measure ppm= on a steady carrier (162.55M) or a strong "
                        "FM station")
    p.add_argument("--no-iq", action="store_true", help="leave recordings out")
    p.add_argument("--keep-ids", action="store_true", help="do not redact serial, user, host")
    p.add_argument("--note", default="", help="anything I should know")
    p.add_argument("--limit", type=float, default=90,
                   help="seconds before a check counts as hung (default 90)")
    p.add_argument("--serial", help="which board, if several")
    p.add_argument("--tools-dir", help="folder with hackrf_transfer, if not on PATH")
    p.add_argument("--out", default="diagnostics")
    args = p.parse_args()
    args.out = os.path.abspath(args.out)            # one check changes the folder
    args.tools_dir = args.tools_dir and os.path.abspath(args.tools_dir)
    args.note = args.note or "new features check"

    s = Session(args)
    print(f"hackrfpy new features check (nothing is uploaded) -> {s.dir}")
    try:
        s.run(D.check_environment, "environment", "Computer, tools and board",
              needs_board=False)
        s.run(check_options, "options", "What the tools support")
        s.run(check_receiver, "receiver", "Receiver start and settling")
        s.run(check_filter, "filter", "Baseband filter")
        s.run(check_wav, "wav", "WAV recordings")
        s.run(check_split_sweep, "split_sweep", "Split sweeps")
        s.run(check_tuning, "tuning", "ppm and explicit tuning")
        s.run(check_trigger, "trigger", "Trigger without a trigger")
        s.run(check_interrupt, "interrupt", "Ctrl-C while recording")
        s.run(check_antenna_off, "antenna_off", "Antenna power off by default")
        s.run(check_status, "status", "Clock, flash and antenna power tools")
        if (args.trigger or args.trigger_from) and s.env.get("ready") and agreed(
                "NEXT: RECORDING ON A TRIGGER PULSE (experimental).\nConnect the pulse to the "
                "trigger input, and ground to ground. 3.3 V at most.", "wired"):
            s.run(check_trigger_pulse, "trigger_pulse", "Trigger on a pulse (experimental)",
                  scale=2)
        if args.tx and s.env.get("ready") and agreed(
                f"NEXT: TRANSMITTING at {args.tx / 1e6:g} MHz, gain {TX_GAIN} dB, amplifier "
                "off, about 20 s.\nAntenna OFF, DUMMY LOAD on the antenna connector.",
                "dummy load"):
            s.h.set_mode("tx")
            try:
                s.run(check_tx_modes, "tx_modes", "Transmit a file and a tone")
                s.run(check_tx_array, "tx_array", "transmit_array")
                s.run(check_tx_stream, "tx_stream", "transmit_stream")
                s.run(check_tx_interrupt, "tx_interrupt", "Ctrl-C while transmitting")
                s.run(check_tx_killed, "tx_killed", "Python killed while transmitting")
            finally:
                s.h.set_mode("rx")
        if args.bias_tee and s.env.get("ready") and agreed(
                "NEXT: 3.3 V DC ON THE ANTENNA CONNECTOR.\nDisconnect everything from it, then "
                "connect a voltmeter (center pin and shell).", "voltmeter"):
            s.run(check_bias_tee, "bias_tee", "Antenna power, measured", scale=10)
        s.run(D.check_leftovers, "leftovers", "Processes left behind", needs_board=False)
    except KeyboardInterrupt:
        print("\nstopped early; keeping what was collected")
        for proc in D.PROCS:
            if proc.poll() is None:
                proc.kill()
    s.write()
    if s.verify:
        print("\nWere the features confirmed?")
        for v in s.verify:
            print(f"  {v['item']:36s} {v['result']:16s} {s.red(v['evidence'])[:90]}")
    print(f"\nReport: {s.dir / 'report.md'}\nSend:   {s.bundle()}")
    return 1 if any(c.status == "FAIL" for c in s.checks) else 0


if __name__ == "__main__":
    sys.exit(main())
