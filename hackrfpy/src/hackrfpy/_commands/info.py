#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy
#   'src/hackrfpy/_commands/info.py'
#
#   InfoMixin: hackrf_info wrapper. The clean request/response case -- run the
#   binary, capture stdout text, parse to a dict. Mixin only; assumes the host
#   HackRF class provides _run, print_message, and mode state.
#
#   Author(s): <you>
##--------------------------------------------------------------------\

from __future__ import annotations

import re
from typing import Any

from .._host import HostOps


class InfoMixin(HostOps):
    def info(self, raw: bool = False,
             print_cmd: bool = False) -> dict[str, Any] | str | None:
        """Run hackrf_info; return a parsed dict (or raw text with raw=True)."""
        # Returns a parsed dict by default, or the raw text if raw=True.
        if print_cmd:
            self._run(["info"], mode="blocking", print_cmd=True)
            return None
        out, err, rc = self._run(["info"], mode="blocking", text=True)
        self.print_message(f"[*] mode: {self.mode}")
        if raw:
            return out
        return self.parse_info(out)

    def get_info(self) -> dict[str, Any] | str | None:
        """Alias of info()."""
        # alias
        return self.info()

    def detect(self) -> dict[str, Any]:
        """Detect and identify attached boards (the serial-port-scan analog).

        Returns a dict with ready (bool), boards (list of per-board dicts),
        tools_version, and problem (actionable message when not ready).
        """
        # Hardware autodetection + identification, the HackRF analog of a
        # serial-port scan. The HackRF is NOT a serial device -- there are no
        # COM ports to walk -- so "detection" means: run hackrf_info, confirm
        # each enumerated board is actually a HackRF, and report identity +
        # firmware. Never raises for "no board"; that is a normal result the
        # caller inspects. Raises HackRFDeviceError only if hackrf_info itself
        # cannot run (missing binary).
        #
        # Returns a dict:
        #   {
        #     "found": bool,         # at least one board enumerated
        #     "ready": bool,         # >=1 CONFIRMED HackRF + usable tooling
        #     "count": int,
        #     "boards": [ {index, serial, name, firmware, is_hackrf,
        #                  firmware_stale}, ... ],
        #     "tools_version": str|None,
        #     "libhackrf_version": str|None,
        #     "multiple": bool,      # >1 board -> disambiguate with serial=
        #     "problem": str|None,
        #   }
        from ..exceptions import HackRFDeviceError
        result: dict[str, Any] = {"found": False, "ready": False, "count": 0, "boards": [],
                  "tools_version": None, "libhackrf_version": None,
                  "multiple": False, "warnings": [], "problem": None}
        try:
            # check=False: with no board attached, Linux hackrf_info exits 1
            # AFTER printing its version lines and the reason to STDOUT
            # (stderr empty). Raising on the exit code threw all of that
            # away -- tools_version came back None and problem was blank.
            # Parse whatever it printed; the exit code is not the signal here.
            out, err, _ = self._run(["info"], mode="blocking", text=True,
                                    check=False)
        except HackRFDeviceError as e:
            # hackrf_info couldn't run at all (binary missing). Surface it as a
            # problem rather than raising, so detect() is always safe to call.
            result["problem"] = str(e)
            return result

        parsed = self.parse_info(out)
        lib = parsed.get("library", {})
        result["tools_version"] = lib.get("hackrf_info_version")
        result["libhackrf_version"] = lib.get("libhackrf_version")
        # device-emitted free-text warnings, e.g. "There are N other devices
        # on the same USB bus. You may have problems at high sample rates."
        result["warnings"] = parsed.get("warnings", [])

        boards = parsed.get("boards", [])
        result["count"] = len(boards)
        result["found"] = len(boards) > 0
        result["multiple"] = len(boards) > 1

        for b in boards:
            board_id = b.get("board_id_number", "")
            # "Board ID Number: 2 (HackRF One)" -> confirm it's a HackRF
            is_hackrf = "hackrf" in board_id.lower()
            fw = b.get("firmware_version", "")
            m = re.match(r"(\d{4})", fw or "")
            stale = bool(m and int(m.group(1)) < 2021)
            result["boards"].append({
                "index": b.get("index"),
                "serial": b.get("serial_number"),
                "name": board_id or None,
                "firmware": fw or None,
                "is_hackrf": is_hackrf,
                "firmware_stale": stale,
                "hardware_revision": b.get("hardware_revision"),
                "opera_cakes": b.get("opera_cakes", []),
                "self_test_failures": b.get("self_test", []),
            })

        # ready = at least one confirmed HackRF present
        result["ready"] = any(bd["is_hackrf"] for bd in result["boards"])
        if result["found"] and not result["ready"]:
            result["problem"] = self._open_failure(err)
        elif not result["found"]:
            # prefer the tool's own words when it stated a reason
            stated = next((ln.strip() for ln in out.splitlines()
                           if ln.strip().lower().startswith("no hackrf")), None)
            result["problem"] = (f"{stated} (check USB / drivers)" if stated
                                 else "no HackRF board detected "
                                      "(check USB / drivers)")
        return result

    @staticmethod
    def _open_failure(stderr: str) -> str:
        # hackrf_info lists a board it cannot open, says why on stderr, and
        # still exits 0
        why = next((ln.strip() for ln in stderr.splitlines()
                    if "hackrf_open() failed" in ln), None)
        if why is None:
            return "a USB device was enumerated but did not identify as a HackRF"
        return (f"the board could not be opened: another program is using it, "
                f"or access to it is not permitted ({why})")

    def identify(self, serial: str | None = None) -> dict[str, Any] | None:
        """Return one board's identity dict (by serial, or the first found)."""
        # Return the identity of a single board: the one matching `serial`, or
        # the first detected board if serial is None. Returns the board dict
        # from detect()["boards"], or None if not found. Convenience for "what
        # am I about to talk to?" before a capture/transmit.
        det = self.detect()
        if not det["boards"]:
            return None
        if serial is None:
            return det["boards"][0]
        for b in det["boards"]:
            if b["serial"] and serial in b["serial"]:
                return b
        return None

    @staticmethod
    def parse_info(text: str) -> dict[str, Any]:
        """Parse hackrf_info text into {library: ..., boards: [...]}."""
        # hackrf_info prints "Key: value" lines: a version preamble, then one
        # block per board. We keep the preamble under "library" and each board
        # under "boards". A board starts at "Found HackRF" or, for outputs that
        # omit it, at an "Index:" line.
        #
        # Real-hardware quirks this handles:
        #   - "Hardware supported by installed firmware:" puts its value on the
        #     NEXT, indented line (e.g. "    HackRF One") rather than after the
        #     colon -- so an empty value followed by an indented line is a
        #     continuation, not a blank.
        #   - Trailing free-text warnings with no colon (e.g. "There are 2
        #     other devices on the same USB bus. You may have problems at high
        #     sample rates.") are collected under result["warnings"] instead of
        #     being silently dropped.
        result: dict[str, Any] = {"library": {}, "boards": [], "warnings": []}
        current: dict[str, Any] | None = None
        last_target: dict[str, Any] | None = None   # dict the last key was written to
        last_key: str | None = None                 # last key, for continuation lines
        in_selftest = False
        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                continue
            # A failed self-test is a heading and then lines in any form, up to
            # the remark about the USB bus. Nothing is printed if it passed.
            if current is not None and line.lower().startswith("self-test fail"):
                in_selftest = True
                current["self_test"] = []
                continue
            if in_selftest and current is not None:
                if not line.startswith(("Found HackRF", "Index:", "This device is",
                                        "There is ", "There are ")):
                    current["self_test"].append(line)
                    continue
                in_selftest = False
            # one line per board, up to eight: a plain key would keep the last
            cake = re.match(r"Opera ?Cake found, address: *(\w+)", line, re.I)
            if cake and current is not None:
                current.setdefault("opera_cakes", []).append(int(cake[1], 0))
                continue
            if line.lower().startswith("found hackrf"):
                current = {}
                result["boards"].append(current)
                last_target = last_key = None
                continue
            if ":" not in line:
                # No colon. Either a continuation of the previous key whose
                # value was on this indented line, or a free-text warning.
                if (last_target is not None and last_key is not None
                        and raw[:1].isspace() and not last_target.get(last_key)):
                    last_target[last_key] = line   # fill the empty continuation
                else:
                    result["warnings"].append(line)
                continue
            key, _, val = line.partition(":")
            key = re.sub(r"[^a-z0-9]+", "_", key.strip().lower()).strip("_")
            val = val.strip()
            if key == "index":
                if current is None or "index" in current:
                    current = {}
                    result["boards"].append(current)
                current[key] = val
                last_target, last_key = current, key
            elif current is None:
                result["library"][key] = val   # version preamble
                last_target, last_key = result["library"], key
            else:
                current[key] = val
                last_target, last_key = current, key
        return result
