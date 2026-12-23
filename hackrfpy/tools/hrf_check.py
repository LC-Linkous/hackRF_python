#! /usr/bin/python3
"""hrf_check.py -- run every hrf command on a real board and check the results.

Plug in the board (any antenna, or none) and run this from the hackrfpy/ folder:

    uv run python tools/hrf_check.py                     # about a minute
    uv run python tools/hrf_check.py --reset             # also reboot the board
    uv run python tools/hrf_check.py --freq 98.1M --rate 8
    uv run python tools/hrf_check.py --only rx,stdout    # repeat some checks

NEVER TRANSMITS, NEVER WRITES FIRMWARE OR SETTINGS. Transmit commands are only
ever run with --print-cmd. The flash-write refusals are tested with an image
file that doesn't exist, so there would be nothing to write even if a check
failed. The flash is read, and with --reset the board is rebooted.

hrf runs as a separate process, as it does from a terminal. Your saved rx/tx
mode isn't touched: the runs get a settings folder of their own.

LOCAL: nothing is uploaded. It writes diagnostics/hrf_<timestamp>/ and a .zip:

    report.md      one line per check, then every command that didn't pass
    report.json    every command: arguments, exit code, time, output

Serial numbers, your user name, home folder and computer name are replaced
(--keep-ids turns that off). Recordings and the firmware copy are deleted.

Exit code: 0 all passed, 1 something failed, 2 no usable board.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hackrfpy_diagnostics import (  # noqa: E402
    Check,
    Redactor,
    system_hackrf_processes,
)

import hackrfpy  # noqa: E402
from hackrfpy import read_sigmf_meta  # noqa: E402

WINDOWS = os.name == "nt"
# What a terminal's Ctrl-C does to hrf, made sendable to one process: Windows
# can only signal a process group with Ctrl-Break, so turn that into the same
# KeyboardInterrupt. Everything after that is hrf's own code.
LAUNCH = ("import signal, sys\n"
          "if hasattr(signal, 'SIGBREAK'):\n"
          "    signal.signal(signal.SIGBREAK, signal.default_int_handler)\n"
          "sys.argv[0] = 'hrf'\n"
          "from hackrfpy.cli import main\n"
          "main()\n")
COMMANDS = ["info", "detect", "doctor", "mode", "rx", "tx", "sweep", "monitor",
            "scan", "clock", "operacake", "debug", "spiflash", "cpldjtag", "presets"]

CHECK_IDS = ["basics", "dry_runs", "refusals", "board", "clock", "operacake", "debug",
             "flash", "reset", "rx", "open_ended", "stdout", "scan", "sweep", "after"]


class Result:
    def __init__(self, args, rc, out, err, seconds, note=""):
        self.args, self.rc, self.raw, self.seconds, self.note = args, rc, out, seconds, note
        self.out = out.decode(errors="replace").replace("\r\n", "\n")
        self.err = err.decode(errors="replace").replace("\r\n", "\n")

    def last(self):
        lines = [x for x in (self.err + "\n" + self.out).splitlines() if x.strip()]
        return lines[-1].strip()[:200] if lines else "no output"


class Runner:
    def __init__(self, args, work):
        self.work, self.limit, self.log, self.live = work, args.limit, [], None
        self.tools_dir = args.tools_dir
        self.env = {**os.environ, "XDG_CONFIG_HOME": str(work / "config")}
        if args.tools_dir:
            self.env["HACKRFPY_TOOLS_DIR"] = os.path.abspath(args.tools_dir)

    def popen(self, args, **k):
        flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {}
        self.live = subprocess.Popen([sys.executable, "-c", LAUNCH, *args],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=self.env,
                                     cwd=str(self.work), **flags, **k)
        return self.live

    @staticmethod
    def interrupt(p):
        p.send_signal(signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGINT)

    def __call__(self, *args, limit=None):
        """Run hrf to the end; ask it to stop, then kill it, if it hangs."""
        args, t0, note = [str(a) for a in args], time.monotonic(), ""
        p = self.popen(args)
        try:
            out, err = p.communicate(timeout=limit or self.limit)
        except subprocess.TimeoutExpired:
            note = "hung"
            out, err = self.finish(p)
        return self.keep(Result(args, p.returncode, out, err, time.monotonic() - t0, note))

    def finish(self, p, limit=20):
        self.interrupt(p)
        try:
            return p.communicate(timeout=limit)
        except subprocess.TimeoutExpired:
            p.kill()
            return p.communicate()

    def stop_live(self):
        """After our own Ctrl-C: don't leave an hrf (and its receiver) behind."""
        p = self.live
        if p is not None and p.poll() is None:
            self.interrupt(p)
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()

    def keep(self, r):
        self.log.append(r)
        return r


class Session:
    def __init__(self, args, work):
        self.args, self.work = args, work
        self.hrf = Runner(args, work)
        self.redact = Redactor(not args.keep_ids)
        self.checks, self.serial, self.board = [], None, False
        self.f, self.rate = f"{args.freq:.0f}", f"{args.rate * 1e6:.0f}"

    def run(self, fn, cid, title, needs_board=True):
        if self.args.only and cid not in self.args.only and cid != "board":
            return
        c = Check(cid, title)
        c.runs = []
        self.checks.append(c)
        first = len(self.hrf.log)
        if needs_board and not self.board:
            c.skip("no usable board")
        else:
            try:
                fn(self, c)
            except KeyboardInterrupt:
                c.skip("stopped early")
                c.runs = self.hrf.log[first:]
                raise
            except Exception as e:                         # noqa: BLE001
                c.fail(f"the check itself broke: {type(e).__name__}: {e}")
        c.runs = self.hrf.log[first:]
        print(self.redact(f"[{c.status:4s}] {title}"))
        for n in c.notes:
            if n.startswith(("WARN", "FAIL")):
                print(self.redact(f"         {n}"))

    def good(self, c, r, what, want=0):
        """The command ended with the exit code it should have."""
        name = "hrf " + " ".join(r.args)
        if r.note:
            return c.expect(False, what, f"`{name}` {r.note} after {r.seconds:.0f} s")
        return c.expect(r.rc == want, what,
                        f"`{name}` exited {r.rc}, expected {want}: {r.last()}")


# ===========================================================================
# without the board
# ===========================================================================
def check_basics(s, c):
    r = s.hrf("--version")
    if s.good(c, r, "hrf --version"):
        c.expect(r.out.split()[-1:] == [hackrfpy.__version__], f"version {hackrfpy.__version__}",
                 f"hrf says {r.out.strip()!r}, the package is {hackrfpy.__version__}")
    exe = shutil.which("hrf", path=os.path.dirname(sys.executable)) or shutil.which("hrf")
    if exe is None:
        c.warn("the `hrf` command isn't installed here; only its code was tested")
    else:
        p = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=60)
        c.expect(p.returncode == 0 and hackrfpy.__version__ in p.stdout,
                 "the installed hrf command starts",
                 f"{exe} --version: exit {p.returncode}, {p.stdout.strip() or p.stderr.strip()}")
    for name in COMMANDS:
        r = s.hrf(name, "-h")
        c.expect(r.rc == 0 and "usage: hrf " + name in r.out, f"{name} -h",
                 f"`hrf {name} -h` exited {r.rc} without hrf's own help")
    c.expect("ads-b" in s.hrf("presets").out, "presets lists the bands")
    modes = [s.hrf("mode").out.split(), s.hrf("mode", "tx").rc,
             s.hrf("mode").out.split(), s.hrf("mode", "rx").rc, s.hrf("mode").out.split()]
    c.expect(modes == [["rx"], 0, ["tx"], 0, ["rx"]], "mode is remembered between runs",
             f"mode went wrong: {modes}")


def check_dry_runs(s, c):
    def built(*args, want, mode="rx"):
        s.hrf("mode", mode)
        r = s.hrf(*args, "--print-cmd") if args[0] not in ("clock", "operacake", "debug") \
            else s.hrf(args[0], "--print-cmd", *args[1:])
        if s.good(c, r, " ".join(args)):
            c.expect(want in " " + " ".join(r.out.split()) + " ", want.strip(),
                     f"`hrf {' '.join(args)}` built {r.out.strip()!r}, expected {want.strip()!r}")
        s.hrf("mode", "rx")

    built("rx", "-f", "100M", "-n", "1000", "--strict", want=" -n 1000 -B ")
    built("rx", "-f", "100M", "-o", "-", want=" -r - ")
    built("sweep", "--f-min", "88M", "--f-max", "108M", want=" -f 88:108 ")
    built("clock", "--serial=abc", "-a", want=" -d abc -a ")
    built("operacake", want=" -l ")
    built("debug", "--serial", "abc", "--si5351c", "-n", "0", "-r",
          want=" -d abc --si5351c -n 0 -r ")
    built("spiflash", "read", "x.bin", "-l", "256", want=" -r x.bin -l 256 ")
    built("spiflash", "reset", want=" -R ")
    built("spiflash", "write", "x.bin", want=" -w x.bin ")
    built("cpldjtag", "x.xsvf", "--serial", "abc", want=" -d abc -x x.xsvf ")
    # transmit: the command is printed and never run
    built("tx", "--cw", "-f", "433.92M", "-s", "2M", "-d", "1", want=" -c ", mode="tx")


def check_refusals(s, c):
    missing = "no_such_image.bin"          # nothing to write, whatever happens
    for args, text in [
            (["spiflash", "write", missing], "BRICK"),
            (["spiflash", "write", missing, "--confirm"], "missing or empty"),
            (["cpldjtag", missing], "brick"),
            (["cpldjtag", missing, "--confirm"], "missing or empty"),
            (["rx"], "needs a frequency"),
            (["rx", "-f", "60G", "-n", "1000"], ""),
            (["rx", "-f", "100M", "-o", "-", "--segment", "1"], "--segment")]:
        r = s.hrf(*args)
        if s.good(c, r, "refuses: " + " ".join(args), want=2):
            c.expect(text in r.err, "says why",
                     f"`hrf {' '.join(args)}` was refused for another reason: {r.last()}")


# ===========================================================================
# the board
# ===========================================================================
def check_board(s, c):
    r = s.hrf("detect")
    s.board = r.rc == 0
    serials = re.findall(r"\b[0-9a-f]{16,}\b", r.out + s.hrf("info", "--raw").out)
    s.redact.add_serials(serials)
    if not s.good(c, r, "hrf detect finds a usable board"):
        return
    found = sorted(set(serials))
    s.serial = s.args.serial or (found[0] if len(found) == 1 else None)
    if len(found) > 1 and not s.args.serial:
        s.board = False
        c.fail(f"{len(found)} boards are connected; pass --serial to choose one")
        return
    s.good(c, s.hrf("info"), "hrf info")
    s.good(c, s.hrf("doctor"), "hrf doctor reports no problems")


def check_clock(s, c):
    r = s.hrf("clock", *s.pick, "-a")
    if s.good(c, r, "hrf clock -a"):
        c.expect(bool(r.out.strip()), "prints the clock settings", "hrf clock -a printed nothing")
    if s.serial:
        same = s.hrf("clock", f"--serial={s.serial}", "-a")
        if s.good(c, same, "--serial=... selects the board"):
            c.expect(same.out == r.out, "same settings either way",
                     "clock settings differ when the board is chosen by serial")
    r = s.hrf("clock", *s.pick, "-i")
    if s.good(c, r, "hrf clock -i"):
        c.info(r.last())
    if s.hrf.tools_dir:
        r = s.hrf(f"--tools-dir={os.path.abspath(s.hrf.tools_dir)}", "clock", *s.pick, "-a")
        s.good(c, r, "--tools-dir=... before the command")


def check_operacake(s, c):
    r = s.hrf("operacake", *s.pick)
    if r.rc == 0 and "Opera Cakes found: None" not in " ".join(r.out.split()):
        c.info(" ".join(r.out.split())[:200])
    elif r.rc == 0:
        c.info("no Opera Cake attached; listing them works")
    else:
        s.good(c, r, "hrf operacake")


def check_debug(s, c):
    r = s.hrf("debug", *s.pick, "--si5351c", "-n", "0", "-r")
    if s.good(c, r, "reads an Si5351C register"):
        c.expect("0x" in r.out, r.last(), f"no register value in: {r.last()}")


def check_flash(s, c):
    whole, part = s.work / "flash.bin", s.work / "part.bin"
    r = s.hrf("spiflash", "read", *s.pick, whole, limit=max(120, s.args.limit))
    if not s.good(c, r, "reads the firmware flash"):
        return
    data = whole.read_bytes() if whole.is_file() else b""
    if not c.expect(len(data) > 65536 and len(set(data)) > 2,
                    f"{len(data)} bytes in {r.seconds:.1f} s, sha256 "
                    f"{hashlib.sha256(data).hexdigest()[:16]}",
                    f"the flash copy is {len(data)} bytes and looks empty"):
        return
    extra = ["--tools-dir", os.path.abspath(s.hrf.tools_dir)] if s.hrf.tools_dir else []
    r = s.hrf("spiflash", "read", *s.pick, part, "-l", "4096", *extra)
    if s.good(c, r, "reads part of it"):
        c.expect(part.read_bytes() == data[:4096], "the part matches the whole",
                 "a 4096-byte read doesn't match the start of the full read")


def check_reset(s, c):
    if not s.args.reset:
        c.skip("not asked for; --reset reboots the board and waits for it")
        return
    if not s.good(c, s.hrf("spiflash", "reset", *s.pick), "hrf spiflash reset"):
        return
    t0 = time.monotonic()
    time.sleep(1)
    while time.monotonic() - t0 < 30:
        if s.hrf("detect").rc == 0:
            c.ok(f"the board came back after {time.monotonic() - t0:.1f} s")
            return
        time.sleep(1)
    s.board = False
    c.fail("the board didn't come back within 30 s; press its RESET button")


# ===========================================================================
# receiving
# ===========================================================================
def _loss(c, r):
    m = re.search(r"overruns: (\w+)", r.err)
    if m is None:
        c.fail(f"no overrun count printed: {r.last()}")
    elif m.group(1) == "unknown":
        c.info("overrun count unknown: these hackrf-tools don't report it")
    elif m.group(1) != "0":
        c.warn(f"{m.group(1)} overrun(s): this computer lost samples at this rate")


def check_rx(s, c):
    n, out = 1_000_000, s.work / "a.iq"
    r = s.hrf("rx", *s.pick, "-f", s.f, "-s", s.rate, "-n", n, "-o", out, "--buffer-stats",
              "--meta", "core:description=hrf check", "--meta", "run=7")
    if s.good(c, r, "records to a file"):
        c.expect(out.stat().st_size == 2 * n, f"exactly {n} samples",
                 f"the file holds {out.stat().st_size / 2:.0f} samples, not {n}")
        _loss(c, r)
        g = read_sigmf_meta(str(out))["global"]
        c.expect(g.get("core:description") == "hrf check" and g.get("run") == 7,
                 "--meta fields are in the sidecar")
        c.expect(g.get("hackrfpy:sha256") == hashlib.sha256(out.read_bytes()).hexdigest(),
                 "the sidecar sha256 matches the file")
        c.expect(bool(g.get("hackrf:serial")) or s.serial is None,
                 "the sidecar names the board")
    r = s.hrf("rx", *s.pick, "-f", s.f, "-s", s.rate, "-n", n, "-o", s.work / "b.iq",
              "--strict", "--no-hash")
    if r.rc == 4 and "overrun" in r.err:
        c.warn("--strict failed the capture for overruns, as it should; try a lower --rate")
    elif s.good(c, r, "--strict"):
        g = read_sigmf_meta(str(s.work / "b.iq"))["global"]
        c.expect("hackrfpy:sha256" not in g, "--no-hash leaves the sha256 out")
    r = s.hrf("rx", *s.pick, "-f", s.f, "-s", s.rate, "-d", "2", "-o", s.work / "d.iq")
    if s.good(c, r, "-d 2"):
        got = (s.work / "d.iq").stat().st_size / 2 / float(s.rate)
        c.expect(0.2 < got < 3, f"-d 2 recorded {got:.2f} s",
                 f"-d 2 recorded {got:.2f} s of samples")


def check_open_ended(s, c):
    out, args = s.work / "open.iq", ["rx", *s.pick, "-f", s.f, "-s", s.rate, "-o"]
    args = [str(a) for a in (*args, out, "--buffer-stats")]
    t0, p = time.monotonic(), s.hrf.popen(args)
    while time.monotonic() - t0 < 20 and p.poll() is None:
        if out.is_file() and out.stat().st_size > 0:
            break
        time.sleep(0.1)
    time.sleep(2)
    early = p.poll()
    o, e = s.hrf.finish(p) if early is None else p.communicate()
    r = s.hrf.keep(Result(args, p.returncode, o, e, time.monotonic() - t0))
    if not c.expect(early is None, "keeps recording without -n or -d",
                    f"stopped by itself with exit code {early}: {r.last()}"):
        return
    if s.good(c, r, "Ctrl-C ends it cleanly"):
        got = out.stat().st_size // 2
        c.expect(got > 0 and "stopped:" in r.err, f"{got} samples kept",
                 f"nothing was kept: {r.last()}")
        c.expect((s.work / "open.sigmf-meta").is_file(), "the sidecar was written")
        _loss(c, r)


def check_stdout(s, c):
    # gain high enough that the noise alone holds 0x0A bytes for the newline check
    n = 1_000_000
    r = s.hrf("rx", *s.pick, "-f", s.f, "-s", s.rate, "-l", "32", "-g", "40", "-n", n,
              "-o", "-", "--buffer-stats")
    if s.good(c, r, "rx -o - writes samples to stdout"):
        c.expect(len(r.raw) == 2 * n, f"exactly {2 * n} bytes",
                 f"{len(r.raw)} bytes arrived, expected {2 * n}")
        lf, crlf = r.raw.count(b"\n"), r.raw.count(b"\r\n")
        c.expect(not (lf >= 32 and lf == crlf), f"no newline damage ({lf} LF, {crlf} CRLF)",
                 f"every one of the {lf} LF bytes follows a CR: the newline repair didn't work")
        if lf < 32:
            c.info("too few 0x0A bytes to judge the newline repair; try another --freq")
    # the reader leaves early, as `| head -c 1000` does
    args = [str(a) for a in ("rx", *s.pick, "-f", s.f, "-s", s.rate, "-n", 40_000_000,
                             "-o", "-", "--strict")]
    t0, p, err = time.monotonic(), s.hrf.popen(args), []
    reader = threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)
    reader.start()
    got = p.stdout.read(1000)
    p.stdout.close()
    note = ""
    try:
        p.wait(timeout=30)
    except subprocess.TimeoutExpired:
        note = "didn't stop when its reader left,"
        s.hrf.interrupt(p)
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
    reader.join(timeout=10)
    r = s.hrf.keep(Result(args, p.returncode, b"", b"".join(err), time.monotonic() - t0, note))
    c.expect(len(got) == 1000, "samples arrive before the reader leaves",
             f"only {len(got)} bytes arrived: {r.last()}")
    if r.rc == 4 and re.search(r"overruns: [1-9]", r.err):
        c.warn("closing the pipe worked, but samples were lost before that")
    elif s.good(c, r, "a reader that leaves early is not an error"):
        c.expect("reader closed the pipe" in r.err, "and hrf says so",
                 f"hrf didn't mention the closed pipe: {r.last()}")


def check_scan(s, c):
    r = s.hrf("scan", *s.pick, s.f, "433.92M", "-s", s.rate, "-n", 200_000,
              "--bw", "1.75M", "--buffer-stats")
    if s.good(c, r, "hrf scan"):
        c.expect(len(re.findall(r"MHz\s+-?\d+\.\d dBFS", r.out)) == 2, "a power for each frequency",
                 f"expected two power readings, got: {r.out.strip()!r}")


def check_sweep(s, c):
    def rows(text):
        return [x for x in text.splitlines() if x.count(",") >= 6]
    r = s.hrf("sweep", *s.pick, "--f-min", "88M", "--f-max", "108M", "-1")
    if s.good(c, r, "one sweep to stdout"):
        c.expect(len(rows(r.out)) >= 4, f"{len(rows(r.out))} rows",
                 f"only {len(rows(r.out))} rows for 88-108 MHz")
    out = s.work / "sweep.csv"
    r = s.hrf("sweep", *s.pick, "--f-min", "88M", "--f-max", "108M", "-N", "2", "-o", out)
    if s.good(c, r, "two sweeps to a file"):
        k = len(rows(out.read_text(errors="replace"))) if out.is_file() else 0
        c.expect(k > 4, f"{k} rows in the file", f"only {k} rows in the file")
    out = s.work / "sweep.bin"
    r = s.hrf("sweep", *s.pick, "--f-min", "88M", "--f-max", "108M", "-1", "-B", "-o", out)
    if s.good(c, r, "binary sweep to a file"):
        c.expect(out.is_file() and out.stat().st_size > 0, "the binary file has data")
    r = s.hrf("monitor", *s.pick, s.f, "-d", "3")
    if s.good(c, r, "hrf monitor for 3 s"):
        c.expect(bool(re.search(r"MHz\s+-?\d+\.\d dB", r.out)), "prints power readings",
                 f"no power reading: {r.last()}")


def check_after(s, c):
    time.sleep(0.5)
    left = system_hackrf_processes()
    if left is None:
        c.info("couldn't list processes")
    else:
        c.expect(not left, "no hackrf_* process left running", f"still running: {left}")
    if s.board:
        s.good(c, s.hrf("detect"), "the board still answers")


# ===========================================================================
# report
# ===========================================================================
def write_report(s, folder):
    folder.mkdir(parents=True)
    tools = re.search(r"hackrf_info version: (.+)", "\n".join(r.out for r in s.hrf.log))
    fw = re.search(r"Firmware Version: (.+)", "\n".join(r.out for r in s.hrf.log))
    env = {"hackrfpy": hackrfpy.__version__, "python": platform.python_version(),
           "os": platform.platform(), "hackrf_tools": tools and tools.group(1).strip(),
           "firmware": fw and fw.group(1).strip(), "freq_hz": s.args.freq,
           "rate_msps": s.args.rate, "note": s.args.note,
           "when": dt.datetime.now().astimezone().isoformat(timespec="seconds")}

    def runs(c):
        return [{"command": "hrf " + " ".join(r.args), "exit": r.rc, "seconds": round(r.seconds, 2),
                 "note": r.note, "stdout_bytes": len(r.raw), "stderr": r.err[-4000:],
                 "stdout": r.out[:4000] if len(r.raw) < 200_000 else "(samples)"} for r in c.runs]
    checks = [{"id": c.id, "title": c.title, "status": c.status, "notes": c.notes,
               "runs": runs(c)} for c in s.checks]
    md = ["# hrf check", ""] + [f"- {k}: {v}" for k, v in env.items() if v] + [
        "", "| Check | Result | Notes |", "|---|---|---|"]
    md += [f"| {c['title']} | {c['status']} | "
           + "; ".join(n.replace("|", "\\|").replace("\n", " ") for n in c["notes"]) + " |"
           for c in checks]
    for c in checks:
        if c["status"] in ("WARN", "FAIL"):
            md += ["", f"## {c['title']}"]
            for r in c["runs"]:
                md += ["", f"`{r['command']}` exit {r['exit']}, {r['seconds']} s {r['note']}",
                       "```", (r["stderr"][-1500:] or r["stdout"][:1500]).strip(), "```"]

    def scrub(x):
        # by value, not on the JSON text: escaped backslashes would hide paths
        if isinstance(x, str):
            return s.redact(x)
        if isinstance(x, dict):
            return {k: scrub(v) for k, v in x.items()}
        return [scrub(v) for v in x] if isinstance(x, list) else x
    (folder / "report.md").write_text(s.redact("\n".join(md)) + "\n", encoding="utf-8")
    (folder / "report.json").write_text(
        json.dumps(scrub({"schema": "hackrfpy.hrf_check/1", "environment": env,
                          "checks": checks}), indent=1), encoding="utf-8")
    z = folder.with_suffix(".zip")
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as f:
        for name in ("report.md", "report.json"):
            f.write(folder / name, f"{folder.name}/{name}")
    return z


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--freq", type=hackrfpy.parse_freq, default=100e6,
                   help="receive frequency, e.g. 98.1M (default 100M)")
    p.add_argument("--rate", type=float, default=8, help="sample rate in Msps (default 8)")
    p.add_argument("--reset", action="store_true",
                   help="also test `hrf spiflash reset`, which reboots the board")
    p.add_argument("--serial", help="which board, if several")
    p.add_argument("--tools-dir", help="folder with the hackrf_* tools, if not on PATH")
    p.add_argument("--keep-ids", action="store_true", help="do not redact serial, user, host")
    p.add_argument("--note", default="", help="a note for the report")
    p.add_argument("--limit", type=float, default=60,
                   help="seconds before a command counts as hung (default 60)")
    p.add_argument("--only", metavar="IDS", help="run only these checks, e.g. rx,stdout: "
                   + ", ".join(CHECK_IDS))
    p.add_argument("--out", default="diagnostics")
    args = p.parse_args(argv)
    args.only = set(args.only.split(",")) if args.only else set()
    if args.only - set(CHECK_IDS):
        p.error(f"no such check: {', '.join(sorted(args.only - set(CHECK_IDS)))}")

    folder = Path(args.out) / f"hrf_{dt.datetime.now():%Y%m%d_%H%M%S}"
    print("hrf check (never transmits, never writes firmware, nothing is uploaded)")
    with tempfile.TemporaryDirectory(prefix="hrf_check_", ignore_cleanup_errors=True) as tmp:
        s = Session(args, Path(tmp))
        s.pick = ["--serial", args.serial] if args.serial else []
        try:
            s.run(check_basics, "basics", "Version, help, presets, mode", needs_board=False)
            s.run(check_dry_runs, "dry_runs", "Commands hrf builds (--print-cmd)",
                  needs_board=False)
            s.run(check_refusals, "refusals", "Unsafe or wrong commands are refused",
                  needs_board=False)
            s.run(check_board, "board", "detect, info, doctor", needs_board=False)
            s.run(check_clock, "clock", "clock")
            s.run(check_operacake, "operacake", "operacake")
            s.run(check_debug, "debug", "debug (register read)")
            s.run(check_flash, "flash", "spiflash read")
            s.run(check_reset, "reset", "spiflash reset")
            s.run(check_rx, "rx", "rx to a file")
            s.run(check_open_ended, "open_ended", "rx until Ctrl-C")
            s.run(check_stdout, "stdout", "rx to a pipe")
            s.run(check_scan, "scan", "scan")
            s.run(check_sweep, "sweep", "sweep and monitor")
            s.run(check_after, "after", "Nothing left running", needs_board=False)
        except KeyboardInterrupt:
            print("\nstopped early; keeping what was collected")
            s.hrf.stop_live()
        z = write_report(s, folder)
    failed = sum(c.status == "FAIL" for c in s.checks)
    print(f"\n{sum(c.status in ('PASS', 'INFO') for c in s.checks)} passed, {failed} failed, "
          f"{sum(c.status == 'WARN' for c in s.checks)} with warnings, "
          f"{sum(c.status == 'SKIP' for c in s.checks)} skipped")
    print(f"Report: {folder / 'report.md'}\nSend:   {z}")
    return 2 if not s.board and s.serial is None else 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
