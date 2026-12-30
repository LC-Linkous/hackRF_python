#! /usr/bin/python3
"""hackrfpy_diagnostics.py -- check hackrfpy on a real board, collect the evidence.

Plug in the board (any antenna, or none) and run this from the hackrfpy/ folder:

    uv run python tools/hackrfpy_diagnostics.py              # about a minute
    uv run python tools/hackrfpy_diagnostics.py --quick      # fewer rates
    uv run python tools/hackrfpy_diagnostics.py --tests      # also run pytest
    uv run python tools/hackrfpy_diagnostics.py --note "capture_array hangs"

RECEIVE-ONLY: it never transmits and never touches firmware or board settings.
LOCAL: nothing is uploaded. It writes diagnostics/<timestamp>/ and a .zip of it:

    report.md      readable summary, laid out like the GitHub bug report form
    report.json    every measurement, plus every hackrf_* process that was run
    log.txt        hackrfpy's own messages and any tracebacks
    stderr/        the raw hackrf_transfer output behind each result
    iq/            short recordings (--no-iq leaves them out)
    sweep.csv, pytest.txt, hang_traceback.txt    when they apply

The board's serial and part ID, your user name, home folder and computer name
are replaced in all text files. --keep-ids turns that off. The recordings hold
whatever was on the air at --freq.

It also runs on hackrfpy without the transfer-statistics changes. The checks
that need them are skipped, so a run before and after can be compared.
"""

from __future__ import annotations

import argparse
import datetime as dt
import faulthandler
import getpass
import hashlib
import importlib.util
import inspect
import json
import logging
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import zipfile
from importlib import metadata
from pathlib import Path

import numpy as np

import hackrfpy
from hackrfpy import HackRF, read_sigmf_meta
from hackrfpy import constants as C

SCHEMA = "hackrfpy.diagnostics/1"
PATCHED = (hasattr(hackrfpy, "parse_transfer_stats")
           and "buffer_stats" in inspect.signature(HackRF.capture).parameters)
REPAIRS = importlib.util.find_spec("hackrfpy._newlines") is not None
GAINS = {"lna": C.RECOMMENDED_LNA, "vga": C.RECOMMENDED_VGA}
BASE_RATE = 2_000_000
ORDER = ["PASS", "INFO", "SKIP", "WARN", "FAIL"]


# ===========================================================================
# process tracking: what ran, for how long, how it ended, what was left behind
# ===========================================================================
PROCS: list[TrackedPopen] = []


class TrackedPopen(subprocess.Popen):
    """subprocess.Popen that remembers every hackrf_* child this run starts."""

    def __init__(self, args, *a, **k):
        self.diag_start, self.diag_end = time.time(), None
        self.diag_argv = [str(x) for x in args] if isinstance(args, list) else [str(args)]
        super().__init__(args, *a, **k)
        if "hackrf_" in os.path.basename(self.diag_argv[0]):
            PROCS.append(self)

    def poll(self):
        rc = super().poll()
        if rc is not None and self.diag_end is None:
            self.diag_end = time.time()
        return rc

    def wait(self, timeout=None):
        rc = super().wait(timeout)
        if self.diag_end is None:
            self.diag_end = time.time()
        return rc

    def diag(self):
        return {"pid": self.pid, "argv": self.diag_argv, "returncode": self.returncode,
                "seconds": round((self.diag_end or time.time()) - self.diag_start, 3)}


subprocess.Popen = TrackedPopen            # hackrfpy looks it up at call time


def system_hackrf_processes():
    """hackrf_* processes on the whole machine, including ones we did not start."""
    cmd = (["tasklist", "/FO", "CSV", "/NH"] if os.name == "nt"
           else ["ps", "-A", "-o", "pid=,stat=,comm="])
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20,
                             errors="replace").stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return [ln.strip() for ln in out.splitlines()
            if "hackrf_" in ln.lower() and " Z" not in ln]


class DiagHackRF(HackRF):
    """HackRF that keeps the raw stderr text behind every parsed statistic."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.stderr_texts = []

    def _record_transfer_stats(self, text, *, expected):
        self.stderr_texts.append(text)
        super()._record_transfer_stats(text, expected=expected)


# ===========================================================================
# checks: results, watchdog, redaction, output
# ===========================================================================
class Check:
    def __init__(self, cid, title):
        self.id, self.title = cid, title
        self.status, self.notes, self.data = "PASS", [], {}

    def _set(self, status, msg):
        if ORDER.index(status) > ORDER.index(self.status):
            self.status = status
        self.notes.append(f"{status}: {msg}" if status in ("WARN", "FAIL") else msg)

    def ok(self, msg):
        self._set("PASS", msg)

    def info(self, msg):
        self._set("INFO", msg)

    def warn(self, msg):
        self._set("WARN", msg)

    def fail(self, msg):
        self._set("FAIL", msg)

    def skip(self, msg):
        self._set("SKIP", msg)

    def expect(self, good, msg, otherwise=None):
        if good:
            self.ok(msg)
        else:
            self.fail(otherwise or f"expected: {msg}")
        return good


class Redactor:
    def __init__(self, enabled):
        self.enabled = enabled
        self.subs = []
        if not enabled:
            return
        home = str(Path.home())
        for h in {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}:
            if len(h) > 3:
                self.subs.append((re.compile(re.escape(h), re.I), "~"))
        for name, label in ((self._user(), "USER"), (socket.gethostname(), "HOST")):
            if name and len(name) >= 3 and name.lower() != "localhost":
                self.subs.append((re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.I), label))
        # as hackrf_info prints it, and as HackRF.info() / `hrf info` names it
        self.subs.append((re.compile(r"(Part ID Number:\s*|part_id_number\W+)0x\w+(\s+0x\w+)?"),
                          r"\1REDACTED"))
        self.subs.append((re.compile(r"(Serial number:\s*)[0-9a-fA-F]{8,}"), r"\1SERIAL"))

    @staticmethod
    def _user():
        try:
            return getpass.getuser()
        except Exception:                                  # noqa: BLE001
            return None

    def add_serials(self, serials):
        if self.enabled:
            for i, short in enumerate(dict.fromkeys(s.lstrip("0") for s in serials), 1):
                if len(short) >= 6:
                    self.subs.insert(0, (re.compile(rf"0*{re.escape(short)}", re.I),
                                         f"SERIAL{i}"))

    def __call__(self, text):
        for rx, to in self.subs:
            text = rx.sub(to, text)
        return text


class Session:
    def __init__(self, args):
        self.args = args
        self.started = dt.datetime.now(dt.timezone.utc)
        root = Path(args.out)
        self.dir = root / time.strftime("%Y%m%d_%H%M%S")
        self.tmp = self.dir / "tmp"
        self.tmp.mkdir(parents=True)
        (root / ".gitignore").write_text("*\n")            # never commit a bundle
        self.red = Redactor(not args.keep_ids)
        self.checks, self.verify, self.env = [], [], {}
        self.h = DiagHackRF(tools_dir=args.tools_dir, serial=args.serial)
        self.h.set_verbose(True)
        self.log = []
        handler = logging.Handler()
        handler.emit = lambda r: self.log.append(
            f"{dt.datetime.now():%H:%M:%S.%f} {r.levelname:7s} {r.getMessage()}")
        lib = logging.getLogger("hackrfpy")
        lib.handlers, lib.propagate = [handler], False
        lib.setLevel(logging.INFO)

    # ---- running ---------------------------------------------------------
    def run(self, fn, cid, title, needs_board=True, needs_patch=False, scale=1):
        limit = self.args.limit * scale
        c = Check(cid, title)
        self.checks.append(c)
        if needs_board and not self.env.get("ready"):
            c.skip("no usable HackRF")
        elif needs_patch and not PATCHED:
            c.skip("this hackrfpy does not have the transfer-statistics changes")
        else:
            print(f"  {title} ...", flush=True)
            self._guarded(fn, c, limit)
        self.write()
        print(f"  {c.status:5s} {title}")
        if c.status in ("WARN", "FAIL"):
            for n in c.notes:
                if n.startswith(("WARN", "FAIL")):
                    print(f"        {self.red(n)}")
        return c

    def _guarded(self, fn, c, limit):
        self.h.stderr_texts = []
        self.log.append(f"===== {c.id}")
        first = len(PROCS)
        fired, done = [], threading.Event()

        def on_timeout():
            # Save where Python is stuck, then kill only OUR children, so one
            # hang still leaves a complete report
            fired.append(1)
            with open(self.dir / "hang_traceback.txt", "a") as f:
                f.write(f"===== {c.id} still running after {limit} s\n")
                f.flush()
                faulthandler.dump_traceback(file=f, all_threads=True)
            # keep at it: the check may go on to start another child
            while not done.wait(0.5):
                for p in PROCS[first:]:
                    if p.poll() is None:
                        p.kill()
        dog = threading.Timer(limit, on_timeout)
        dog.daemon = True
        dog.start()
        t0 = time.perf_counter()
        try:
            fn(self, c)
        except Exception as e:                             # noqa: BLE001
            c.fail(f"{type(e).__name__}: {e}")
            self.log.append(traceback.format_exc())
        finally:
            dog.cancel()
            done.set()
            c.data["seconds"] = round(time.perf_counter() - t0, 2)
            if fired:
                c.fail(f"hung for {limit} s and was stopped; see hang_traceback.txt")
            left = [p for p in PROCS[first:] if p.poll() is None]
            if left:
                c.fail(f"left {len(left)} hackrf process(es) running: "
                       f"{[p.pid for p in left]}")
                for p in left:
                    p.kill()
                    p.wait()
            c.data["processes"] = [p.diag() for p in PROCS[first:]]
            if self.h.stderr_texts:
                d = self.dir / "stderr"
                d.mkdir(exist_ok=True)
                (d / f"{c.id}.txt").write_text(self.red(
                    "\n=== next run ===\n".join(self.h.stderr_texts)), encoding="utf-8")

    def confirm(self, item, result, evidence):
        self.verify.append({"item": item, "result": result, "evidence": evidence})

    def counted(self, good):
        if good:
            return "confirmed"
        return "NOT CONFIRMED" if self.env.get("transfer_has_B") else "tools lack -B"

    # ---- output ----------------------------------------------------------
    def save_iq(self, name, raw, limit=1_000_000):
        if not self.args.no_iq:
            (self.dir / "iq").mkdir(exist_ok=True)
            (self.dir / "iq" / name).write_bytes(raw[:limit])

    def write(self):
        # after every check, so an interrupted run still leaves a report
        doc = {"schema": SCHEMA, "started_utc": self.started.isoformat(timespec="seconds"),
               "command": " ".join(sys.argv), "note": self.args.note,
               "environment": self.env, "patch_verification": self.verify,
               "checks": [vars(c) for c in self.checks]}
        self._text("report.json", json.dumps(self.scrub(_clean(doc)), indent=2))
        self._text("report.md", self._markdown())
        self._text("log.txt", "\n".join(self.log) + "\n")

    def scrub(self, x):
        # by value, before json.dumps: that writes "é" as \\u00e9, and a user
        # name spelled that way is not recognised
        if isinstance(x, str):
            return self.red(x)
        if isinstance(x, dict):
            return {self.red(k) if isinstance(k, str) else k: self.scrub(v)
                    for k, v in x.items()}
        return [self.scrub(v) for v in x] if isinstance(x, (list, tuple)) else x

    def _text(self, name, text):
        (self.dir / name).write_text(self.red(text), encoding="utf-8", newline="\n")

    def _markdown(self):
        e = self.env
        bad = [f"{c.title}: {n}" for c in self.checks for n in c.notes
               if n.startswith(("WARN", "FAIL"))]
        # 2 Msps is this script's own choice; its warning would bury the rest
        errors = [ln for ln in self.log if ("WARNING" in ln or "Error" in ln)
                  and "below the recommended" not in ln][-40:]
        out = ["# hackrfpy diagnostics", "", "## Bug report", "",
               "### What happened",
               self.args.note or "_(describe what you expected and what happened instead)_",
               "", "### Steps to reproduce", "```", " ".join(sys.argv), "```", "",
               f"- **Operating system:** {e.get('os')}",
               f"- **Python version:** {e.get('python')}",
               f"- **hackrfpy version:** {e.get('hackrfpy')} "
               f"(transfer-statistics changes: {'yes' if PATCHED else 'no'}; "
               f"commit {e.get('git_commit') or 'n/a'})",
               f"- **Board connected:** {'yes' if e.get('ready') else 'no'}", "",
               "### hackrf_info", "```", str(e.get("hackrf_info") or e.get("problem")).strip(),
               "```", "", "### Problems found"]
        out += [f"- {b}" for b in bad] or ["- none"]
        out += ["", "### Last warnings and errors", "```", *errors, "```", ""]
        if self.verify:
            out += ["## Were the changes confirmed?", "", "| Change | Result | Evidence |",
                    "|---|---|---|"]
            out += [f"| {v['item']} | {v['result']} | {v['evidence']} |" for v in self.verify]
            out.append("")
        out += ["## All checks", ""]
        for c in self.checks:
            out += [f"### {c.status}: {c.title}"] + [f"- {n}" for n in c.notes] + [""]
        return "\n".join(out) + "\n"

    def bundle(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        hang = self.dir / "hang_traceback.txt"
        if hang.exists():
            hang.write_text(self.red(hang.read_text(errors="replace")), encoding="utf-8")
        path = self.dir.parent / f"hackrfpy_diagnostics_{self.dir.name}.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(self.dir.rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(self.dir))
        return path


def _clean(x):
    """JSON-safe copy: nan and inf become strings, numpy scalars plain numbers."""
    if isinstance(x, dict):
        return {str(k): _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, np.generic):
        x = x.item()
    if isinstance(x, float) and not np.isfinite(x):
        return str(x)
    return x if isinstance(x, (str, int, float, bool, type(None))) else str(x)


# ===========================================================================
# measurements
# ===========================================================================
def newline_evidence(raw):
    """How often is 0x0A preceded by 0x0D? A few % by chance, 100% if the C
    runtime is translating newlines inside binary samples."""
    a = np.frombuffer(raw, dtype=np.uint8)
    lf = np.flatnonzero(a[1:] == 0x0A) + 1
    frac = float(np.mean(a[lf - 1] == 0x0D)) if lf.size else 0.0
    return {"lf_bytes": int(lf.size), "lf_after_cr": round(frac, 4),
            "translated": bool(lf.size >= 100 and frac > 0.99)}


def signal_health(raw):
    a = np.frombuffer(raw, dtype=np.int8).astype(np.float32)
    if a.size == 0:
        return {}
    return {"rms_counts": round(float(np.sqrt(np.mean(a ** 2))), 2),
            "clipped": round(float(np.mean(np.abs(a) >= 127)), 6),
            "dc_i": round(float(np.mean(a[0::2])), 2),
            "dc_q": round(float(np.mean(a[1::2])), 2)}


def brief(stats):
    """The scalar part of last_transfer_stats, plus where the count came from."""
    if not stats:
        return None
    keep = ("overruns", "totals", "dropped_frames", "stalled", "total_time_s",
            "samples_written", "samples_requested")
    out = {k: stats[k] for k in keep if k in stats}
    out["count_from"] = ("summary" if stats["totals"] else
                         "per-second lines" if stats["overruns"] is not None else "nothing")
    out["per_second"] = stats["seconds"]
    return out


def judge_overruns(c, label, stats):
    n = (stats or {}).get("overruns")
    if n is None:
        c.warn(f"{label}: overrun count unknown")
    elif n:
        c.warn(f"{label}: {n} overrun(s), samples were lost")
    else:
        c.ok(f"{label}: 0 overruns")


def check_environment(s, c):
    e = s.env
    e.update(os=platform.platform(), machine=platform.machine(), cpus=os.cpu_count(),
             python=sys.version.split()[0], executable=sys.executable,
             hackrfpy=hackrfpy.__version__, hackrfpy_path=os.path.dirname(hackrfpy.__file__),
             patched=PATCHED, disk_free_gb=round(shutil.disk_usage(s.dir).free / 1e9, 1))
    for p in ("numpy", "sigmf", "pytest"):
        try:
            e[p] = metadata.version(p)
        except metadata.PackageNotFoundError:
            e[p] = None
    for key, args in (("git_commit", ["rev-parse", "--short", "HEAD"]),
                      ("git_changed_files", ["status", "--short"])):
        try:
            r = subprocess.run(["git", "-C", e["hackrfpy_path"], *args],
                               capture_output=True, text=True, timeout=10)
            e[key] = r.stdout.strip() if r.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            e[key] = None

    e["tools"] = {}
    for key in C.TOOLS:
        try:
            e["tools"][key] = s.h.resolve(key)
        except hackrfpy.HackRFError:
            e["tools"][key] = None
    missing = [C.TOOLS[k] for k in C.CORE_TOOLS if not e["tools"][k]]
    if missing:
        c.fail(f"not found: {', '.join(missing)} (PATH or --tools-dir)")
    if e["tools"]["transfer"]:
        r = subprocess.run([e["tools"]["transfer"], "-h"], capture_output=True,
                           text=True, errors="replace", timeout=20)
        e["transfer_usage"] = r.stdout
        e["transfer_has_B"] = "[-B]" in r.stdout
        c.info(f"hackrf_transfer -B supported: {e['transfer_has_B']}")

    running = system_hackrf_processes()
    e["hackrf_processes_at_start"] = running
    if running:
        c.warn(f"hackrf programs were already running and may hold the board: {running}")

    e["ready"] = False
    if e["tools"]["info"]:
        out, err, rc = s.h._run(["info"], text=True, check=False)
        parsed = s.h.parse_info(out)
        s.red.add_serials([b["serial_number"] for b in parsed["boards"]
                           if b.get("serial_number")] + ([s.args.serial] if s.args.serial else []))
        det = s.h.detect()
        e.update(hackrf_info=out + err, hackrf_info_rc=rc, ready=det["ready"],
                 problem=det["problem"], boards=det["boards"],
                 tools_version=det["tools_version"], usb_warnings=det["warnings"])
        if det["boards"]:
            e["features"] = s.h.features(det["tools_version"], det["boards"][0]["firmware"])
            c.info(f"{len(det['boards'])} board(s), firmware {det['boards'][0]['firmware']}, "
                   f"tools {det['tools_version']}")
        if len(det["boards"]) > 1 and not s.args.serial:
            c.warn("more than one board: pass --serial so every check uses the same one")
        for w in det["warnings"]:
            c.info(f"hackrf_info: {w}")
        if not det["ready"]:
            c.fail(f"no usable board: {det['problem']}")
    c.info(f"hackrfpy {e['hackrfpy']}, transfer-statistics changes: {PATCHED}")


def check_library(s, c):
    """No board: the arithmetic and the failure paths a healthy board can't show."""
    h = s.h
    raw = np.arange(1 << 20, dtype=np.int64).astype(np.int8).tobytes()
    c.expect(h.encode_iq(h.decode_iq(raw)) == raw, "decode then encode is byte-identical")

    n = 20_000_000
    rx = h.open_receiver(s.args.freq, 8e6)
    rx._gen = iter([bytes(1 << 18)] * (2 * n // (1 << 18) + 1))
    t0 = time.perf_counter()
    got = len(rx.read(n))
    secs = time.perf_counter() - t0
    c.data["read_20M_seconds"] = round(secs, 3)
    c.expect(got == n, f"read(20M samples) took {secs:.2f} s "
                       f"({n / secs / 1e6:.0f} Msps, without a board)")

    pulled = []
    rx = h.open_receiver(s.args.freq, 8e6)
    rx._gen = (pulled.append(1) or bytes(4096) for _ in range(100))
    for _ in range(40):
        rx.read(64)
    c.data["chunks_pulled_for_40_small_reads"] = len(pulled)
    if PATCHED:
        good = c.expect(len(pulled) <= 2, "small reads do not grow the buffer")
        s.confirm("5. read() buffering", "confirmed" if good else "NOT CONFIRMED",
                  f"{len(pulled)} chunks pulled for 40 small reads; 20M samples in {secs:.2f} s")
    else:
        c.info(f"{len(pulled)} chunks pulled for 40 small reads (2 are enough)")
        return

    # a capture that "succeeds" with a short file, as on a full disk
    short = s.tmp / "short.iq"
    short.write_bytes(bytes(200))
    fake = HackRF()
    fake._run = lambda *a, **k: ("", "", 0)
    fake._stats_supported = lambda: True
    try:
        fake.capture(s.args.freq, 8e6, num_samples=200, out=str(short), sigmf=False, strict=True)
        good = False
    except hackrfpy.HackRFDeviceError as err:
        good = "holds 100 samples" in str(err)
    c.expect(good, "a file of the wrong length is caught")
    s.confirm("2. File length check", "confirmed" if good else "NOT CONFIRMED",
              "a simulated 100-of-200-sample file was rejected" if good
              else "a short file was accepted")


def check_pipe(s, c):
    """hackrf_transfer -r - with a fixed -n: the byte count is known exactly."""
    translated, rows = False, []
    for rate in s.args.rates:
        n = int(rate * 0.5)
        argv = ["transfer", "-r", "-", "-f", int(s.args.freq), "-s", int(rate),
                "-l", GAINS["lna"], "-g", GAINS["vga"], "-a", 0,
                "-b", int(s.h._auto_baseband(rate)), "-n", n]
        kw = {}
        if PATCHED:
            s.h._reset_transfer()
            use_b = s.h._stats_supported()
            argv += ["-B"] if use_b else []
            kw = {"on_stderr": lambda t, b=use_b: s.h._record_transfer_stats(t, expected=b)}
        raw = b"".join(s.h._run(argv, mode="stream", **kw))
        stats = s.h.last_transfer_stats if PATCHED else None
        ev = newline_evidence(raw)
        row = {"rate": rate, "bytes_expected": 2 * n, "bytes_received": len(raw),
               "extra_bytes": len(raw) - 2 * n, **ev, **signal_health(raw),
               "first_bytes": raw[:64].hex(), "stats": brief(stats)}
        rows.append(row)
        label = f"{rate / 1e6:g} Msps"
        if ev["translated"]:
            translated = True
            row["bytes_after_undoing"] = len(raw.replace(b"\r\n", b"\n"))
            msg = (f"{label}: newline translation. {row['extra_bytes']:+d} bytes, "
                   f"{ev['lf_after_cr']:.0%} of 0x0A follow 0x0D; undoing it gives "
                   f"{row['bytes_after_undoing']} of {2 * n} bytes")
            # a hackrf_transfer bug; with the repair it only matters if the
            # stream check below still finds it
            (c.warn if REPAIRS else c.fail)(msg)
        elif ev["lf_bytes"] == 0:
            c.info(f"{label}: exact byte count, but no 0x0A byte occurred, so newline "
                   "translation can't show (raise the gain or pick a stronger station)")
        elif row["extra_bytes"]:
            c.fail(f"{label}: {row['extra_bytes']:+d} bytes against the {2 * n} requested, "
                   f"and it is not newline translation ({ev['lf_after_cr']:.1%})")
        else:
            c.ok(f"{label}: exact byte count, {ev['lf_after_cr']:.1%} of 0x0A follow 0x0D")
        if PATCHED:
            judge_overruns(c, label, stats)
        s.save_iq(f"pipe_{rate / 1e6:g}Msps.iq", raw)
    c.data["rows"] = rows
    exact = all(r["extra_bytes"] == 0 and not r["translated"] for r in rows)
    s.confirm("6. Windows pipe corruption",
              "NEWLINE TRANSLATION" if translated else
              "not present here" if exact else "DAMAGED, other cause",
              "; ".join(f"{r['rate'] / 1e6:g} Msps {r['extra_bytes']:+d} bytes" for r in rows))


def check_file(s, c):
    """Bounded file captures, with everything the sidecar promises verified."""
    rows, counted = [], True
    for rate in s.args.rates:
        n, out = int(rate * 1.2), str(s.tmp / "file.iq")
        t0 = dt.datetime.now(dt.timezone.utc)
        s.h.capture(s.args.freq, rate, num_samples=n, out=out, buffer_stats=True, **GAINS)
        stats, label = s.h.last_transfer_stats, f"{rate / 1e6:g} Msps"
        raw = Path(out).read_bytes()
        row = {"rate": rate, "stats": brief(stats), **newline_evidence(raw),
               **signal_health(raw)}
        rows.append(row)
        c.expect(len(raw) == 2 * n, f"{label}: file holds all {n} samples",
                 f"{label}: file holds {len(raw) // 2} of {n} samples")
        judge_overruns(c, label, stats)
        counted &= stats["overruns"] is not None
        if rate != s.args.rates[0]:
            continue
        meta = read_sigmf_meta(out)
        g = meta["global"]
        stamp = dt.datetime.fromisoformat(meta["captures"][0]["core:datetime"])
        row["sidecar"], row["start_stamp_delay_s"] = meta, (stamp - t0).total_seconds()
        board = s.env["boards"][0]
        want = {"hackrfpy:sha256": hashlib.sha256(raw).hexdigest(),
                "hackrfpy:version": hackrfpy.__version__,
                "hackrf:baseband_filter_bw_hz": s.h.last_params["baseband_bw"],
                "hackrf:tools_version": s.env["tools_version"],
                "hackrf:overruns": stats["overruns"]}
        if len(s.env["boards"]) == 1:
            want |= {"hackrf:serial": board["serial"], "hackrf:firmware": board["firmware"]}
        wrong = [k for k, v in want.items() if g.get(k) != v]
        c.expect(not wrong, "sidecar fields match the board and the file",
                 f"sidecar fields wrong or missing: {wrong}")
        in_time = c.expect(0 <= row["start_stamp_delay_s"] < 1.0,
                           "sidecar time is the start of the capture",
                           f"sidecar time is {row['start_stamp_delay_s']:.2f} s after the start")
        s.confirm("3. SigMF sidecar", "confirmed" if in_time and not wrong else "NOT CONFIRMED",
                  f"{len(want)} fields checked; stamped {row['start_stamp_delay_s']:.2f} s "
                  f"after the call")
        s.save_iq("file_capture.iq", raw)
        if not s.args.no_iq:
            s._text("iq/file_capture.full.sigmf-meta", json.dumps(s.scrub(meta), indent=2))
    c.data["rows"] = rows
    s.confirm("1a. Overruns, file captures", s.counted(counted),
              ", ".join(f"{r['rate'] / 1e6:g} Msps: {r['stats']['overruns']} "
                        f"({r['stats']['count_from']})" for r in rows))


def check_streams(s, c):
    """capture_array, open_receiver and capture_stream, and how each one ends."""
    rows = []
    for rate in s.args.rates:
        n = int(rate * 1.3)          # over a second, so per-second lines exist too
        for path in ("capture_array", "open_receiver", "capture_stream"):
            t0 = time.perf_counter()
            if path == "capture_array":
                blocks = [s.h.capture_array(s.args.freq, rate, n, buffer_stats=True, **GAINS)]
                t1 = None
            elif path == "open_receiver":
                with s.h.open_receiver(s.args.freq, rate, buffer_stats=True, **GAINS) as rx:
                    blocks = [rx.read(n // 4) for _ in range(4)]
                    t1 = time.perf_counter()
            else:
                blocks, have = [], 0
                with s.h.capture_stream(s.args.freq, rate, buffer_stats=True, **GAINS) as gen:
                    for b in gen:
                        blocks.append(b)
                        have += len(b)
                        if have >= n:
                            break
                    t1 = time.perf_counter()
            end = time.perf_counter()
            fix = (rx.newline_repair if path == "open_receiver"
                   else getattr(s.h, "last_newline_repair", None))
            raw = s.h.encode_iq(np.concatenate(blocks))
            st, label = brief(s.h.last_transfer_stats), f"{path} {rate / 1e6:g} Msps"
            row = {"path": path, "rate": rate, "samples": len(raw) // 2, "wanted": n,
                   "seconds": round(end - t0, 3), "stats": st,
                   "close_seconds": None if t1 is None else round(end - t1, 3),
                   "returncode": PROCS[-1].returncode, "newline_repair": fix,
                   **newline_evidence(raw),
                   **signal_health(raw)}
            rows.append(row)
            if len(raw) // 2 < 4 * (n // 4):
                c.fail(f"{label}: got {len(raw) // 2} of {n} samples")
            if row["translated"]:
                c.fail(f"{label}: samples contain newline translation")
            judge_overruns(c, label, st)
    c.data["rows"] = rows
    unknown = [r for r in rows if r["stats"]["overruns"] is None]
    no_summary = sum(r["stats"]["count_from"] != "summary" for r in rows)
    if no_summary:
        c.info(f"{no_summary} of {len(rows)} streams ended without the summary. Expected on "
               "Windows with hackrf-tools before 2026.01, not otherwise")
    if REPAIRS:
        pipe = next((x for x in s.checks if x.id == "pipe"), None)
        bad_pipe = any(x.get("translated") for x in (pipe.data.get("rows", []) if pipe else []))
        left = [r for r in rows if r["translated"]]
        fixed = sum(bool(r["newline_repair"] and r["newline_repair"]["translated"])
                    for r in rows)
        if bad_pipe and not left:
            c.ok(f"newline translation repaired in {fixed} of {len(rows)} streams; "
                 "none left in the samples")
        s.confirm("6b. Newline repair",
                  "NOT CONFIRMED" if left else "confirmed" if bad_pipe else "not needed here",
                  f"{fixed} streams repaired, {len(left)} still translated, "
                  f"{sum((r['newline_repair'] or {}).get('bytes_removed', 0) for r in rows)} "
                  "bytes removed")
    s.confirm("1b. Overruns, stream paths", s.counted(not unknown),
              f"{len(rows) - len(unknown)} of {len(rows)} streams gave a count, "
              f"{len(rows) - no_summary} from the summary")


def check_provoked(s, c):
    """Stop reading on purpose. A counter that still says 0 is not working."""
    rate = 8e6
    with s.h.open_receiver(s.args.freq, rate, buffer_stats=True, **GAINS) as rx:
        rx.read(int(rate * 0.2))
        # half a second: long enough to overflow, short of the full second
        # without data at which hackrf_transfer gives up
        time.sleep(0.5)
        got = len(rx.read(int(rate * 1.5)))
    c.data.update(stats=brief(rx.transfer_stats), samples_after_pause=got)
    n = (rx.transfer_stats or {}).get("overruns")
    if n:
        c.ok(f"a 0.5 s pause in reading was reported as {n} overrun(s)")
    elif n is None:
        c.warn("cannot tell: no overrun count available")
    else:
        c.fail("a 0.5 s pause in reading should lose samples, but 0 overruns were reported")
    s.confirm("1c. Counter reacts to real loss", s.counted(bool(n)),
              f"{n} overrun(s) after a deliberate 0.5 s pause")


def check_other_modes(s, c):
    """Timed, open-ended and segmented captures."""
    f, out = s.args.freq, str(s.tmp / "mode.iq")
    t0 = dt.datetime.now(dt.timezone.utc)
    s.h.capture(f, BASE_RATE, duration=2.0, out=out, buffer_stats=True, **GAINS)
    took = (dt.datetime.now(dt.timezone.utc) - t0).total_seconds()
    stamp = dt.datetime.fromisoformat(read_sigmf_meta(out)["captures"][0]["core:datetime"])
    size = os.path.getsize(out)
    c.data["timed"] = {"took_s": round(took, 2), "samples": size // 2, "bytes_odd": size % 2,
                       "stamp_after_start_s": (stamp - t0).total_seconds(),
                       "stats": brief(s.h.last_transfer_stats)}
    c.expect(size > 0 and size % 2 == 0, f"duration=2: {size // 2} samples in {took:.1f} s")
    c.expect((stamp - t0).total_seconds() < 1.0, "duration=2: sidecar has the start time")

    p = s.h.capture(f, BASE_RATE, out=out, buffer_stats=True, **GAINS)
    time.sleep(2.0)
    t1 = time.perf_counter()
    _, err, rc = p.stop()
    stop = time.perf_counter() - t1
    s.h.stderr_texts.append(err.decode(errors="replace"))
    size = os.path.getsize(out)
    c.data["open_ended"] = {"stop_s": round(stop, 3), "returncode": rc, "samples": size // 2,
                            "stats": brief(p.transfer_stats())}
    c.expect(size > 0 and size % 2 == 0,
             f"open-ended: {size // 2} samples, stopped in {stop:.2f} s")

    class TwoSegments(DiagHackRF):           # segmented capture runs until Ctrl-C
        left = 2

        def estimate_capture(self, *a, **k):
            if not self.left:
                raise KeyboardInterrupt
            self.left -= 1
            return super().estimate_capture(*a, **k)
    h = TwoSegments(tools_dir=s.args.tools_dir, serial=s.args.serial)
    files = h.capture(f, BASE_RATE, segment_secs=0.5, buffer_stats=True,
                      out=str(s.tmp / "seg.iq"), **GAINS)
    sizes = [os.path.getsize(x) // 2 for x in files]
    starts = [dt.datetime.fromisoformat(read_sigmf_meta(x)["captures"][0]["core:datetime"])
              for x in files]
    gap = (starts[1] - starts[0]).total_seconds() - 0.5 if len(starts) == 2 else None
    c.data["segmented"] = {"samples": sizes, "overhead_between_files_s": gap}
    c.expect(sizes == [BASE_RATE // 2] * 2, f"segmented: {sizes} samples")
    if gap is not None:
        c.expect(gap > -0.05, f"segmented: {gap:.2f} s between files",
                 f"segmented: start times {gap:.2f} s apart beyond the segment length; "
                 "a negative gap means a sidecar has the wrong start time")


def check_repeat(s, c):
    """Open and close the board repeatedly: busy errors, leaks, start-up time."""
    times = []
    mark = len(s.log)
    for _ in range(8):
        t0 = time.perf_counter()
        n = len(s.h.capture_array(s.args.freq, BASE_RATE, 100_000, **GAINS))
        times.append(round(time.perf_counter() - t0, 3))
        if n != 100_000:
            c.fail(f"got {n} of 100000 samples")
    busy = sum("device busy" in ln for ln in s.log[mark:])
    c.data.update(seconds_each=times, busy_retries=busy)
    c.ok(f"8 captures in a row, {min(times):.2f} to {max(times):.2f} s each")
    if busy:
        c.warn(f"the board was still busy {busy} time(s) after the previous capture")


def check_sweep(s, c):
    lo, hi = 88e6, 108e6
    t0 = time.perf_counter()
    rows = s.h.sweep_collect(lo, hi, num_sweeps=4, **GAINS)
    secs = time.perf_counter() - t0
    with open(s.dir / "sweep.csv", "w", newline="\n") as f:
        for r in rows:
            f.write(",".join(str(r[k]) for k in ("date", "time", "hz_low", "hz_high",
                                                 "bin_width", "num_samples"))
                    + "," + ",".join(map(str, r["db"])) + "\n")
    passes = list(s.h.iter_sweep_passes(rows))
    c.data.update(rows=len(rows), passes=len(passes), sweep_seconds=round(secs, 2),
                  contiguous=[p["contiguous"] for p in passes],
                  missing_bins=[int(np.isnan(p["level"]).sum()) for p in passes])
    if c.expect(bool(rows), f"{len(rows)} rows, {len(passes)} passes in {secs:.1f} s"):
        if not all(p["contiguous"] for p in passes):
            c.warn("some sweep passes have gaps")
    updates = list(s.h.monitor_frequencies([91e6, 98e6, 105e6], duration=2.0, **GAINS))
    c.data["monitor_updates"] = len(updates)
    c.expect(bool(updates), f"monitor_frequencies gave {len(updates)} updates in 2 s")


def check_tests(s, c):
    root = Path(__file__).resolve().parents[1]
    if not (root / "tests").is_dir():
        return c.skip("no tests/ folder beside tools/")
    r = subprocess.run([sys.executable, "-m", "pytest", "-ra", "--tb=short", "-p",
                        "no:cacheprovider"], cwd=root, capture_output=True, text=True,
                       errors="replace", timeout=900)
    s._text("pytest.txt", r.stdout + r.stderr)
    last = (r.stdout.strip().splitlines() or ["no output"])[-1].strip("= ")
    c.expect(r.returncode == 0, last, f"{last}; see pytest.txt")


def check_leftovers(s, c):
    time.sleep(0.5)
    now = system_hackrf_processes()
    c.data["hackrf_processes_at_end"] = now
    if now is None:
        c.info("could not list processes")
    elif now:
        c.warn(f"hackrf programs still running: {now}")
    else:
        c.ok("no hackrf programs left running")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--freq", type=hackrfpy.parse_freq, default=100e6,
                   help="receive frequency, e.g. 98.1M (default 100M)")
    p.add_argument("--quick", action="store_true", help="test 2 and 8 Msps only")
    p.add_argument("--rates", help="sample rates in Msps, e.g. 2,8,20")
    p.add_argument("--tests", action="store_true", help="also run the pytest suite")
    p.add_argument("--no-iq", action="store_true", help="leave recordings out")
    p.add_argument("--keep-ids", action="store_true", help="do not redact serial, user, host")
    p.add_argument("--note", default="", help="what went wrong, for a bug report")
    p.add_argument("--limit", type=float, default=90,
                   help="seconds before a check counts as hung (default 90)")
    p.add_argument("--serial", help="which board, if several")
    p.add_argument("--tools-dir", help="folder with hackrf_transfer, if not on PATH")
    p.add_argument("--out", default="diagnostics")
    args = p.parse_args()
    args.rates = ([float(x) * 1e6 for x in args.rates.split(",")] if args.rates
                  else [2e6, 8e6] if args.quick else [2e6, 8e6, 10e6, 20e6])

    s = Session(args)
    print(f"hackrfpy diagnostics (receive-only, nothing is uploaded) -> {s.dir}")
    try:
        s.run(check_environment, "environment", "Computer, tools and board", needs_board=False)
        s.run(check_library, "library", "Library checks without the board", needs_board=False)
        s.run(check_pipe, "pipe", "Raw pipe, byte for byte")
        s.run(check_file, "file", "File captures and sidecar", needs_patch=True)
        s.run(check_streams, "streams", "Stream captures", needs_patch=True, scale=2)
        s.run(check_provoked, "provoked", "Overruns caused on purpose", needs_patch=True)
        s.run(check_other_modes, "modes", "Timed, open-ended, segmented", needs_patch=True)
        s.run(check_repeat, "repeat", "Repeated open and close")
        s.run(check_sweep, "sweep", "Sweep and monitor")
        if args.tests:
            s.run(check_tests, "pytest", "Test suite", needs_board=False, scale=10)
        s.run(check_leftovers, "leftovers", "Processes left behind", needs_board=False)
    except KeyboardInterrupt:
        print("\nstopped early; keeping what was collected")
        for proc in PROCS:
            if proc.poll() is None:
                proc.kill()
    s.write()
    if s.verify:
        print("\nWere the changes confirmed?")
        for v in s.verify:
            print(f"  {v['item']:34s} {v['result']:20s} {v['evidence']}")
    print(f"\nReport: {s.dir / 'report.md'}\nSend:   {s.bundle()}")
    return 1 if any(c.status == "FAIL" for c in s.checks) else 0


if __name__ == "__main__":
    sys.exit(main())
