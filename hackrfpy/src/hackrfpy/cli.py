#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy
#   'src/hackrfpy/cli.py'
#
#   The CLI shell. One class owns the parser; main(args) dispatches on the
#   subcommand. __init__(a=None) takes argv from sys.argv OR a passed list, so
#   the same class drives from the shell or from a script:
#       app = HackRFCLI(['rx', '-f', '433.92M', '-s', '8M', '-n', '1000000'])
#       app.main(app.getArgs())
#
#   The CLI layer is thin: it parses, resolves the persisted operating mode,
#   instantiates HackRF once, calls the method, and maps typed exceptions to
#   clean stderr + exit codes. All real work lives in core + mixins.
#
#   Author(s): Lauren Linkous
#   Last Update: December 22, 2026
##--------------------------------------------------------------------\

from __future__ import annotations

import argparse
import errno
import json
from datetime import datetime, timezone
from typing import Any, Sequence
import os
import sys
import time
from importlib.metadata import PackageNotFoundError, version as _pkg_version

try:
    _VERSION = _pkg_version("hackrfpy")
except PackageNotFoundError:  # running from a source tree, not installed
    _VERSION = "0+unknown"

from .core import HackRF, parse_freq
from .exceptions import HackRFError, HackRFValueError
from . import constants as C
from . import presets as P


# frequency parsing now lives in core.parse_freq (single source of truth, and
# the typed-exception version) so library callers share it. Imported above.


# ---- mode state file (mode persists across CLI invocations) ------------------
def _print_detect(det: dict[str, Any]) -> None:
    print("hackrfpy detect")
    print("-" * 40)
    if det["problem"] and not det["found"]:
        print(f"  {det['problem']}")
        return
    print(f"  boards found    : {det['count']}")
    if det["tools_version"]:
        print(f"  hackrf-tools    : {det['tools_version']}")
    if det["libhackrf_version"]:
        print(f"  libhackrf       : {det['libhackrf_version']}")
    for b in det["boards"]:
        tag = "HackRF" if b["is_hackrf"] else "UNCONFIRMED"
        print(f"  [{b['index']}] {tag}")
        print(f"      serial   : {b['serial']}")
        print(f"      name     : {b['name']}")
        print(f"      firmware : {b['firmware']}"
              + ("  (stale: <2021, streaming/-N may be unsupported)"
                 if b["firmware_stale"] else ""))
    if det["multiple"]:
        print("  ! multiple boards: select one with --serial <serial>")
    for w in det.get("warnings", []):
        print(f"  ! {w}")
    print(f"  ready           : {'yes' if det['ready'] else 'no'}")
    if det["problem"] and det["found"]:
        print(f"  note            : {det['problem']}")


def _state_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME",
                          os.path.join(os.path.expanduser("~"), ".config"))
    return os.path.join(base, C.STATE_DIR_NAME, C.STATE_FILE_NAME)


def read_mode() -> str:
    path = _state_path()
    try:
        with open(path) as f:
            for line in f:
                if line.strip().startswith("mode"):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return C.DEFAULT_MODE


def write_mode(mode: str) -> None:
    path = _state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(f'mode = "{mode}"\n')


# Subcommands whose only job is to relay to a device method with **flags.
def _add_common_rf(p: argparse.ArgumentParser,
                   freq_required: bool = True) -> None:
    p.add_argument("-f", "--frequency", type=parse_freq, required=freq_required,
                   help="center frequency (e.g. 433.92M, 1.09G, or Hz)")
    p.add_argument("-s", "--sample-rate", dest="sample_rate", type=parse_freq,
                   default=8e6, help="sample rate (default 8M)")
    p.add_argument("--force", action="store_true",
                   help="downgrade out-of-range rejects to warnings")
    p.add_argument("--print-cmd", dest="print_cmd", action="store_true",
                   help="print the hackrf_* command without running it")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--serial", help="select a board by serial number "
                   "(multi-board setups)")


def _add_loss_checks(p: argparse.ArgumentParser) -> None:
    p.add_argument("--buffer-stats", dest="buffer_stats", action="store_true",
                   help="count overruns (samples the board lost because the "
                   "computer fell behind) and print them")
    p.add_argument("--strict", action="store_true",
                   help="fail on overruns or a capture shorter than asked for "
                   "(implies --buffer-stats)")


def _parse_meta(items: Sequence[str]) -> dict[str, Any] | None:
    # KEY=VALUE pairs for the sidecar; VALUE is JSON if it parses (numbers,
    # true/false, lists), otherwise kept as text
    out: dict[str, Any] = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise HackRFValueError(f"--meta wants KEY=VALUE, got {item!r}")
        try:
            out[key] = json.loads(value)
        except ValueError:
            out[key] = value
    return out or None


def _loss_summary(stats: dict[str, Any] | None) -> str:
    if not stats:
        return ""
    n = stats.get("overruns")
    text = "overruns: unknown (tools too old)" if n is None else f"overruns: {n}"
    if stats.get("samples_requested") is not None:
        text = (f"{stats.get('samples_written')} of {stats['samples_requested']} "
                f"samples written, {text}")
    return text


_WINDOWS = os.name == "nt"
PASSTHROUGH = ("clock", "operacake", "debug")
_OWN_FLAGS = {"--print-cmd": 0, "-v": 0, "--verbose": 0, "--serial": 1,
              "--tools-dir": 1}


def _own_flag_len(token: str) -> int:
    # how many tokens one of hrf's own options takes up; 0 = not one of ours
    name, eq, _ = token.partition("=")
    if name not in _OWN_FLAGS or (eq and not _OWN_FLAGS[name]):
        return 0
    return 1 if eq else 1 + _OWN_FLAGS[name]


def _split_passthrough(argv: list[str]) -> list[str]:
    # For clock/operacake/debug, everything after hrf's own leading options
    # belongs to the tool, including things that look like options (-r, -o).
    # Insert "--" there so argparse doesn't try to read them as hrf's.
    # A leading -h is hrf's own help, which says how to get the tool's.
    i = 0
    while i < len(argv) and argv[i].partition("=")[0] == "--tools-dir":
        i += _own_flag_len(argv[i])
    if i >= len(argv) or argv[i] not in PASSTHROUGH:
        return argv
    j = i + 1
    while j < len(argv) and _own_flag_len(argv[j]):
        j += _own_flag_len(argv[j])
    if j < len(argv) and argv[j] not in ("--", "-h", "--help"):
        argv = argv[:j] + ["--"] + argv[j:]
    return argv


def _show(res: Any) -> None:
    # print a device-management tool's output (nothing on a dry run)
    if res is None:
        return
    out, err, _ = res
    if out:
        print(out, end="" if out.endswith("\n") else "\n")
    if err:
        print(err, end="" if err.endswith("\n") else "\n", file=sys.stderr)


def _check_flash_target(h: HackRF, firmware: str, what: str) -> None:
    # Before anything that writes firmware: the image exists, and it's
    # unambiguous which board gets it.
    if not os.path.isfile(firmware) or os.path.getsize(firmware) == 0:
        raise HackRFValueError(f"{what}: {firmware!r} is missing or empty")
    boards = h.detect().get("boards") or []
    if len(boards) > 1 and not h.serial:
        raise HackRFValueError(f"{what}: {len(boards)} boards are connected; "
                               f"pass --serial to choose one")


def _confirmed_flash(h: HackRF, args: argparse.Namespace, what: str) -> None:
    # the tools print nothing we can show until they finish, so say what's going on
    if args.print_cmd or not args.confirm:
        return                       # dry run, or the library is about to refuse
    _check_flash_target(h, args.firmware, what)
    print(f"[*] writing {args.firmware}; don't unplug the board. Ctrl-C is "
          f"ignored until it finishes.", file=sys.stderr)


def _run_until_interrupted(h: HackRF, proc: Any, args: argparse.Namespace,
                           started: datetime) -> None:
    # An open-ended capture hands back a running process. Keep it going until
    # Ctrl-C (or until hackrf_transfer stops by itself), stop it cleanly, then
    # do what a bounded capture does: counters and sidecar.
    print(f"[*] recording to {args.out}; press Ctrl-C to stop", file=sys.stderr)
    try:
        while proc.is_alive():
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    _, err, _ = proc.stop()
    use_b = args.buffer_stats or args.strict
    h._record_transfer_stats(err.decode(errors="replace"), expected=use_b)
    p = h.last_params or {}
    h._finish_file(args.out, p.get("freq", args.frequency),
                   p.get("sample_rate", args.sample_rate), p.get("lna", args.lna),
                   p.get("vga", args.vga), p.get("amp", args.amp),
                   p.get("baseband_bw", 0), use_b=use_b, strict=False,
                   samples_requested=None, started=started, sigmf=args.sigmf,
                   sha256=args.sigmf_sha256 is not False,
                   extra=_parse_meta(args.meta),
                   board=h._board_facts() if args.sigmf else {})
    size = os.path.getsize(args.out) // 2 if os.path.isfile(args.out) else 0
    print(f"[*] stopped: {size} samples in {args.out}", file=sys.stderr)


def _reader_gone(e: OSError) -> bool:
    # Writing to a pipe whose reader has left: EPIPE, except that the Windows C
    # runtime reports it as EINVAL.
    return (isinstance(e, BrokenPipeError)
            or (_WINDOWS and e.errno == errno.EINVAL))


def _rx_to_stdout(h: HackRF, args: argparse.Namespace) -> None:
    # Raw int8 I/Q on stdout, for piping. Goes through the library's stream
    # path, so on Windows the newline translation is undone first. Everything
    # else (warnings, counters) goes to stderr so the stream stays clean.
    if args.segment_secs:
        raise HackRFValueError("--segment writes numbered files, so it can't be "
                               "combined with -o -")
    n = args.num_samples
    if n is None and args.duration is not None:
        n = int(args.duration * args.sample_rate)
    if args.print_cmd:
        h.capture(args.frequency, args.sample_rate, to_stdout=True,
                  num_samples=n, lna=args.lna, vga=args.vga, amp=args.amp,
                  bias_tee=args.bias_tee, baseband_bw=args.baseband_bw,
                  print_cmd=True, buffer_stats=args.buffer_stats)
        return
    out = sys.stdout.buffer
    sent = 0
    closed = False          # the reader closed the pipe: their choice, not a loss
    with h.capture_stream(args.frequency, args.sample_rate, num_samples=n,
                          lna=args.lna, vga=args.vga, amp=args.amp,
                          bias_tee=args.bias_tee, baseband_bw=args.baseband_bw,
                          buffer_stats=args.buffer_stats or args.strict) as blocks:
        try:
            for iq in blocks:
                if n is not None and sent + len(iq) > n:
                    iq = iq[: n - sent]
                out.write(h.encode_iq(iq))
                sent += len(iq)
                if n is not None and sent >= n:
                    break
            out.flush()
        except OSError as e:
            if not _reader_gone(e):
                raise
            # the reader went away (e.g. `| head -c`): normal for a pipe
            closed = True
            try:
                sys.stdout = open(os.devnull, "w")
            except OSError:
                pass
        except KeyboardInterrupt:
            pass
    if args.buffer_stats or args.strict:
        print(_loss_summary(h.last_transfer_stats), file=sys.stderr)
        if closed:
            print(f"reader closed the pipe after {sent} samples", file=sys.stderr)
    if args.strict:
        n_ovr = (h.last_transfer_stats or {}).get("overruns")
        if n_ovr or (n is not None and sent < n and not closed):
            from .exceptions import HackRFDeviceError
            raise HackRFDeviceError(f"{sent} of {n} samples sent, overruns: {n_ovr}")


class HackRFCLI:
    def __init__(self, a: Sequence[str] | None = None) -> None:
        main_parser = argparse.ArgumentParser(prog="hrf", description="hackrfpy")
        main_parser.add_argument("--version", action="version",
                                 version=f"%(prog)s {_VERSION}")
        main_parser.add_argument("--tools-dir", dest="tools_dir",
                                 help="folder holding the hackrf_* tools, if "
                                 "they aren't on PATH (or set HACKRFPY_TOOLS_DIR)")
        sub = main_parser.add_subparsers(dest="subparser_name")

        # info
        sp = sub.add_parser("info", help="device + firmware info")
        sp.add_argument("--raw", action="store_true")
        sp.add_argument("-v", "--verbose", action="store_true")
        sp.add_argument("--print-cmd", dest="print_cmd", action="store_true")

        # detect
        sp = sub.add_parser("detect",
                            help="autodetect + identify connected HackRF(s)")
        sp.add_argument("-v", "--verbose", action="store_true")

        # doctor
        sp = sub.add_parser("doctor", help="environment / preflight check")
        sp.add_argument("--path", default=".", help="disk to check for capture")

        # mode
        sp = sub.add_parser("mode", help="get/set operating mode (rx|tx)")
        sp.add_argument("value", nargs="?", choices=C.MODES,
                        help="omit to print current mode")

        # rx / capture (-f optional HERE because --preset can supply it;
        # main() enforces that one of the two resolves a frequency)
        sp = sub.add_parser("rx", help="receive IQ to a file")
        _add_common_rf(sp, freq_required=False)
        sp.add_argument("-o", "--out", default="capture.iq",
                        help="file to write, or - for raw int8 I/Q on stdout "
                        "(for piping into another program)")
        sp.add_argument("-n", "--num-samples", dest="num_samples", type=int)
        sp.add_argument("-d", "--duration", type=float,
                        help="seconds; with neither -n nor -d, runs until Ctrl-C")
        sp.add_argument("-l", "--lna", type=int, default=16)
        sp.add_argument("-g", "--vga", type=int, default=20)
        sp.add_argument("-a", "--amp", action="store_true")
        sp.add_argument("--bias-tee", dest="bias_tee", action="store_true")
        sp.add_argument("--bw", dest="baseband_bw", type=parse_freq)
        sp.add_argument("--segment", dest="segment_secs", type=float,
                        help="rolling files of N seconds each")
        sp.add_argument("--no-sigmf", dest="sigmf", action="store_false")
        sp.add_argument("--preset", help="apply a band preset for freq/rate")
        _add_loss_checks(sp)
        sp.add_argument("--no-hash", dest="sigmf_sha256", action="store_false",
                        default=None, help="leave the sha256 out of the sidecar "
                        "(saves time on large files)")
        sp.add_argument("--meta", action="append", default=[],
                        metavar="KEY=VALUE", help="extra sidecar field, e.g. "
                        "--meta core:description='roof antenna'; repeatable")

        # tx
        sp = sub.add_parser("tx", help="transmit IQ from a file, or a CW "
                                       "test tone with --cw (TX mode only)")
        _add_common_rf(sp)
        sp.add_argument("source", nargs="?", default=None,
                        help="int8 I/Q file to transmit (omit with --cw)")
        sp.add_argument("--cw", action="store_true",
                        help="transmit a constant-wave test tone instead of "
                             "a file; requires -d/--duration")
        sp.add_argument("--cw-amplitude", dest="cw_amplitude", type=int,
                        default=64, help="CW DAC amplitude 0-127 (default 64, "
                                         "deliberately below full scale)")
        sp.add_argument("-x", "--txvga", type=int, default=20)
        sp.add_argument("-a", "--amp", action="store_true")
        sp.add_argument("--bias-tee", dest="bias_tee", action="store_true")
        sp.add_argument("--bw", dest="baseband_bw", type=parse_freq)
        sp.add_argument("-R", "--repeat", action="store_true")
        sp.add_argument("-n", "--num-samples", dest="num_samples", type=int)
        sp.add_argument("-d", "--duration", type=float)
        sp.add_argument("--max-duration", dest="max_duration", type=float,
                        help="hard time cap (s), enforced even for --repeat")

        # sweep
        sp = sub.add_parser("sweep", help="spectrum sweep (CSV to stdout)")
        sp.add_argument("--f-min", dest="f_min", type=parse_freq, required=True)
        sp.add_argument("--f-max", dest="f_max", type=parse_freq, required=True)
        sp.add_argument("-w", "--bin-width", dest="bin_width", type=parse_freq)
        sp.add_argument("-l", "--lna", type=int, default=16)
        sp.add_argument("-g", "--vga", type=int, default=20)
        sp.add_argument("-a", "--amp", action="store_true")
        sp.add_argument("-1", "--one-shot", dest="one_shot", action="store_true")
        sp.add_argument("-N", "--num-sweeps", dest="num_sweeps", type=int)
        sp.add_argument("-o", "--out", default=None,
                        help="write via hackrf_sweep -r FILE instead of "
                             "parsing to stdout (required for -B / -I)")
        sp.add_argument("-B", "--binary", action="store_true",
                        help="raw binary bins (unparsed passthrough)")
        sp.add_argument("-I", "--inverse-fft", dest="inverse_fft",
                        action="store_true",
                        help="inverse FFT binary output (unparsed passthrough)")
        sp.add_argument("--force", action="store_true")
        sp.add_argument("--print-cmd", dest="print_cmd", action="store_true")
        sp.add_argument("-v", "--verbose", action="store_true")
        sp.add_argument("--serial", help="select a board by serial number")

        # monitor
        sp = sub.add_parser("monitor", help="power over time on several "
                                            "frequencies via one sweep")
        sp.add_argument("freqs", nargs="+", type=parse_freq,
                        help="frequencies to watch (parse_freq notation)")
        sp.add_argument("--span", type=parse_freq, default=2e6,
                        help="sweep margin around watched freqs (default 2M)")
        sp.add_argument("-d", "--duration", type=float, default=None,
                        help="seconds to run (default: until Ctrl-C)")
        sp.add_argument("-l", "--lna", type=int, default=16)
        sp.add_argument("-g", "--vga", type=int, default=20)
        sp.add_argument("-a", "--amp", action="store_true")
        sp.add_argument("--force", action="store_true")
        sp.add_argument("-v", "--verbose", action="store_true")
        sp.add_argument("--serial", help="select a board by serial number")

        # scan
        sp = sub.add_parser("scan", help="capture IQ at several frequencies; "
                                         "print power per frequency")
        sp.add_argument("freqs", nargs="+", type=parse_freq,
                        help="frequencies to visit (parse_freq notation)")
        sp.add_argument("-s", "--sample-rate", dest="sample_rate",
                        type=parse_freq, default=8e6)
        sp.add_argument("-n", "--num-samples", dest="num_samples", type=int,
                        default=262144)
        sp.add_argument("-l", "--lna", type=int, default=16)
        sp.add_argument("-g", "--vga", type=int, default=20)
        sp.add_argument("-a", "--amp", action="store_true")
        sp.add_argument("--bias-tee", dest="bias_tee", action="store_true")
        sp.add_argument("--bw", dest="baseband_bw", type=parse_freq)
        sp.add_argument("--force", action="store_true")
        sp.add_argument("-v", "--verbose", action="store_true")
        sp.add_argument("--serial", help="select a board by serial number")
        _add_loss_checks(sp)

        # ---- device management ----
        # clock/operacake/debug pass their options straight to the tool;
        # hrf's own options must come first (see _split_passthrough)
        for tool, what in (("clock", "hackrf_clock: clock input/output settings"),
                           ("operacake", "hackrf_operacake: Opera Cake antenna "
                            "switching (no options: list boards)"),
                           ("debug", "hackrf_debug: read/write chip registers "
                            "(advanced)")):
            sp = sub.add_parser(tool, help=what, description=(
                f"{what}. Options after hrf's own (--serial, --print-cmd, -v) "
                f"go to hackrf_{tool} unchanged; `hrf {tool} -- -h` shows its "
                f"help."))
            sp.add_argument("tool_args", nargs="*", help=argparse.SUPPRESS)
            sp.add_argument("--print-cmd", dest="print_cmd", action="store_true")
            sp.add_argument("-v", "--verbose", action="store_true")
            sp.add_argument("--serial", help="select a board by serial number")

        sp = sub.add_parser("spiflash", help="read, write or reset the board's "
                            "firmware flash (write is dangerous)")
        fl = sp.add_subparsers(dest="flash_action", required=True)
        f = fl.add_parser("read", help="copy the firmware flash to a file (safe)")
        f.add_argument("out")
        f.add_argument("-l", "--length", type=int, help="bytes to read")
        f = fl.add_parser("reset", help="reboot the board")
        f = fl.add_parser("write", help="write firmware to flash: can BRICK the "
                          "board if interrupted or given a bad image")
        f.add_argument("firmware", help="firmware .bin from a hackrf release")
        f.add_argument("--confirm", action="store_true",
                       help="required: you have a verified image and stable power")
        for f in fl.choices.values():
            f.add_argument("--print-cmd", dest="print_cmd", action="store_true")
            f.add_argument("-v", "--verbose", action="store_true")
            f.add_argument("--serial", help="select a board by serial number")

        sp = sub.add_parser("cpldjtag", help="program CPLD firmware (dangerous; "
                            "only needed for old firmware)")
        sp.add_argument("firmware", help="CPLD .xsvf image")
        sp.add_argument("--confirm", action="store_true",
                        help="required: you are certain")
        sp.add_argument("--print-cmd", dest="print_cmd", action="store_true")
        sp.add_argument("-v", "--verbose", action="store_true")
        sp.add_argument("--serial", help="select a board by serial number")

        # presets
        sp = sub.add_parser("presets", help="list band presets")

        # --tools-dir is accepted after the subcommand too (hrf rx --tools-dir
        # ...); SUPPRESS keeps a value given before the subcommand
        for p in (*sub.choices.values(), *fl.choices.values()):
            p.add_argument("--tools-dir", dest="tools_dir",
                           default=argparse.SUPPRESS, help=argparse.SUPPRESS)

        self.args = main_parser.parse_args(_split_passthrough(
            list(sys.argv[1:] if a is None else a)))
        self._parser = main_parser

    def getArgs(self) -> argparse.Namespace:
        return self.args

    def _make_device(self, args: argparse.Namespace) -> HackRF:
        extra: dict[str, Any] = {}
        if getattr(args, "tools_dir", None):
            extra["tools_dir"] = args.tools_dir
        h = HackRF(verbose=getattr(args, "verbose", False),
                   serial=getattr(args, "serial", None), **extra)
        h.allow_out_of_spec = getattr(args, "force", False)
        # restore persisted mode so rx/tx/sweep honor it across invocations
        h.restore_mode(read_mode())
        return h

    def main(self, args: argparse.Namespace) -> None:
        name = args.subparser_name
        if name is None:
            self._parser.print_help()
            return

        if name == "presets":
            for k, v in sorted(P.load_presets().items()):
                print(f"  {k:10} {v.get('desc','')}")
            return

        if name == "mode":
            if args.value is None:
                print(read_mode())
            else:
                h = HackRF()
                h.restore_mode(read_mode())  # so the banner fires only on a
                h.set_mode(args.value)       # real rx -> tx switch
                write_mode(args.value)
            return

        h = self._make_device(args)

        if name == "info":
            res = h.info(raw=args.raw, print_cmd=args.print_cmd)
            if not args.print_cmd:
                print(res)

        elif name == "detect":
            det = h.detect()
            _print_detect(det)
            # exit non-zero when not ready, so `hrf detect && hrf rx ...` works
            if not det["ready"]:
                sys.exit(1)

        elif name == "doctor":
            report = h.doctor(capture_path=args.path)
            if report["problems"]:
                sys.exit(1)   # make preflight usable in `doctor && capture`

        elif name == "rx":
            if getattr(args, "preset", None):
                pre = P.get_preset(args.preset)
                if args.frequency is None:
                    args.frequency = pre.get("center") or pre.get("f_min")
                args.sample_rate = pre.get("sample_rate", args.sample_rate)
            if args.frequency is None:
                raise HackRFValueError(
                    "rx needs a frequency: pass -f/--frequency or --preset")
            if args.out == "-":
                _rx_to_stdout(h, args)
                return
            open_ended = (args.num_samples is None and args.duration is None
                          and not args.segment_secs)
            started = datetime.now(timezone.utc)
            res = h.capture(args.frequency, args.sample_rate, out=args.out,
                            num_samples=args.num_samples, duration=args.duration,
                            lna=args.lna, vga=args.vga, amp=args.amp,
                            bias_tee=args.bias_tee, baseband_bw=args.baseband_bw,
                            sigmf=args.sigmf, segment_secs=args.segment_secs,
                            print_cmd=args.print_cmd,
                            buffer_stats=args.buffer_stats, strict=args.strict,
                            sigmf_sha256=args.sigmf_sha256,
                            sigmf_extra=_parse_meta(args.meta))
            if open_ended and res is not None:
                _run_until_interrupted(h, res, args, started)
            if not args.print_cmd and (args.buffer_stats or args.strict):
                print(_loss_summary(h.last_transfer_stats), file=sys.stderr)

        elif name == "tx":
            if args.cw and args.source:
                raise HackRFValueError("--cw and a source file are mutually "
                                       "exclusive")
            if args.cw:
                if not args.duration and not args.print_cmd:
                    raise HackRFValueError(
                        "tx --cw requires -d/--duration: a CW carrier with "
                        "no time bound is exactly the orphan-transmitter "
                        "risk the library exists to prevent")
                h.transmit_cw(args.frequency, args.sample_rate,
                              amplitude=args.cw_amplitude, txvga=args.txvga,
                              amp=args.amp, bias_tee=args.bias_tee,
                              baseband_bw=args.baseband_bw,
                              duration=args.duration,
                              max_duration=args.max_duration,
                              print_cmd=args.print_cmd)
                return
            if not args.source:
                raise HackRFValueError("tx needs a source file (or --cw)")
            if (args.repeat and args.num_samples is None and not args.duration
                    and not args.max_duration and not args.print_cmd):
                raise HackRFValueError(
                    "tx -R needs --max-duration (or -d / -n): a repeating "
                    "transmit with no time bound is exactly the "
                    "orphan-transmitter risk the library exists to prevent")
            h.transmit(args.frequency, args.sample_rate, args.source,
                       txvga=args.txvga, amp=args.amp, bias_tee=args.bias_tee,
                       baseband_bw=args.baseband_bw, repeat=args.repeat,
                       num_samples=args.num_samples, duration=args.duration,
                       max_duration=args.max_duration,
                       print_cmd=args.print_cmd)

        elif name == "sweep":
            if (args.binary or args.inverse_fft) and not args.out:
                raise HackRFValueError(
                    "-B / -I produce unparsed binary that cannot go to the "
                    "CSV stdout path; pass -o/--out FILE")
            if args.out:
                h.sweep_to_file(args.f_min, args.f_max, args.out,
                                binary=args.binary,
                                inverse_fft=args.inverse_fft,
                                bin_width=args.bin_width, lna=args.lna,
                                vga=args.vga, amp=args.amp,
                                one_shot=args.one_shot,
                                num_sweeps=args.num_sweeps,
                                print_cmd=args.print_cmd)
                return
            gen = h.sweep(args.f_min, args.f_max, bin_width=args.bin_width,
                          lna=args.lna, vga=args.vga, amp=args.amp,
                          one_shot=args.one_shot, num_sweeps=args.num_sweeps,
                          print_cmd=args.print_cmd)
            if gen is not None:
                # CSV to stdout, as documented -- same shape hackrf_sweep
                # emits, so it round-trips through parse_sweep_line and pipes
                # cleanly into other tools.
                for row in gen:
                    print(", ".join(
                        [row["date"], row["time"],
                         str(row["hz_low"]), str(row["hz_high"]),
                         f"{row['bin_width']:.2f}", str(row["num_samples"])]
                        + [f"{d:.2f}" for d in row["db"]]))

        elif name == "monitor":
            def _print_update(update: dict[float, Any]) -> None:
                for f, db in sorted(update.items()):
                    val = "--" if db is None else f"{db:.1f}"
                    print(f"{f/1e6:.3f} MHz  {val} dB", flush=True)
            h.monitor_frequencies(list(args.freqs), span_hz=args.span,
                                  duration=args.duration,
                                  on_update=_print_update, lna=args.lna,
                                  vga=args.vga, amp=args.amp)

        elif name in PASSTHROUGH:
            tool_args = list(args.tool_args)
            if name == "operacake" and not tool_args:
                tool_args = ["-l"]
            _show(getattr(h, name)(*tool_args, print_cmd=args.print_cmd))

        elif name == "spiflash":
            if args.flash_action == "read":
                _show(h.spiflash_read(args.out, args.length,
                                      print_cmd=args.print_cmd))
            elif args.flash_action == "reset":
                _show(h.spiflash_reset(print_cmd=args.print_cmd))
            else:
                _confirmed_flash(h, args, "spiflash write")
                _show(h.spiflash_write(args.firmware, confirm=args.confirm,
                                       print_cmd=args.print_cmd))

        elif name == "cpldjtag":
            _confirmed_flash(h, args, "cpldjtag")
            _show(h.cpldjtag(args.firmware, confirm=args.confirm,
                             print_cmd=args.print_cmd))

        elif name == "scan":
            checks = args.buffer_stats or args.strict
            if checks:
                # print as each frequency finishes, while its counts are current
                def _show_scan(f: float, iq: Any) -> None:
                    print(f"{f/1e6:.3f} MHz  {h.power_dbfs(iq):.1f} dBFS  "
                          f"{_loss_summary(h.last_transfer_stats)}")
                h.scan_frequencies(list(args.freqs), args.sample_rate,
                                   args.num_samples, lna=args.lna, vga=args.vga,
                                   amp=args.amp, bias_tee=args.bias_tee,
                                   baseband_bw=args.baseband_bw,
                                   on_capture=_show_scan,
                                   buffer_stats=args.buffer_stats,
                                   strict=args.strict)
                return
            results = h.scan_frequencies(list(args.freqs), args.sample_rate,
                                         args.num_samples, lna=args.lna,
                                         vga=args.vga, amp=args.amp,
                                         bias_tee=args.bias_tee,
                                         baseband_bw=args.baseband_bw)
            for f in args.freqs:
                iq = (results or {}).get(f)
                if iq is None or not len(iq):
                    print(f"{f/1e6:.3f} MHz  --")
                else:
                    print(f"{f/1e6:.3f} MHz  {h.power_dbfs(iq):.1f} dBFS")


def main() -> None:
    app = HackRFCLI()
    try:
        app.main(app.getArgs())
    except HackRFError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(e.exit_code)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
