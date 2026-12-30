#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy
#   'src/hackrfpy/_commands/device.py'
#
#   DeviceMixin: the device-management commands other wrappers tend to drop
#   (clock, spiflash, operacake, cpldjtag, debug), plus the `doctor` preflight.
#   spiflash writes firmware and can BRICK the board, so it is heavily guarded:
#   it refuses unless confirm=True is passed explicitly.
#
#   Author(s): <you>
##--------------------------------------------------------------------\

from __future__ import annotations

import re
import shutil
from typing import Any

from .. import constants as C
from .._host import HostOps
from ..exceptions import HackRFDeviceError, HackRFValueError


class DeviceMixin(HostOps):
    # ---- clock ----
    def clock(self, *args: Any, print_cmd: bool = False) -> Any:
        """Passthrough to hackrf_clock with the given arguments."""
        argv = ["clock"] + list(args)
        return self._run(argv, mode="blocking", text=True, print_cmd=print_cmd)

    def clkin_detected(self) -> bool:
        """Is there a clock signal at the CLKIN connector? (hackrf_clock -i)

        Needs hackrf-tools 2022.09.1 or newer.
        """
        # not --clkin: up to 2026.01 the long form wants an argument by mistake
        out = self.clock("-i")[0]
        m = re.search(r"CLKIN status: (no )?clock signal detected", out)
        if m is None:
            raise HackRFDeviceError(
                f"hackrf_clock did not report the CLKIN status: {out.strip()[:200]}")
        return m[1] is None

    def set_clkout(self, on: bool, print_cmd: bool = False) -> Any:
        """Switch the 10 MHz clock output on or off (hackrf_clock -o)."""
        return self.clock("-o", 1 if on else 0, print_cmd=print_cmd)

    def set_p1(self, signal: str, print_cmd: bool = False) -> Any:
        """Choose what HackRF Pro's P1 connector carries (hackrf_clock -1).

        One of clkin (default), trigger_in, trigger_out, p22_clkin, pps_out,
        aux_clk1, aux_clk2, off.
        """
        return self._set_port("-1", signal, C.P1_SIGNALS, print_cmd)

    def set_p2(self, signal: str, print_cmd: bool = False) -> Any:
        """Choose what HackRF Pro's P2 connector carries (hackrf_clock -2).

        One of clkout (default), trigger_in, trigger_out.
        """
        return self._set_port("-2", signal, C.P2_SIGNALS, print_cmd)

    def _set_port(self, option: str, signal: str, known: tuple[str, ...],
                  print_cmd: bool) -> Any:
        if signal not in known:
            raise HackRFValueError(f"signal must be one of {known}, got {signal!r}")
        return self.clock(option, signal, print_cmd=print_cmd)

    # ---- hackrf_biast: antenna power outside a capture or transmit ----
    def bias_tee_power(self, on: bool, print_cmd: bool = False) -> Any:
        """Switch antenna port power by itself (hackrf_biast -b).

        For a capture, sweep or transmit use their bias_tee option instead: it
        switches the power off again. False is always safe. True puts 3.0 to
        3.3 V on the antenna connector; whether that is at once or only when
        the board next receives or transmits depends on its firmware, so
        measure before you rely on it. Needs hackrf-tools 2024.02.1 or newer.
        """
        if on and not print_cmd:
            self.warn("antenna power switched ON by hackrf_biast: "
                      "bias_tee_reset() switches it off")
        return self._run(["biast", "-b", 1 if on else 0], text=True,
                         print_cmd=print_cmd)

    def bias_tee_rules(self, *, rx: str | None = None, tx: str | None = None,
                       off: str | None = None, confirm: bool = False,
                       print_cmd: bool = False) -> Any:
        """Set what the board does with antenna power by itself (hackrf_biast).

        For each of rx, tx and off (idle): "on" or "off" to switch the power so
        whenever the board enters that state, "leave" not to touch it, None to
        keep the current rule. The board starts with leave, leave, off.

        The rules live in the board until it is reset or unplugged. They apply to
        EVERY program, and "on" wins over bias_tee=False here. That is why "on"
        requires confirm=True. bias_tee_reset() undoes it.
        """
        rules = {"-r": rx, "-t": tx, "-o": off}
        for v in rules.values():
            if v not in (None, "on", "off", "leave"):
                raise HackRFValueError(
                    f"a rule is 'on', 'off' or 'leave', got {v!r}")
        # switching off is what makes the power end with the program using it
        lasting = "on" in rules.values() or off == "leave"
        if not any(rules.values()):
            raise HackRFValueError("give at least one of rx, tx and off")
        if lasting and not confirm and not print_cmd:
            raise HackRFValueError(
                "this rule can put DC on the antenna connector without being "
                "asked again, for any program, until the board is reset or "
                "unplugged. Pass confirm=True if whatever is connected can "
                "take it.")
        if lasting and not print_cmd:
            self.warn("the board may now power the antenna port by itself; "
                      "bias_tee_reset() or unplugging it ends that")
        argv: list[Any] = ["biast"]
        for option, v in rules.items():
            argv += [option, v] if v else []
        return self._run(argv, text=True, print_cmd=print_cmd)

    def bias_tee_reset(self, print_cmd: bool = False) -> Any:
        """Antenna power off, and the board's own rules back to normal.

        hackrf_biast -b 0 -R. Always safe; use it if a program was killed with
        the power on. Needs hackrf-tools 2024.02.1 or newer.
        """
        return self._run(["biast", "-b", 0, "-R"], text=True,
                         print_cmd=print_cmd)

    # ---- operacake antenna switch ----
    def operacake(self, *args: Any, print_cmd: bool = False) -> Any:
        """Passthrough to hackrf_operacake with the given arguments."""
        argv = ["operacake"] + list(args)
        return self._run(argv, mode="blocking", text=True, print_cmd=print_cmd)

    def operacake_list(self) -> Any:
        """List attached Opera Cake boards (hackrf_operacake -l)."""
        return self.operacake("-l")

    # ---- cpld jtag (CPLD firmware) ----
    def cpldjtag(self, firmware: str, *, confirm: bool = False,
                 print_cmd: bool = False) -> Any:
        """Program CPLD firmware (DANGEROUS; requires confirm=True)."""
        if not confirm and not print_cmd:
            raise HackRFValueError(
                "cpldjtag flashes the CPLD and can brick the board. "
                "Pass confirm=True if you are certain.")
        return self._run(["cpldjtag", "-x", firmware], mode="blocking",
                         text=True, print_cmd=print_cmd, uninterruptible=True)

    # ---- spiflash (firmware) ----
    def spiflash_write(self, firmware: str, *, confirm: bool = False,
                       address: int = 0, reset: bool = False,
                       skip_compatibility_check: bool = False,
                       print_cmd: bool = False) -> Any:
        """Write SPI flash firmware (MOST DANGEROUS; requires confirm=True).

        A bad image can brick the board until DFU recovery. print_cmd dry-runs
        without the confirm gate. Ctrl-C does not stop a write in progress.

        reset=True reboots into the new firmware afterwards. address is where to
        write to; firmware goes to 0. skip_compatibility_check=True (-i) lets
        through an image that is not for this board, the surest way to brick it.
        """
        # Writing firmware. The single most dangerous operation in the library.
        if not confirm and not print_cmd:
            raise HackRFValueError(
                "spiflash_write flashes device firmware and can BRICK the "
                "board if interrupted or given a bad image. Pass confirm=True "
                "only with a verified firmware .bin and stable power.")
        argv: list[Any] = ["spiflash", "-w", firmware]
        if address:
            argv += ["-a", int(address)]
        if skip_compatibility_check:
            argv += ["-i"]
            self.warn("hackrf_spiflash will NOT check that this image is for "
                      "this board")
        if reset:
            argv += ["-R"]
        return self._run(argv, mode="blocking",
                         text=True, print_cmd=print_cmd, uninterruptible=True)

    def spiflash_read(self, out: str, length: int | None = None,
                      print_cmd: bool = False, *, address: int = 0) -> Any:
        """Read SPI flash contents to a file (safe, read-only)."""
        argv: list[Any] = ["spiflash", "-r", out]
        if address:
            argv += ["-a", int(address)]
        if length is not None:
            argv += ["-l", int(length)]
        return self._run(argv, mode="blocking", text=True, print_cmd=print_cmd)

    def spiflash_status(self) -> dict[str, int]:
        """Read the flash chip's status registers (hackrf_spiflash -s -v).

        Read-only. Returns the bits by name: SRP0, SEC, TB, BP, WEL, Busy, SUS,
        CMP, LB, Res, QE, SRP1. BP other than 0 means the flash is write
        protected.
        """
        out = self._run(["spiflash", "-s", "-v"], text=True)[0]
        return {k: int(v, 16) for k, v in
                re.findall(r"^(\w+)\t([0-9a-f]+)\s*$", out, re.M)}

    def spiflash_clear_status(self, *, confirm: bool = False,
                              print_cmd: bool = False) -> Any:
        """Clear the flash chip's status registers (requires confirm=True).

        hackrf_spiflash -c. This takes write protection off the firmware; only
        needed if a write fails because of it.
        """
        if not confirm and not print_cmd:
            raise HackRFValueError(
                "spiflash_clear_status takes write protection off the firmware "
                "flash. Pass confirm=True if you are certain.")
        return self._run(["spiflash", "-c"], text=True, print_cmd=print_cmd,
                         uninterruptible=True)

    def spiflash_reset(self, print_cmd: bool = False) -> Any:
        """Reset the device (hackrf_spiflash -R)."""
        return self._run(["spiflash", "-R"], mode="blocking", text=True,
                         print_cmd=print_cmd)

    # ---- debug register access ----
    def debug(self, *args: Any, print_cmd: bool = False) -> Any:
        """Passthrough to hackrf_debug with the given arguments."""
        argv = ["debug"] + list(args)
        return self._run(argv, mode="blocking", text=True, print_cmd=print_cmd)

    # =================================================================
    # preflight: environment / readiness check
    # (was 'doctor' -- kept as an alias below for the familiar CLI verb)
    # =================================================================
    def preflight(self, capture_path: str = ".",
                  show: bool = True) -> dict[str, Any]:
        """Check tools, board, free disk, and mode; return a structured report.

        Raises only on hard environment failures; problems are listed in the
        report so `doctor && capture` workflows can gate on them. show=False
        returns it without printing.
        """
        # Checks tooling, board presence, free disk, and reports the active
        # mode. Returns a structured report; raises only on hard environment
        # failures the user must fix.
        report: dict[str, Any] = {"tools": {}, "boards": [], "mode": self.mode,
                  "tool_version": None, "disk_free_bytes": None,
                  "features": {}, "problems": []}

        # 1. tools on PATH (or tools_dir). Only the CORE tools (info,
        #    transfer, sweep) count as problems -- a box without operacake or
        #    spiflash is perfectly capture-ready, and flagging them broke the
        #    documented `doctor && capture` exit-code pattern on minimal
        #    Windows installs that ship only the core binaries.
        for key, name in C.TOOLS.items():
            try:
                report["tools"][name] = self.resolve(key)
            except HackRFDeviceError:
                report["tools"][name] = None
                if key in C.CORE_TOOLS:
                    report["problems"].append(f"missing core binary: {name}")

        # 2. board enumeration via hackrf_info (only if present)
        if report["tools"].get(C.TOOLS["info"]):
            try:
                out, err, _ = self._run(["info"], mode="blocking", text=True)
                parsed = self.parse_info(out)
                report["boards"] = parsed.get("boards", [])
                # version skew is the main fragility of the subprocess
                # approach: '-r -' stdout and 'sweep -N' need modern tools.
                lib = parsed.get("library", {})
                report["tool_version"] = lib.get("hackrf_info_version")
                m = re.match(r"(\d{4})", report["tool_version"] or "")
                if m and int(m.group(1)) < 2021:
                    report["problems"].append(
                        f"hackrf-tools {report['tool_version']} predates "
                        f"2021; '-r -' streaming and 'sweep -N' may be "
                        f"unsupported -- please upgrade")
                if not report["boards"]:
                    report["problems"].append(
                        "no HackRF board detected (check USB / permissions)")
                elif not any(b.get("board_id_number") or b.get("firmware_version")
                             for b in report["boards"]):
                    report["problems"].append(self._open_failure(err))
            except HackRFDeviceError as e:
                report["problems"].append(str(e))

        # 2b. feature probe: derive capability flags from the firmware version
        #     (reliable year) and tools version. See features().
        fw = None
        if report["boards"]:
            fw = report["boards"][0].get("firmware_version")
        report["features"] = self.features(report.get("tool_version"), fw)

        # 3. disk
        try:
            report["disk_free_bytes"] = shutil.disk_usage(capture_path).free
        except OSError as e:
            report["problems"].append(f"cannot stat disk at {capture_path}: {e}")

        if show:
            self._print_preflight(report)
        return report

    # doctor: familiar alias for preflight (brew/flutter-style verb). The CLI
    # still exposes `hrf doctor`; the honest method name is preflight().
    def doctor(self, capture_path: str = ".",
               show: bool = True) -> dict[str, Any]:
        """Alias of preflight()."""
        return self.preflight(capture_path=capture_path, show=show)

    def features(self, tool_version: str | None = None,
                 firmware_version: str | None = None) -> dict[str, Any]:
        """Map tools/firmware version strings to capability flags.

        The tools version decides if it has a year in it. It is often a git
        hash, and then the firmware version (e.g. '2024.02.1') is used.
        """
        # Map version strings -> capability flags. The tools version is often a
        # git tag (e.g. "git-b1dbb47") with no parseable year. If nothing is
        # passed, probe the device once and use both. Table-driven + pure, so
        # unit-testable without hardware.
        if tool_version is None and firmware_version is None:
            try:
                parsed = self.parse_info(
                    self._run(["info"], mode="blocking", text=True)[0])
                tool_version = (parsed.get("library", {})
                                .get("hackrf_info_version"))
                boards = parsed.get("boards", [])
                if boards:
                    firmware_version = boards[0].get("firmware_version")
            except HackRFDeviceError:
                pass

        # These are options of the TOOLS, so their version decides when it has a
        # year; the firmware's stands in for it otherwise.
        # A "git-" build is a from-source build, which is current by
        # definition -- treat it as modern rather than merely "unknown".
        def _year(v: str | None) -> int | None:
            m = re.match(r"(\d{4})", v or "")
            return int(m.group(1)) if m else None

        year = _year(tool_version) or _year(firmware_version)
        is_git = ((tool_version or "").startswith("git-")
                  or (firmware_version or "").startswith("git-"))
        # known if we have a real year OR it's an identifiable git build
        known = year is not None or is_git
        modern = is_git or year is None or year >= 2021
        return {
            "tool_version": tool_version,
            "firmware_version": firmware_version,
            "version_known": known,
            "is_git_build": is_git,
            "stdout_streaming": modern,                    # rx -r - / sweep
            "sweep_num_sweeps": modern,                    # sweep -N
            "bias_tee": is_git or year is None or year >= 2018,  # -p
        }

    def _print_preflight(self, r: dict[str, Any]) -> None:
        print("hackrfpy preflight")
        print("-" * 40)
        for name, path in r["tools"].items():
            print(f"  {'OK ' if path else 'XX '} {name:18} "
                  f"{path or 'NOT FOUND'}")
        if r.get("tool_version"):
            print(f"  tools version   : {r['tool_version']}")
        feats = r.get("features", {})
        if feats and not feats.get("stdout_streaming", True):
            print("  ! stdout streaming (rx -r - / capture_array) unsupported "
                  "by this tools version")
        print(f"  boards detected : {len(r['boards'])}")
        for b in r["boards"]:
            sn = b.get("serial_number", b.get("serial", "?"))
            print(f"      - {sn}")
        if r["disk_free_bytes"] is not None:
            print(f"  free disk       : {r['disk_free_bytes']/1e9:.1f} GB")
        print(f"  active mode     : {r['mode']}")
        if r["problems"]:
            print("  problems:")
            for p in r["problems"]:
                print(f"      ! {p}")
        else:
            print("  no problems found")
