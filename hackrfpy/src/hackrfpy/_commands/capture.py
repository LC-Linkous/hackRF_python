#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy
#   'src/hackrfpy/_commands/capture.py'
#
#   CaptureMixin: receive via hackrf_transfer -r. Exercises all consumption
#   modes and the IQ-path choice:
#       - num_samples  -> bounded (default), mode="blocking"
#       - duration     -> timed, mode="timed"
#       - neither      -> open-ended handle, mode="handle" (.stop() to end)
#       - to_stdout    -> '-r -' streamed + decoded in-Python (live path)
#       - segment_secs -> rolling files (capture lifecycle the CLI binary lacks)
#
#   Mixin only; assumes _run, validate_rx, estimate_capture, decode_iq,
#   _auto_baseband, require_mode, print_message on the host class.
#
#   Author(s): <you>
##--------------------------------------------------------------------\

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Generator, Sequence

import numpy as np

from .. import constants as C
from .._host import HostOps
from ..exceptions import (
    HackRFDeviceError, HackRFEnvironmentError, HackRFError, HackRFValueError)
from ..sigmf import file_sha256, write_sigmf_meta
from ..transfer_stats import longest_overrun
from ..wav import (HEADER_BYTES, MAX_DATA_BYTES, NATIVE_MAX_BYTES, check_wav_size,
                   is_wav_name, raw_to_wav, wav_info)
from .._newlines import NewlineRepair, repaired

if TYPE_CHECKING:
    from .._receiver import PersistentReceiver
    from .._stream_ctx import StreamCtx


class CaptureMixin(HostOps):
    last_newline_repair: dict[str, Any] | None

    def capture(self, freq: float, sample_rate: float, *,
                out: str = "capture.iq", num_samples: int | None = None,
                duration: float | None = None, lna: int = 16, vga: int = 20,
                amp: bool = False, bias_tee: bool = False,
                baseband_bw: float | None = None, to_stdout: bool = False,
                sigmf: bool = True, segment_secs: float | None = None,
                print_cmd: bool = False, buffer_stats: bool = False,
                strict: bool = False,
                sigmf_extra: dict[str, Any] | None = None,
                sigmf_sha256: bool | None = None,
                ppm: float = 0.0, ppm_native: bool = False,
                explicit_tuning: tuple[float, float, str] | None = None,
                trigger: bool = False,
                trigger_timeout: float | None = C.TRIGGER_TIMEOUT,
                on_armed: Callable[[], Any] | None = None,
                wav_native: bool = False) -> Any:
        """Receive IQ at freq/sample_rate into a file (with SigMF sidecar).

        Bound with num_samples or duration, or neither for an open-ended handle
        (call .stop() on the returned process handle). segment_secs rolls output
        across numbered files (whole files, short re-open gap between them; use
        open_receiver for gapless) until num_samples or duration is reached in
        total, or for ever without either. to_stdout=True streams decoded blocks
        instead of writing a file.

        A num_samples capture is checked against the size of the file it wrote;
        a mismatch warns. Counters from the run are left in
        last_transfer_stats, including samples_written for file captures.

        buffer_stats: have the board count overruns (samples it lost because
            the host did not read in time). Read
            last_transfer_stats["overruns"]; None means unknown, not zero.
            Streams report it once they end.
        strict: raise HackRFDeviceError on overruns or on a short num_samples
            file. Turns on buffer_stats. The file and sidecar are kept. Needs a
            capture that ends by itself, so not to_stdout or open-ended.
        sigmf_extra: extra keys for the sidecar's global object.
        sigmf_sha256: hash the data file into the sidecar. Default: yes, except
            for segmented captures, where it would widen the gap between files.

        ppm: error of the board's crystal in parts per million (see ppm_error());
            frequency and sample rate are corrected for it. ppm_native=True has
            hackrf_transfer do it (-C, whole numbers only) for a command line
            like that of an older setup; the result is the same.
        explicit_tuning: (if_hz, lo_hz, "bypass" | "low" | "high"), to choose the
            mixer frequencies and filter yourself (-i -o -m). Must add up to freq.
        trigger: EXPERIMENTAL. Start on a pulse at the board's trigger input (-H) and return
            when done. Raises HackRFDeviceError if none comes within
            trigger_timeout seconds; None waits for ever. on_armed() is called,
            up to a second late, once the board is waiting. Needs
            num_samples or duration, counted from the trigger; not for streams
            or segment_secs.

        out="name.wav" writes an 8-bit stereo WAV file, for SDR# and others (see
            iq_to_wav). The recording is made first and then converted, which
            needs twice the disk space for a moment. At most 4.3 GB, and not
            open-ended.
        wav_native: have hackrf_transfer write the WAV file (-w), for a setup
            that relies on its naming. It goes to the current folder as
            HackRF_<date>_<time>Z_<kHz>kHz_IQ.wav, where the time is local
            despite the Z, and replaces a file of that name. The name is left in
            last_params["out"]. Not with out, segment_secs or trigger. The file
            is only complete if the tool ends by itself or is stopped cleanly.

        The default gains (16/20) are conservative; constants.RECOMMENDED_LNA
        and RECOMMENDED_VGA suit a typical antenna better.
        """
        if strict and (to_stdout or (num_samples is None and duration is None
                                     and not segment_secs)):
            raise HackRFValueError(
                "strict needs a file capture that ends by itself (num_samples, "
                "duration or segment_secs), or capture_array. For a stream, "
                "pass buffer_stats=True and check last_transfer_stats after "
                "it ends.")
        buffer_stats = buffer_stats or strict
        self.require_mode(C.MODE_RX)
        if trigger and (to_stdout or segment_secs or (num_samples is None
                                                      and duration is None)):
            raise HackRFValueError(
                "trigger needs a file capture with num_samples or duration")
        wav = is_wav_name(out) and not to_stdout and not wav_native
        if wav_native and (to_stdout or segment_secs or trigger
                           or out != "capture.iq"):
            raise HackRFValueError(
                "wav_native lets hackrf_transfer choose the file, so it can't be "
                "combined with out, to_stdout, segment_secs or trigger. "
                "out='name.wav' can.")
        if wav and num_samples is None and duration is None and not segment_secs:
            raise HackRFValueError(
                "an open-ended recording can't go to a .wav file: record an .iq "
                "file and convert it with iq_to_wav()")
        freq, sample_rate, lna, vga = self.validate_rx(freq, sample_rate, lna, vga)
        if num_samples is not None:
            num_samples = self._check_count("num_samples", num_samples)
        if (wav or wav_native) and (num_samples or duration):
            secs = min(s for s in (segment_secs, duration, num_samples
                                   and num_samples / sample_rate) if s)
            check_wav_size(2 * secs * sample_rate,
                           NATIVE_MAX_BYTES if wav_native else MAX_DATA_BYTES)
        elif wav and segment_secs:
            check_wav_size(2 * segment_secs * sample_rate)
        bw = self._auto_baseband(sample_rate, baseband_bw)
        self._record_params(freq=freq, sample_rate=sample_rate, lna=lna,
                            vga=vga, amp=amp, bias_tee=bool(bias_tee),
                            baseband_bw=bw, ppm=ppm, mode="rx")
        self.print_message(f"[*] mode: {self.mode}")

        # -B only if the tool knows it: an unknown option is not a clean
        # failure there (see _stats_supported). A dry run executes nothing, the
        # probe included, so it shows the flag as asked for.
        use_b = buffer_stats and (print_cmd or self._stats_supported())
        f_hw, sr_hw, extra = self._tuning(
            freq, sample_rate, ppm=ppm, ppm_native=ppm_native,
            explicit_tuning=explicit_tuning, print_cmd=print_cmd)
        self._reset_transfer()

        # segmented capture is its own lifecycle path
        if segment_secs:
            limits = [n for n in (num_samples, None if duration is None else
                                  int(duration * sample_rate)) if n is not None]
            return self._capture_segmented(
                freq, sample_rate, out, segment_secs, lna, vga, amp,
                bias_tee, bw, sigmf, print_cmd, use_b, strict,
                sigmf_extra, bool(sigmf_sha256),
                min(limits) if limits else None, (f_hw, sr_hw, extra))

        # a stream has no timed mode, and the wait for a trigger doesn't count,
        # so a duration becomes a sample count
        if (to_stdout or trigger) and duration is not None:
            n = self._check_count("duration * sample_rate", duration * sample_rate)
            num_samples = n if num_samples is None else min(n, num_samples)
            duration = None

        target = "-" if to_stdout else self._raw_name(out) if wav else out
        argv = self._rx_argv(f_hw, sr_hw, target, lna, vga, amp,
                             bias_tee, bw, num_samples, use_b, extra)
        if wav_native:
            argv[1:3] = ["-w"]

        def on_stderr(text: str) -> None:
            nonlocal target
            self._record_transfer_stats(text, expected=use_b)
            named = re.search(r"Receive wav file: (.+\.wav)", text)
            if wav_native and named and self.last_params is not None:
                target = self.last_params["out"] = named.group(1)

        if to_stdout:
            if print_cmd:
                self._run(argv, mode="blocking", print_cmd=True)
                return None
            # live path: stream raw IQ chunks, decode to complex64 as we go.
            # An odd-length chunk would split an I/Q pair; dropping the byte
            # would swap I/Q for everything after, so carry it forward.
            # The inner stream generator is closed EXPLICITLY on the way out;
            # leaving it to GC can orphan a receiving hackrf_transfer after
            # the caller breaks out of the loop.
            def _gen() -> Generator[np.ndarray, None, None]:   # decoded, not raw
                tail = b""
                fix = NewlineRepair()
                self.last_newline_repair = fix.report()
                inner = repaired(self._run(argv, mode="stream",
                                           on_stderr=(on_stderr if buffer_stats
                                                      else None)),
                                 fix, self._newline_detected)
                try:
                    for chunk in inner:
                        buf = tail + chunk
                        cut = len(buf) - (len(buf) % 2)
                        buf, tail = buf[:cut], buf[cut:]
                        if buf:
                            yield self.decode_iq(buf)
                finally:
                    inner.close()
                    self.last_newline_repair = fix.report()
            return _gen()

        # file path: estimate + guard disk before committing
        if not print_cmd:
            est = self.estimate_capture(sample_rate, num_samples, duration,
                                        os.path.dirname(out) or ".")
            if wav:
                self._check_twice(est, out)
            self.print_message(
                f"[*] ~{(est['total_bytes'] or 0)/1e6:.1f} MB, "
                f"{est['bytes_per_sec']/1e6:.1f} MB/s")

        started = datetime.now(timezone.utc)
        if trigger:
            assert num_samples is not None                  # checked above
            try:
                res = self._run_triggered(
                    argv, num_samples / sample_rate, timeout=trigger_timeout,
                    on_armed=on_armed, on_stderr=on_stderr, print_cmd=print_cmd)
            except HackRFDeviceError:
                if os.path.exists(target) and not os.path.getsize(target):
                    os.remove(target)                  # nothing came: no recording
                raise
        elif duration is not None:
            res = self._run(argv, mode="timed", duration=duration,
                            print_cmd=print_cmd, on_stderr=on_stderr)
        elif num_samples is not None:
            res = self._run(argv, mode="blocking", print_cmd=print_cmd,
                            on_stderr=on_stderr)
        else:
            # open-ended: hand back a controller; caller .stop()s it
            if print_cmd:
                self._run(argv, mode="blocking", print_cmd=True)
                return None
            return self._run(argv, mode="handle")

        if not print_cmd:
            # duration ends on our clock, so only num_samples has a target
            want = int(num_samples) if (num_samples is not None
                                        and duration is None) else None
            launched = self._launch_time() or started   # before hackrf_info
            self._finish_file(
                target, freq, sample_rate, lna, vga, amp, bw, use_b=use_b,
                wav=out if wav else target if wav_native else None,
                strict=strict, samples_requested=want,
                started=launched, sigmf=sigmf,
                sha256=sigmf_sha256 is not False, extra=sigmf_extra,
                board=self._board_facts() if sigmf else {})
        return res

    @staticmethod
    def _raw_name(wav: str) -> str:
        # where the samples of a .wav go until it can be written
        return wav + ".tmp.iq"

    @staticmethod
    def _check_twice(est: dict[str, Any], out: str) -> None:
        need = 2 * (est["total_bytes"] or 0)
        if need > est["free_bytes"] * C.DEFAULT_DISK_HEADROOM:
            raise HackRFEnvironmentError(
                f"making {out} needs ~{need / 1e9:.2f} GB for a moment but only "
                f"{est['free_bytes'] / 1e9:.2f} GB is free. An .iq file needs half.")

    # ---- aliases ----
    def rx(self, *a: Any, **k: Any) -> Any:
        """Alias of capture()."""
        return self.capture(*a, **k)

    def capture_samples(self, freq: float, sample_rate: float,
                        num_samples: int, **k: Any) -> Any:
        """Alias of capture() with a required num_samples bound."""
        return self.capture(freq, sample_rate, num_samples=num_samples, **k)

    def capture_seconds(self, freq: float, sample_rate: float,
                        duration: float, **k: Any) -> Any:
        """Alias of capture() with a required duration bound."""
        return self.capture(freq, sample_rate, duration=duration, **k)

    def scan_frequencies(self, freqs: list[float], sample_rate: float,
                         num_samples: int, *,
                         on_capture: Callable[..., Any] | None = None,
                         **k: Any) -> dict[float, np.ndarray] | None:
        """Capture num_samples of IQ at each frequency in turn.

        Returns {freq: complex64 ndarray}, or None when on_capture consumes
        blocks instead. Each visit re-opens the device (short gap between
        frequencies).
        """
        # Sequentially capture a fixed sample count at each frequency in
        # `freqs`, retuning between them. This does NOT close the gapless-
        # retune gap (each retune is a fresh hackrf_transfer with a short
        # re-open, since the binary can't retune mid-stream) -- but it makes
        # the common "look at several frequencies in one pass" workflow a
        # single call instead of hand-rolled orchestration.
        #
        #   results = h.scan_frequencies([433.92e6, 868e6, 915e6], 8e6, 1e6)
        #   # -> {freq: complex64 array}
        #
        # on_capture(freq, iq) is called per frequency if given (e.g. to
        # process-and-discard instead of holding every array in memory).
        results = {}
        for f in freqs:
            iq = self.capture_array(f, sample_rate, int(num_samples), **k)
            if on_capture is not None:
                on_capture(f, iq)
            else:
                results[f] = iq
        return results if on_capture is None else None

    # ---- in-memory + context-managed entry points ----
    def capture_array(self, freq: float, sample_rate: float, num_samples: int,
                      *, return_params: bool = False,
                      buffer_stats: bool = False, strict: bool = False,
                      **k: Any) -> Any:
        """Return exactly num_samples complex64 samples in RAM, no file.

        The scripting entry point. return_params=True also returns the
        validated parameters actually used. buffer_stats=True leaves the run's
        counters in last_transfer_stats. strict=True (implies buffer_stats)
        raises HackRFDeviceError on overruns, or if the stream ended early.
        """
        # Scripting entry point: return EXACTLY num_samples complex64 samples
        # in RAM, no file. Built on the stdout-stream path so it shares the
        # odd-byte carry + clean-reap logic. The stream is closed as soon as
        # we have enough, which interrupts hackrf_transfer promptly.
        #
        # return_params=True -> (iq, params) where params is the snapped
        # last_params dict; default False keeps the bare-ndarray return so the
        # common case is unchanged.
        if num_samples is None or num_samples <= 0:
            raise HackRFValueError("capture_array needs a positive num_samples")
        num_samples = self._check_count("num_samples", num_samples)
        k.pop("to_stdout", None)
        k.pop("out", None)
        gen = self.capture(freq, sample_rate, to_stdout=True,
                           buffer_stats=buffer_stats or strict, **k)
        if gen is None:                       # print_cmd dry run
            return None
        blocks, have = [], 0
        try:
            for block in gen:
                blocks.append(block)
                have += len(block)
                if have >= num_samples:
                    break
        finally:
            gen.close()                       # reap the child deterministically
        iq = (np.empty(0, dtype=np.complex64) if not blocks
              else np.concatenate(blocks)[:num_samples])
        if strict:
            problems = self._overrun_problem()
            if len(iq) < num_samples:
                problems.append(f"stream ended after {len(iq)} of "
                                f"{int(num_samples)} samples")
            if problems:
                raise HackRFDeviceError("capture_array: " + "; ".join(problems))
        if return_params:
            return iq, self.last_params
        return iq

    def open_receiver(self, freq: float, sample_rate: float, *, lna: int = 16,
                      vga: int = 20, amp: bool = False, bias_tee: bool = False,
                      baseband_bw: float | None = None,
                      read_samples: int = 131072,
                      settle_secs: float | None = None,
                      buffer_stats: bool = False,
                      ppm: float = 0.0, ppm_native: bool = False,
                      explicit_tuning: tuple[float, float, str] | None = None
                      ) -> PersistentReceiver:
        """Open a long-lived receive stream; returns a PersistentReceiver.

        One hackrf_transfer process serves many .read(n) calls: consecutive
        reads are gapless (contrast capture(segment_secs=...)). Use as a context
        manager to guarantee the child is reaped.

        buffer_stats=True has the board count overruns; read
        receiver.transfer_stats after close(). Pausing too long between reads
        is itself a cause of overruns: the samples after the pause are then not
        contiguous with those before it.

        The board starts with the first read. settle_secs=0.5 starts it when the
        `with` block opens (or by receiver.start()) and drops the first half
        second, e.g. for an antenna amplifier that has to warm up; 0 only starts
        it early. This makes opening the receiver take that much longer.

        bias_tee=True puts DC on the antenna connector (3.0 to 3.3 V, 50 mA at
        most) to power an active antenna or a small amplifier, from the
        start of receiving until the receiver is closed. Only use it with
        equipment made for it: some antennas are a short circuit for DC.

        ppm, ppm_native and explicit_tuning: see capture().
        """
        # Open a PERSISTENT fixed-frequency receiver: one long-lived
        # hackrf_transfer you drain in segments over time, so you don't pay the
        # ~1-2 s process spin-up per capture. Use as a context manager:
        #
        #   with h.open_receiver(100e6, 8e6) as rx:
        #       a = rx.read(1_000_000)     # exact sample count
        #       b = rx.read(1_000_000)     # again, no new process
        #       for blk in rx.blocks(): ...      # or raw decoded blocks
        #
        # FIXED-FREQUENCY by design -- hackrf_transfer can't retune mid-stream.
        # For multiple frequencies use scan_frequencies (IQ per freq) or
        # monitor_frequencies (sweep-backed power). The child is reaped on exit
        # and registered on the atexit backstop.
        from .._receiver import PersistentReceiver
        return PersistentReceiver(self, freq, sample_rate, lna=lna, vga=vga,
                                  amp=amp, bias_tee=bias_tee,
                                  baseband_bw=baseband_bw,
                                  read_samples=read_samples,
                                  settle_secs=settle_secs,
                                  buffer_stats=buffer_stats, ppm=ppm,
                                  ppm_native=ppm_native,
                                  explicit_tuning=explicit_tuning)

    def capture_stream(self, freq: float, sample_rate: float,
                       **k: Any) -> StreamCtx:
        """Context manager yielding decoded complex64 blocks from a live stream.

        The receiving hackrf_transfer is always reaped on block exit, even on
        exception.
        """
        # Context manager wrapping the live stdout stream so the receiving
        # hackrf_transfer is ALWAYS reaped on exit, even on exception:
        #     with h.capture_stream(433.92e6, 8e6) as blocks:
        #         for iq in blocks: ...
        from .._stream_ctx import StreamCtx
        k.pop("to_stdout", None)
        gen = self.capture(freq, sample_rate, to_stdout=True, **k)
        return StreamCtx(gen)

    def capture_callback(self, freq: float, sample_rate: float,
                         on_block: Callable[..., Any], *,
                         max_samples: int | None = None,
                         max_blocks: int | None = None, **k: Any) -> int:
        """Invoke on_block(iq) per decoded block until a bound or False return.

        Bounds: max_samples, max_blocks, or the callback returning False.
        Returns the number of samples delivered.
        """
        # Binder-style ergonomics over the subprocess stream: instead of the
        # caller writing the receive loop, register a callback that fires with
        # each decoded complex64 block as it arrives. This is the usability
        # analog of libhackrf's rx callback -- same data, same latency as
        # capture_stream, but the loop is inverted so calling code looks like
        # the C-binding libraries.
        #
        #   def on_block(iq, n_so_far):
        #       ...                      # return False to stop early
        #
        # The child is always reaped on exit (normal, early-stop, or
        # exception). Stops when on_block returns False, when max_samples /
        # max_blocks is reached, or when the source ends.
        from .._stream_ctx import StreamCtx
        k.pop("to_stdout", None)
        total = 0
        blocks = 0
        with StreamCtx(self.capture(freq, sample_rate, to_stdout=True, **k)) \
                as gen:
            for iq in gen:
                cont = on_block(iq, total)
                total += len(iq)
                blocks += 1
                if cont is False:
                    break
                if max_samples is not None and total >= max_samples:
                    break
                if max_blocks is not None and blocks >= max_blocks:
                    break
        return total

    # ---- internals ----
    def _rx_argv(self, freq: float, sample_rate: float, target: str, lna: int,
                 vga: int, amp: bool, bias_tee: bool, bw: float,
                 num_samples: int | None,
                 buffer_stats: bool = False,
                 force: Sequence[str] = ()) -> list[Any]:
        argv = ["transfer", "-r", target,
                "-f", int(freq), "-s", int(sample_rate),
                "-l", lna, "-g", vga,
                "-a", 1 if amp else 0,
                "-b", int(bw),
                # always explicit: 2026.01 firmware remembers "on" from an
                # earlier run and applies it again if nothing is sent
                "-p", 1 if bias_tee else 0, *force]
        if num_samples is not None:
            argv += ["-n", int(num_samples)]
        if buffer_stats:
            argv += ["-B"]
        return argv

    def _overrun_problem(self) -> list[str]:
        stats = self.last_transfer_stats
        n = stats["overruns"] if stats else None
        return [f"{n} overrun(s), samples were lost"] if n else []

    def _board_facts(self) -> dict[str, Any]:
        # Identity for the sidecar, read with hackrf_info AFTER the capture so
        # it cannot delay the start. Asked every time rather than cached: a
        # long-lived instance can outlive a board swap, and a wrong serial is
        # worse than none. Anything unknown is left out.
        try:
            det = self.detect()
        except (HackRFError, OSError):
            return {}
        facts = {"hackrf:tools_version": det.get("tools_version")}
        boards = det.get("boards") or []
        if self.serial:
            boards = [b for b in boards
                      if (b.get("serial") or "").endswith(str(self.serial))]
        if len(boards) == 1:             # otherwise we can't tell which it was
            facts["hackrf:serial"] = boards[0].get("serial")
            facts["hackrf:firmware"] = boards[0].get("firmware")
        return {k: v for k, v in facts.items() if v}

    def _finish_file(self, path: str, freq: float, sample_rate: float,
                     lna: int, vga: int, amp: bool, bw: float, *,
                     use_b: bool, strict: bool, samples_requested: int | None,
                     started: datetime, sigmf: bool, sha256: bool,
                     extra: dict[str, Any] | None,
                     board: dict[str, Any], wav: str | None = None) -> None:
        # After a file capture: length check, sidecar, then strict. wav: what
        # to make of `path`, or `path` itself if it is a WAV file already. The sidecar
        # comes before any raise so a rejected capture still says why.
        #
        # Only regular files have a meaningful size ("-", /dev/null, NUL don't);
        # a file that is missing altogether counts as zero samples.
        is_file = os.path.isfile(path)
        written = None
        if is_file:
            head = HEADER_BYTES if wav == path else 0
            written = max(0, os.path.getsize(path) - head) // C.BYTES_PER_SAMPLE
            if wav == path and not wav_info(path)["complete"]:
                self.warn(f"hackrf_transfer was stopped before it finished the "
                          f"header of {path}, so other programs may not open it. "
                          f"wav_to_iq() gets the samples out.")
            if wav and wav != path:
                raw_to_wav(path, wav, sample_rate)
                os.remove(path)
        elif path != "-" and not os.path.exists(path):
            written = 0
        path = wav or path
        stats = self.last_transfer_stats
        if stats is not None:
            stats["samples_written"] = written
            stats["samples_requested"] = samples_requested

        problems = self._overrun_problem()
        if (samples_requested is not None and written is not None
                and written != samples_requested):
            msg = (f"{path} holds {written} samples, "
                   f"{samples_requested} were requested")
            self.warn(msg)
            problems.append(msg)

        if sigmf:
            from .. import __version__
            facts: dict[str, Any] = {
                "hackrf:baseband_filter_bw_hz": int(bw), **board,
                "hackrfpy:version": __version__}
            if use_b and stats is not None:
                facts["hackrf:overruns"] = stats["overruns"]   # null = unknown
                facts["hackrf:longest_overrun_bytes"] = longest_overrun(stats)
            if samples_requested is not None:
                facts["hackrfpy:samples_requested"] = samples_requested
            used = self.last_params or {}
            if used.get("ppm"):                 # core:frequency is the true one
                facts["hackrfpy:ppm"] = used["ppm"]
            if used.get("bias_tee"):
                facts["hackrf:bias_tee"] = True
            if sha256 and is_file:
                facts["hackrfpy:sha256"] = file_sha256(path)
            write_sigmf_meta(path, freq, sample_rate, lna=lna, vga=vga,
                             amp=amp, datatype="cu8" if wav else "ci8",
                             header_bytes=HEADER_BYTES if wav else 0,
                             start_time=started,
                             extra={**facts, **(extra or {})})
        if strict and problems:
            raise HackRFDeviceError("capture failed strict checks: "
                                    + "; ".join(problems))

    def _capture_segmented(self, freq: float, sample_rate: float, out: str,
                           segment_secs: float, lna: int, vga: int, amp: bool,
                           bias_tee: bool, bw: float, sigmf: bool,
                           print_cmd: bool, use_b: bool, strict: bool,
                           extra: dict[str, Any] | None,
                           sha256: bool, left: int | None,
                           hw: tuple[int, int, list[str]]) -> list[str]:
        # Rolling files out_000.iq, out_001.iq, ... each `segment_secs` long.
        # Each segment is a bounded blocking capture, so files are whole.
        # left: samples still to record over all files; None = until stopped.
        base, ext = os.path.splitext(out)
        ext = ext or ".iq"
        n_per = self._check_count("segment_secs * sample_rate",
                                  sample_rate * segment_secs)
        idx = 0
        wav = is_wav_name(out)

        def on_stderr(text: str) -> None:
            self._record_transfer_stats(text, expected=use_b)

        results = []
        board: dict[str, Any] | None = None
        self.print_message(f"[*] segmented capture: {segment_secs}s per file")
        # Honest note: each segment is a fresh hackrf_transfer spawn (device
        # open + retune), so there is a short GAP (~hundreds of ms) of missing
        # samples between files. Segments are whole, not gapless.
        self.print_message("[!] note: segments are not gapless "
                           "(short re-open gap between files)")
        try:
            while left is None or left > 0:
                n = n_per if left is None else min(n_per, left)
                # Disk guard PER SEGMENT: this is the run-indefinitely mode,
                # so check before each file rather than once up front. Raises
                # HackRFEnvironmentError when the next segment wouldn't fit
                # within the headroom, instead of filling the disk.
                if not print_cmd:
                    est = self.estimate_capture(sample_rate, num_samples=n,
                                                path=os.path.dirname(out) or ".")
                    if wav:
                        self._check_twice(est, out)
                seg = f"{base}_{idx:03d}{ext}"
                raw = self._raw_name(seg) if wav else seg
                argv = self._rx_argv(hw[0], hw[1], raw, lna, vga, amp,
                                     bias_tee, bw, n, use_b, hw[2])
                self._reset_transfer()
                started = datetime.now(timezone.utc)
                self._run(argv, mode="blocking", print_cmd=print_cmd,
                          on_stderr=on_stderr)
                # read now: the hackrf_info run below sets a new launch time
                launched = self._launch_time() or started
                if not print_cmd:
                    if board is None:    # once: hackrf_info widens the gap
                        board = self._board_facts() if sigmf else {}
                    self._finish_file(
                        raw, freq, sample_rate, lna, vga, amp, bw, use_b=use_b,
                        wav=seg if wav else None,
                        strict=strict, samples_requested=n,
                        started=launched, sigmf=sigmf, sha256=sha256, extra=extra, board=board)
                results.append(seg)
                idx += 1
                if left is not None:
                    left -= n
                if print_cmd:
                    break  # one example command is enough for dry-run
        except KeyboardInterrupt:
            # reachable now that _run re-raises after stopping the child
            self.print_message("[*] segmented capture stopped by user")
        return results
