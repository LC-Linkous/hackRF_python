#!/usr/bin/env python3
"""verify_hackrf_stdout.py -- does hackrf_transfer corrupt `-r -` on this machine?

Independent of hackrfpy: standard library only, and it runs hackrf_transfer
directly. RECEIVE ONLY: it never transmits.

    python verify_hackrf_stdout.py                       # hackrf_transfer on PATH
    python verify_hackrf_stdout.py --tool C:\\hackrf\\hackrf_transfer.exe
    python verify_hackrf_stdout.py --freq 98100000 --lna 32 --vga 30

For each rate it captures a fixed number of samples (-n) three ways and
compares them byte for byte against what -n asked for:

  file   hackrf_transfer -r capture.bin      the tool opens the file itself ("wb")
  pipe   hackrf_transfer -r -   read by Python through a pipe, as raw bytes
  shell  hackrf_transfer -r - > capture.bin  redirected by the shell
         (cmd.exe on Windows, /bin/sh elsewhere)

With text-mode stdout, pipe and shell come out longer than requested by
exactly the number of 0x0A bytes, every 0x0A is preceded by 0x0D, and
replacing 0D 0A with 0A gives back exactly the requested length. The file
path is the control. "shell" shows the cause is inside hackrf_transfer, not in
Python's pipe handling.

Don't use PowerShell 5.1 to reproduce this by hand: it re-encodes native
output as text on its own and corrupts the data either way. Use cmd.exe, or
PowerShell 7.4 or later.

Writes verify_hackrf_stdout_<time>/ with result.json, result.txt, the stderr
of every run, and the first 64 KB of each capture.
"""

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time

SAMPLE_BYTES = 65536


def stats(data, requested):
    lf = cr_lf = 0
    i = data.find(b"\n")
    while i >= 0:
        lf += 1
        if i > 0 and data[i - 1] == 0x0D:
            cr_lf += 1
        i = data.find(b"\n", i + 1)
    undone = data.replace(b"\r\n", b"\n")
    return {
        "bytes_requested": requested,
        "bytes_received": len(data),
        "extra_bytes": len(data) - requested,
        "lf_bytes": lf,
        "lf_preceded_by_cr": cr_lf,
        "lf_preceded_by_cr_fraction": round(cr_lf / lf, 5) if lf else None,
        "bytes_after_replacing_crlf_with_lf": len(undone),
    }


def verdict(s):
    if s["lf_bytes"] < 100:
        return "INCONCLUSIVE (fewer than 100 0x0A bytes; raise --lna/--vga)"
    if s["extra_bytes"] == 0:
        return "CLEAN"
    if (s["lf_preceded_by_cr"] == s["lf_bytes"]
            and s["bytes_after_replacing_crlf_with_lf"] == s["bytes_requested"]):
        return "NEWLINE TRANSLATION"
    return "WRONG LENGTH, not newline translation"


def run_tool(argv, out_path=None, shell_redirect=False, timeout=60):
    t0 = time.time()
    if shell_redirect:
        if os.name == "nt":
            # One string, not a list: Python would escape inner quotes as \",
            # which cmd.exe doesn't understand. /s makes cmd strip only the
            # outermost pair of quotes and run the rest as written.
            quoted = subprocess.list2cmdline(argv)
            cmd = f'cmd.exe /d /s /c "{quoted} > "{out_path}""'
        else:
            quoted = " ".join("'" + a.replace("'", "'\\''") + "'" for a in argv)
            cmd = ["/bin/sh", "-c", f"{quoted} > '{out_path}'"]
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           timeout=timeout)
        data = open(out_path, "rb").read() if os.path.exists(out_path) else b""
    elif out_path is None:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=timeout)
        data = p.stdout
    else:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, timeout=timeout)
        data = open(out_path, "rb").read() if os.path.exists(out_path) else b""
    return data, p.returncode, p.stderr.decode(errors="replace"), round(time.time() - t0, 2)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tool", default=shutil.which("hackrf_transfer") or "hackrf_transfer")
    ap.add_argument("--freq", type=int, default=100_000_000, help="Hz (default 100 MHz)")
    ap.add_argument("--rates", default="2,8,10,20", help="Msps, comma separated")
    ap.add_argument("--seconds", type=float, default=0.5, help="per capture")
    ap.add_argument("--lna", type=int, default=32)
    ap.add_argument("--vga", type=int, default=30)
    ap.add_argument("--serial", help="hackrf_transfer -d, if several boards")
    args = ap.parse_args()

    out = os.path.abspath(time.strftime("verify_hackrf_stdout_%Y%m%d_%H%M%S"))
    os.makedirs(out)
    env = {"platform": platform.platform(), "python": sys.version.split()[0],
           "tool": args.tool, "shell": "cmd.exe" if os.name == "nt" else "/bin/sh"}
    info = shutil.which("hackrf_info", path=os.path.dirname(args.tool) or None)
    if info:
        r = subprocess.run([info], capture_output=True, timeout=30)
        env["hackrf_info"] = (r.stdout + r.stderr).decode(errors="replace")
    print(f"hackrf_transfer: {args.tool}\nresults -> {out}\n")

    rows = []
    for rate_txt in args.rates.split(","):
        rate = int(float(rate_txt) * 1e6)
        n = int(rate * args.seconds)
        base = [args.tool, "-f", str(args.freq), "-s", str(rate), "-a", "0",
                "-l", str(args.lna), "-g", str(args.vga), "-n", str(n)]
        if args.serial:
            base += ["-d", args.serial]
        for how in ("file", "pipe", "shell"):
            path = os.path.join(out, f"{how}_{rate_txt}Msps.bin")
            argv = base + ["-r", "-" if how != "file" else path]
            try:
                data, rc, err, secs = run_tool(
                    argv, None if how == "pipe" else path, shell_redirect=(how == "shell"))
            except Exception as e:                       # noqa: BLE001
                # record it and carry on: one broken path must not lose the rest
                data, rc, err, secs = b"", None, f"{type(e).__name__}: {e}", None
            s = stats(data, 2 * n)
            row = {"rate_msps": float(rate_txt), "path": how, "returncode": rc,
                   "seconds": secs, **s, "argv": argv,
                   "verdict": verdict(s) if data else f"ERROR (no data): {err.strip()[-200:]}"}
            rows.append(row)
            with open(os.path.join(out, f"stderr_{how}_{rate_txt}Msps.txt"), "w") as f:
                f.write(err)
            with open(os.path.join(out, f"first64k_{how}_{rate_txt}Msps.bin"), "wb") as f:
                f.write(data[:SAMPLE_BYTES])
            if os.path.exists(path):
                os.remove(path)
            frac = s["lf_preceded_by_cr_fraction"]
            print(f"{rate_txt:>4} Msps {how:5s} rc={rc} {s['bytes_received']:>10} of "
                  f"{s['bytes_requested']:>10} bytes ({s['extra_bytes']:+d}), "
                  f"0x0A={s['lf_bytes']:>7}, after 0x0D: "
                  f"{'n/a' if frac is None else f'{frac:.2%}':>7}  {row['verdict']}")

    lines = [f"{k}: {v}" for k, v in env.items() if k != "hackrf_info"]
    lines += ["", env.get("hackrf_info", "(hackrf_info not found)").strip(), ""]
    lines += [f"{r['rate_msps']:g} Msps {r['path']:5s} {r['bytes_received']} of "
              f"{r['bytes_requested']} ({r['extra_bytes']:+d}), 0x0A {r['lf_bytes']}, "
              f"after 0x0D {r['lf_preceded_by_cr']}, undone "
              f"{r['bytes_after_replacing_crlf_with_lf']}: {r['verdict']}" for r in rows]
    open(os.path.join(out, "result.txt"), "w").write("\n".join(lines) + "\n")
    json.dump({"environment": env, "rows": rows},
              open(os.path.join(out, "result.json"), "w"), indent=2)
    bad = any(r["verdict"] == "NEWLINE TRANSLATION" for r in rows)
    print(f"\n{'Newline translation reproduced.' if bad else 'Not reproduced.'} "
          f"Details: {os.path.join(out, 'result.txt')}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
