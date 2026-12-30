#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy
#   'src/hackrfpy/_commands/transmit.py'
#
#   TransmitMixin: transmit via hackrf_transfer -t. Gated entirely by operating
#   mode -- transmit() raises HackRFModeError unless the device is in TX mode.
#   Switching to TX mode (set_mode/`hrf mode tx`) is the deliberate, one-time
#   confirmation and prints the safety banner. Frequency uses the full device
#   range and is never policed; the gain ceiling in constants.py guards against
#   an order-of-magnitude fat-finger only.
#
#   Author(s): <you>
##--------------------------------------------------------------------\

from __future__ import annotations

import itertools
import os
from typing import Any, Callable, Iterable

from .. import constants as C
from .._host import HostOps
from .._txfeed import PIPE_MARGIN, SLOW_RATE, Feed, sample_bytes
from ..exceptions import HackRFEnvironmentError, HackRFValueError
from ..transfer_stats import parse_transfer_stats
from ..wav import is_wav


class TransmitMixin(HostOps):
    last_transfer_stats: dict[str, Any] | None

    def transmit(self, freq: float, sample_rate: float, source: str, *,
                 txvga: int = 20, amp: bool = False, bias_tee: bool = False,
                 baseband_bw: float | None = None, repeat: bool = False,
                 num_samples: int | None = None, duration: float | None = None,
                 max_duration: float | None = None,
                 print_cmd: bool = False,
                 ppm: float = 0.0, ppm_native: bool = False,
                 explicit_tuning: tuple[float, float, str] | None = None,
                 trigger: bool = False,
                 trigger_timeout: float | None = C.TRIGGER_TIMEOUT,
                 on_armed: Callable[[], Any] | None = None) -> Any:
        """Transmit an int8 interleaved I/Q file (requires TX mode).

        Refuses unless set_mode('tx') was called. Bound with num_samples,
        duration, or repeat (optionally capped by max_duration). Duration bounds
        are enforced parent-side (timed interrupt): a --print-cmd argv copied and
        run by hand carries NO time bound.

        ppm: error of the board's crystal in parts per million (see ppm_error());
            frequency and sample rate are corrected for it. ppm_native=True has
            hackrf_transfer do it (-C, whole numbers only) for a command line
            like that of an older setup; the result is the same.
        explicit_tuning: (if_hz, lo_hz, "bypass" | "low" | "high"), to choose the
            mixer frequencies and filter yourself (-i -o -m). Must add up to freq.
        trigger: EXPERIMENTAL. Start on a pulse at the board's trigger input (-H) and return
            when done. Raises HackRFDeviceError if none comes within
            trigger_timeout seconds; None waits for ever. on_armed() is called,
            up to a second late, once the board is waiting. duration
            and max_duration count from the trigger, and repeat needs one of
            them or num_samples.
        """
        # source: path to an int8 I/Q file to transmit.
        # max_duration: hard ceiling (seconds) enforced even for open-ended
        #   repeat transmits. A transmitter that runs until .stop() is a
        #   regulatory + hardware risk if the controlling script dies; this
        #   gives every transmit an optional dead-man bound.
        self.require_mode(C.MODE_TX)          # the gate
        # Fail fast on a bad path BEFORE spawning hackrf_transfer, so a typo'd
        # source raises a clean, catchable error instead of a generic non-zero
        # exit from the tool. Skipped for print_cmd (a dry run is a pure command
        # preview and may reference a file you haven't generated yet).
        if not print_cmd and not os.path.isfile(source):
            raise HackRFEnvironmentError(
                f"transmit source not found: {source!r}" + (
                    "; transmit_stream() sends what a program produces"
                    if source == "-" else ""))
        if is_wav(source):
            raise HackRFValueError(
                f"{source} is a WAV file, whose header and unsigned samples would "
                f"go on the air as they are: convert it with wav_to_iq() first")
        freq, sample_rate, txvga, amp = self.validate_tx(
            freq, sample_rate, txvga, amp)
        if num_samples is not None:
            num_samples = self._check_count("num_samples", num_samples)
        bw = self._auto_baseband(sample_rate, baseband_bw)
        self._record_params(freq=freq, sample_rate=sample_rate, txvga=txvga,
                            amp=amp, bias_tee=bool(bias_tee), baseband_bw=bw,
                            ppm=ppm, mode="tx")
        self.print_message(f"[*] mode: {self.mode}  (TX)")

        f_hw, sr_hw, extra = self._tuning(
            freq, sample_rate, ppm=ppm, ppm_native=ppm_native,
            explicit_tuning=explicit_tuning, print_cmd=print_cmd)
        argv = ["transfer", "-t", source, "-f", f_hw, "-s", sr_hw,
                "-x", txvga, "-a", 1 if amp else 0, "-b", int(bw),
                "-p", 1 if bias_tee else 0,      # always: see _rx_argv
                *extra]
        if repeat:
            argv += ["-R"]
        if trigger:
            limits = [num_samples, *self._as_samples(sample_rate, duration,
                                                     max_duration)]
            if not repeat and not print_cmd:
                limits.append(max(1, os.path.getsize(source) // 2))
            return self._transmit_on_trigger(argv, sample_rate, limits,
                                             trigger_timeout, on_armed, print_cmd)
        check: dict[str, Any] = {}
        whole = 0 if print_cmd or sample_rate >= SLOW_RATE else self._ends_after(
            source, sample_rate, repeat, num_samples, duration, max_duration)
        if whole and self._stats_supported():
            argv += ["-B"]          # the board counts, to see if all of it was sent
            self._reset_transfer()
            check["on_stderr"] = lambda text: self._check_sent(text, whole, sample_rate)
        if num_samples is not None:
            argv += ["-n", int(num_samples)]

        # Any time bound runs as TIMED so the child is reaped on time, and
        # max_duration is a ceiling on every combination, not just on repeat.
        bounds = [b for b in (duration, max_duration) if b is not None]
        if bounds:
            return self._run(argv, mode="timed", duration=min(bounds),
                             print_cmd=print_cmd, kind="tx", **check)
        if num_samples is not None or not repeat:
            # bounded by file length or -n; runs to completion
            return self._run(argv, mode="blocking", print_cmd=print_cmd,
                             kind="tx", **check)
        # repeat with no bound and no max_duration -> open-ended handle
        if print_cmd:
            self._run(argv, mode="blocking", print_cmd=True)
            return None
        self.warn("open-ended repeat transmit with no max_duration; "
                  "caller must .stop() the returned handle.")
        return self._run(argv, mode="handle", kind="tx")

    @staticmethod
    def _ends_after(source: str, sample_rate: float, repeat: bool,
                    num_samples: int | None, *bounds: float | None) -> int:
        # samples after which the tool ends by itself; 0 if it may not
        n = num_samples or 0
        if not repeat:
            in_file = os.path.getsize(source) // 2
            n = min(n, in_file) if n else in_file
        for b in bounds:
            if b is not None and not (isinstance(b, (int, float))
                                      and n / sample_rate + 2 < b < float("inf")):
                return 0
        return n

    def _check_sent(self, text: str, whole: int, sample_rate: float) -> None:
        # The automatic builds of hackrf-tools since May 2026 end too early: see
        # _txfeed.py, which can add zeros for them to drop. A file can't.
        stats = parse_transfer_stats(text)
        self.last_transfer_stats = stats
        if not stats["totals"]:
            return
        lost = 2 * whole - stats["totals"]["m0_bytes"]
        if lost > 0:
            self.warn(
                f"the last {lost / 2 / sample_rate:.2f} s of {whole / sample_rate:.2f} s "
                f"were NOT transmitted: this hackrf_transfer stops too early below "
                f"4 Msps, as the project's automatic builds since May 2026 do. "
                f"Use transmit_array(), or a sample rate of 4 Msps or more, or put "
                f"0.4 s of zeros at the end of the file.")

    def transmit_array(self, freq: float, sample_rate: float, iq: Any, *,
                       txvga: int = 20, amp: bool = False, bias_tee: bool = False,
                       baseband_bw: float | None = None, repeat: bool = False,
                       duration: float | None = None, print_cmd: bool = False,
                       ppm: float = 0.0, ppm_native: bool = False,
                       explicit_tuning: tuple[float, float, str] | None = None
                       ) -> Any:
        """Transmit samples from memory, without a file (requires TX mode).

        iq: complex numbers within +/-1, or int8 I, Q, I, Q ... (an array or
            bytes). Sent once and in full, or again and again with repeat=True,
            which needs a duration. Nothing is added where it repeats, so make
            it a whole number of cycles.
        duration: most seconds of signal to send.

        Below 4 Msps up to 0.2 s of zeros follow, see the README.

        Uses hackrf_transfer -t - ; what is said about gaps, last_transfer_stats
        and Windows in transmit_stream() holds here too. For a hardware trigger
        write a file with encode_iq() and use transmit().
        """
        self.require_mode(C.MODE_TX)
        if repeat and duration is None:
            raise HackRFValueError("transmit_array(repeat=True) needs a duration")
        argv, sample_rate = self._pipe_argv(
            freq, sample_rate, txvga, amp, bias_tee, baseband_bw, ppm, ppm_native,
            explicit_tuning, print_cmd)
        if print_cmd:
            return self._run(argv, print_cmd=True)
        data = sample_bytes(iq, self.warn)
        if not data:
            raise HackRFValueError("there are no samples to transmit")
        limit, = self._as_samples(sample_rate, duration)
        if repeat:
            data *= 1 + 65536 // len(data)      # not two bytes at a time
        n = len(data) // 2 if not repeat else limit
        assert n is not None                    # repeat has a duration
        secs = (n if limit is None else min(n, limit)) / sample_rate
        feed = Feed(self, itertools.repeat(data) if repeat else [data],
                    sample_rate=sample_rate, limit=limit, buffer_secs=0.5)
        return feed.run(argv, wall=secs + PIPE_MARGIN, late_is_error=True)

    def transmit_stream(self, freq: float, sample_rate: float,
                        blocks: Iterable[Any], *, duration: float,
                        buffer_secs: float = 0.5,
                        txvga: int = 20, amp: bool = False, bias_tee: bool = False,
                        baseband_bw: float | None = None, print_cmd: bool = False,
                        ppm: float = 0.0, ppm_native: bool = False,
                        explicit_tuning: tuple[float, float, str] | None = None
                        ) -> Any:
        """Transmit samples while they are being made (requires TX mode).

        blocks: an iterable, such as a generator, of arrays as transmit_array()
            takes them, of any length. It runs in a thread of its own, and is
            closed when the transmission ends.
        duration: most seconds of signal to send. Ends earlier if blocks does. If
            blocks is late the call still returns within a few seconds of it.
        buffer_secs: how much to have ready before the transmission starts, and
            to keep ready. More hides longer pauses in blocks; what is sent is
            that much older.

        Blocks must come at sample_rate or faster. When they don't, the board
        sends silence until the next one, and afterwards there is a warning.
        last_transfer_stats["overruns"] is the number of those gaps, None if the
        tool can't count them (before 2022.09.1). Over a second without
        samples ends the transmission with HackRFDeviceError. An exception
        in blocks also ends the transmission, and is raised here.

        On Windows the tool reads its input as text, where some byte values are
        lost or end it. Samples that would be are changed by 1/128 at most;
        last_transfer_stats["samples_adjusted"] counts them. This is temporary;
        HackRF(tx_text_workaround=False) turns it off for tools that are fixed.

        Blocks until the transmission is over. Uses hackrf_transfer -t - .
        """
        self.require_mode(C.MODE_TX)
        argv, sample_rate = self._pipe_argv(
            freq, sample_rate, txvga, amp, bias_tee, baseband_bw, ppm, ppm_native,
            explicit_tuning, print_cmd)
        limit, = self._as_samples(sample_rate, duration)
        if limit is None:
            raise HackRFValueError("transmit_stream needs a duration")
        if not 0 <= buffer_secs <= 60:
            raise HackRFValueError(f"buffer_secs must be 0 to 60, got {buffer_secs!r}")
        if print_cmd:
            return self._run(argv, print_cmd=True)
        feed = Feed(self, blocks, sample_rate=sample_rate, limit=limit,
                    buffer_secs=buffer_secs)
        return feed.run(argv, wall=duration + PIPE_MARGIN, late_is_error=False)

    def _pipe_argv(self, freq: float, sample_rate: float, txvga: int, amp: bool,
                   bias_tee: bool, baseband_bw: float | None, ppm: float,
                   ppm_native: bool,
                   explicit_tuning: tuple[float, float, str] | None,
                   print_cmd: bool) -> tuple[list[Any], float]:
        freq, sample_rate, txvga, amp = self.validate_tx(
            freq, sample_rate, txvga, amp)
        bw = self._auto_baseband(sample_rate, baseband_bw)
        self._record_params(freq=freq, sample_rate=sample_rate, txvga=txvga,
                            amp=amp, bias_tee=bool(bias_tee), baseband_bw=bw,
                            ppm=ppm, mode="tx")
        self.print_message(f"[*] mode: {self.mode}  (TX)")
        f_hw, sr_hw, extra = self._tuning(
            freq, sample_rate, ppm=ppm, ppm_native=ppm_native,
            explicit_tuning=explicit_tuning, print_cmd=print_cmd)
        return ["transfer", "-t", "-", "-f", f_hw, "-s", sr_hw,
                "-x", txvga, "-a", 1 if amp else 0, "-b", int(bw),
                "-p", 1 if bias_tee else 0,      # always: see _rx_argv
                *extra], sample_rate

    def _as_samples(self, sample_rate: float,
                    *seconds: float | None) -> list[int | None]:
        return [None if s is None else
                self._check_count("duration * sample_rate", s * sample_rate)
                for s in seconds]

    def _transmit_on_trigger(self, argv: list[Any], sample_rate: float,
                             limits: list[int | None], timeout: float | None,
                             on_armed: Callable[[], Any] | None,
                             print_cmd: bool) -> Any:
        # The limit goes to the tool as -n: the wait must not count, and we only
        # learn of the trigger up to a second after it.
        known = [n for n in limits if n is not None]
        if not known and not print_cmd:
            raise HackRFValueError("a triggered transmit needs an end: "
                                   "num_samples, duration or max_duration")
        n = min(known, default=0)
        return self._run_triggered(
            [*argv, *(["-n", n] if known else [])], n / sample_rate,
            timeout=timeout, on_armed=on_armed, print_cmd=print_cmd, kind="tx")

    # ---- aliases ----
    def tx(self, *a: Any, **k: Any) -> Any:
        """Alias of transmit()."""
        return self.transmit(*a, **k)

    def transmit_file(self, freq: float, sample_rate: float, source: str,
                      **k: Any) -> Any:
        """Alias of transmit()."""
        return self.transmit(freq, sample_rate, source, **k)

    def transmit_cw(self, freq: float, sample_rate: float, *,
                    amplitude: int = 127, txvga: int = 20, amp: bool = False,
                    bias_tee: bool = False, baseband_bw: float | None = None,
                    duration: float | None = None,
                    max_duration: float | None = None,
                    print_cmd: bool = False,
                    ppm: float = 0.0, ppm_native: bool = False,
                    explicit_tuning: tuple[float, float, str] | None = None,
                    trigger: bool = False,
                    trigger_timeout: float | None = C.TRIGGER_TIMEOUT,
                    on_armed: Callable[[], Any] | None = None) -> Any:
        """Transmit a constant-wave test tone (requires TX mode).

        amplitude is the DAC level 0-127. Same duration semantics as
        transmit(): the time bound is parent-side, not in the printed argv.
        ppm, explicit_tuning, trigger, ...: see transmit(); with trigger it needs
        duration or max_duration.
        """
        # Constant-wave / signal-source test mode: hackrf_transfer -c <amp>.
        # Transmits a fixed signal at `amplitude` (0-127) instead of a file.
        # TX-gated like any transmit. Useful for antenna/range testing. Open-
        # ended unless duration/max_duration bounds it (the dead-man applies).
        self.require_mode(C.MODE_TX)
        freq, sample_rate, txvga, amp = self.validate_tx(
            freq, sample_rate, txvga, amp)
        bw = self._auto_baseband(sample_rate, baseband_bw)
        amplitude = max(0, min(int(amplitude), 127))
        self._record_params(freq=freq, sample_rate=sample_rate, txvga=txvga,
                            amp=amp, bias_tee=bool(bias_tee), baseband_bw=bw,
                            ppm=ppm, mode="tx", cw=amplitude)
        self.print_message(f"[*] mode: {self.mode}  (TX, CW source)")

        f_hw, sr_hw, extra = self._tuning(
            freq, sample_rate, ppm=ppm, ppm_native=ppm_native,
            explicit_tuning=explicit_tuning, print_cmd=print_cmd)
        argv = ["transfer", "-c", amplitude, "-f", f_hw, "-s", sr_hw,
                "-x", txvga, "-a", 1 if amp else 0, "-b", int(bw),
                "-p", 1 if bias_tee else 0,      # always: see _rx_argv
                *extra]

        if trigger:
            return self._transmit_on_trigger(
                argv, sample_rate,
                self._as_samples(sample_rate, duration, max_duration),
                trigger_timeout, on_armed, print_cmd)
        bounds = [b for b in (duration, max_duration) if b is not None]
        if bounds:
            return self._run(argv, mode="timed", duration=min(bounds),
                             print_cmd=print_cmd, kind="tx")
        if print_cmd:
            self._run(argv, mode="blocking", print_cmd=True)
            return None
        self.warn("open-ended CW transmit with no duration/max_duration; "
                  "caller must .stop() the returned handle.")
        return self._run(argv, mode="handle", kind="tx")
