#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy
#   'src/hackrfpy/_commands/sweep.py'
#
#   SweepMixin: spectrum sweep via hackrf_sweep. hackrf_sweep emits CSV to
#   stdout continuously until stopped, so this is the streaming/generator case
#   -- the analog of a continuous-acquisition loop. Each CSV row is:
#     date, time, hz_low, hz_high, hz_bin_width, num_samples, dB, dB, ...
#   We yield parsed rows so the caller can plot/store/decode as they arrive.
#
#   Author(s): <you>
##--------------------------------------------------------------------\

from __future__ import annotations

from typing import Any, Callable, Generator, Iterable, Sequence

import numpy as np

from .. import constants as C
from .._host import HostOps
from ..exceptions import HackRFDeviceError, HackRFValueError


class SweepMixin(HostOps):
    def _sweep_edges(self, f_min_hz: float, f_max_hz: float) -> tuple[int, int]:
        lo = int(f_min_hz // 1_000_000)
        hi = -int(-f_max_hz // 1_000_000)      # ceil: never truncate the top
        # hackrf_sweep takes integer MHz edges, so sub-MHz precision is lost.
        # Snap OUTWARD (floor the low edge, ceil the high edge) so the swept
        # range always CONTAINS the requested band -- flooring both edges
        # silently dropped everything above the last whole MHz (e.g.
        # 433.9:434.1 swept 433:434 and never covered 434.0-434.1). Warn so
        # the user knows the edges moved.
        if f_min_hz % 1_000_000 or f_max_hz % 1_000_000:
            self.warn(
                f"sweep edges snapped to MHz (outward): "
                f"{f_min_hz/1e6:g}:{f_max_hz/1e6:g} -> {lo}:{hi} MHz "
                f"(hackrf_sweep takes integer MHz; requested band fully "
                f"covered)")
        return lo, hi

    def _sweep_options(self, fft_plan: str | None, wisdom_file: str | None,
                       pass_timestamps: bool, print_cmd: bool) -> list[str]:
        plans = ("estimate", "measure", "patient", "exhaustive")
        if fft_plan is not None and fft_plan not in plans:
            raise HackRFValueError(f"fft_plan must be one of {plans}, "
                                   f"got {fft_plan!r}")
        argv = []
        # Ask first: before 2024 -n was the number of samples per frequency, so
        # it would swallow the option after it.
        for name, wanted, args, usage in (
                ("fft_plan", fft_plan, ["-P", str(fft_plan)], "[-P "),
                ("wisdom_file", wisdom_file, ["-W", str(wisdom_file)], "[-W "),
                ("pass_timestamps", pass_timestamps, ["-n"], "[-n] ")):
            if wanted:
                if not print_cmd and usage not in self._tool_help("sweep"):
                    raise HackRFDeviceError(
                        f"this hackrf_sweep has no option for {name}; it needs "
                        f"hackrf-tools 2024.02.1 or newer")
                argv += args
        return argv

    @staticmethod
    def _swept_to(lo_mhz: int, hi_mhz: int) -> int:
        # hackrf_sweep extends a range to whole tuning steps
        return lo_mhz - C.SWEEP_STEP_MHZ * ((lo_mhz - hi_mhz) // C.SWEEP_STEP_MHZ)

    @classmethod
    def _ranges_around(cls, freqs_hz: Iterable[float],
                       span_hz: float) -> list[tuple[int, int]]:
        # The ranges, in MHz, that cover freq +/- span for each frequency and
        # leave out what lies between them: disjoint, ascending, and no more
        # than hackrf_sweep takes.
        def join(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
            out: list[tuple[int, int]] = []
            for a, b in ranges:
                if out and a < cls._swept_to(*out[-1]):
                    out[-1] = (out[-1][0], max(out[-1][1], b))
                else:
                    out.append((a, b))
            return out

        each = []
        for f in sorted(freqs_hz):
            lo = max(f - span_hz, min(C.FREQ_MIN_HZ, f))
            hi = min(f + span_hz, max(C.FREQ_MAX_HZ, f))
            a, b = int(lo // 1_000_000), -int(-hi // 1_000_000)
            each.append((a, max(b, a + 1)))         # span 0 on a whole MHz
        out = join(each)
        while len(out) > C.SWEEP_MAX_RANGES:        # close the smallest gap
            i = min(range(len(out) - 1), key=lambda n: out[n + 1][0] - out[n][1])
            out = join([*out[:i], (out[i][0], out[i + 1][1]), *out[i + 2:]])
        return out

    def sweep(self, f_min_hz: float, f_max_hz: float, *,
              bin_width: float | None = None, lna: int = 16, vga: int = 20,
              amp: bool = False, bias_tee: bool = False,
              one_shot: bool = False,
              num_sweeps: int | None = None,
              extra_ranges: Sequence[tuple[float, float]] | None = None,
              fft_plan: str | None = None, wisdom_file: str | None = None,
              pass_timestamps: bool = False,
              print_cmd: bool = False
              ) -> Generator[dict[str, Any], None, None] | None:
        """Stream a spectrum sweep as parsed dict rows (generator).

        Rows carry date, time, hz_low, hz_high, bin_width, num_samples and db
        (a list per bin). Segments arrive OUT of frequency order. Edges snap
        outward to integer MHz (floor low, ceil high) so the swept range always
        contains the requested band.

        extra_ranges=[(f_min, f_max), ...] sweeps more bands in the same run,
        ten in all, and nothing in between. They must not overlap, counting
        that hackrf_sweep extends each to a multiple of 20 MHz.

        For hackrf-tools since 2024: fft_plan is how long FFTW looks for a fast
        transform at the start ("estimate", "measure", "patient" or
        "exhaustive"; -P), wisdom_file where it keeps what it found (-W), and
        pass_timestamps=True gives all rows of one pass the same time (-n).

        bias_tee=True puts DC on the antenna connector (3.0 to 3.3 V, 50 mA at
        most) to power an active antenna or a small amplifier, for as long as
        the sweep runs. Only use it with equipment made for it: some
        antennas are a short circuit for DC.
        """
        # GENERATOR yielding parsed rows (dicts). Validate the band edges with
        # the same hard-range logic, snap gains. hackrf_sweep takes the range
        # in MHz as f_min:f_max.
        f_min_hz = self._check_hard_range("f_min", f_min_hz,
                                          C.FREQ_MIN_HZ, C.FREQ_MAX_HZ)
        f_max_hz = self._check_hard_range("f_max", f_max_hz,
                                          C.FREQ_MIN_HZ, C.FREQ_MAX_HZ)
        if f_min_hz >= f_max_hz:
            raise HackRFValueError("f_min must be < f_max")
        lna = self._snap_gain("lna_gain", lna, C.LNA_GAIN)
        vga = self._snap_gain("vga_gain", vga, C.VGA_GAIN)
        # -f per range, in the order given: hackrf_sweep counts a sweep each
        # time it is back at the start of the first one.
        ranges = [self._sweep_edges(f_min_hz, f_max_hz)]
        for a, b in extra_ranges or ():
            a = self._check_hard_range("f_min", a, C.FREQ_MIN_HZ, C.FREQ_MAX_HZ)
            b = self._check_hard_range("f_max", b, C.FREQ_MIN_HZ, C.FREQ_MAX_HZ)
            if a >= b:
                raise HackRFValueError("f_min must be < f_max")
            ranges.append(self._sweep_edges(a, b))
        used = [(a * 1e6, b * 1e6) for a, b in ranges]
        self._record_params(f_min=f_min_hz, f_max=f_max_hz, lna=lna, vga=vga,
                            amp=amp, bias_tee=bool(bias_tee),
                            bin_width=bin_width, mode="rx",
                            **({"ranges": used} if extra_ranges else {}))
        self.print_message(f"[*] mode: {self.mode}")
        if extra_ranges:
            if len(ranges) > C.SWEEP_MAX_RANGES:
                raise HackRFValueError(
                    f"hackrf_sweep takes at most {C.SWEEP_MAX_RANGES} ranges, "
                    f"got {len(ranges)}")
            # A segment that belongs to two ranges comes twice per sweep, and a
            # repeated segment is what marks the next pass.
            swept = sorted((a, self._swept_to(a, b)) for a, b in ranges)
            for (a, b), (c, d) in zip(swept, swept[1:]):
                if c < b:
                    raise HackRFValueError(
                        f"sweep ranges overlap: {a}:{b} and {c}:{d} MHz, as "
                        f"hackrf_sweep extends them to a multiple of "
                        f"{C.SWEEP_STEP_MHZ} MHz. Join them into one.")
        argv: list[Any] = ["sweep"]
        for a, b in ranges:
            argv += ["-f", f"{a}:{b}"]
        argv += ["-l", lna, "-g", vga,
                "-a", 1 if amp else 0,
                "-p", 1 if bias_tee else 0]      # always: see _rx_argv
        if bin_width is not None:
            argv += ["-w", int(bin_width)]
        argv += self._sweep_options(fft_plan, wisdom_file, pass_timestamps,
                                    print_cmd)
        if one_shot:
            argv += ["-1"]
        if num_sweeps is not None:
            argv += ["-N", self._check_count("num_sweeps", num_sweeps)]

        if print_cmd:
            self._run(argv, mode="blocking", print_cmd=True)
            return None

        def _gen() -> Generator[dict[str, Any], None, None]:
            # Explicitly close the inner stream generator on the way out.
            # Relying on GC to do it is not deterministic, and an unclosed
            # inner generator leaves hackrf_sweep running ORPHANED after the
            # caller breaks out of the loop.
            #
            # NOTE on ordering: real hackrf_sweep does NOT emit frequency
            # segments low-to-high -- it interleaves them (observed: 88, 98,
            # 93, 103 MHz for an 88:108 sweep), and stamps each row by itself.
            # Consumers that need a contiguous spectrum should use
            # iter_sweep_passes(), which starts a new pass when a segment
            # repeats; neither row order nor the timestamp marks a pass.
            inner = self._run(argv, mode="stream", text=True)
            try:
                for line in inner:
                    row = self.parse_sweep_line(line)
                    if row is not None:
                        yield row
            finally:
                inner.close()
        return _gen()

    def sweep_collect(self, f_min_hz: float, f_max_hz: float,
                      num_sweeps: int = 1, **k: Any) -> list[dict[str, Any]]:
        """Run num_sweeps full passes and return the parsed rows as a list."""
        # Convenience: collect a bounded number of sweeps into a list.
        k.pop("num_sweeps", None)
        rows = self.sweep(f_min_hz, f_max_hz, num_sweeps=num_sweeps, **k)
        if rows is None:                  # print_cmd=True -> dry run, nothing collected
            return []
        return list(rows)

    @staticmethod
    def iter_sweep_passes(rows: Iterable[dict[str, Any]]
                          ) -> Generator[dict[str, Any], None, None]:
        """Group parsed sweep rows into whole passes, one contiguous array each.

        Pure function over rows from sweep() / parse_sweep_line(); no device.
        Yields, per pass:

            {"start": hz, "stop": hz, "bin_width": hz, "points": n,
             "level": np.ndarray[float32, n]   # ascending frequency,
             "date": str, "time": str,         # first row of the pass
             "segments": k, "contiguous": bool}

        The pass boundary is SEGMENT REVISIT -- the same hz_low arriving
        again -- never a timestamp change. Real hackrf_sweep stamps each row
        individually, so a timestamp boundary flushes on nearly every row over
        a wide span and emits partial spectra (this is what broke
        monitor_frequencies on hardware before 1.1.0; a consumer that groups
        by timestamp has the same bug). Segments arrive out of frequency
        order and are sorted here. Bins a pass never covered (a gap between
        segments, which hackrf_sweep does not normally produce) are NaN, and
        "contiguous" is False, so a plot shows a hole rather than a lie.

        A trailing partial pass (stream ended mid-pass) is yielded last with
        whatever it has; check "segments" if that matters.
        """
        seen: set[int] = set()
        batch: list[dict[str, Any]] = []
        for row in rows:
            low = int(row["hz_low"])
            if low in seen:
                yield SweepMixin._stitch_pass(batch)
                seen.clear()
                batch = []
            seen.add(low)
            batch.append(row)
        if batch:
            yield SweepMixin._stitch_pass(batch)

    @staticmethod
    def _stitch_pass(rows: list[dict[str, Any]]) -> dict[str, Any]:
        rows = sorted(rows, key=lambda r: int(r["hz_low"]))
        # Not the printed bin_width: that is rounded to 0.01 Hz, which adds up
        # to whole bins over a wide, fine sweep.
        full = max(rows, key=lambda r: len(r["db"]))
        bw = (int(full["hz_high"]) - int(full["hz_low"])) / len(full["db"])
        start = int(rows[0]["hz_low"])
        stop = max(int(r["hz_high"]) for r in rows)
        n = int(round((stop - start) / bw))
        level = np.full(n, np.nan, dtype=np.float32)
        covered = 0
        for r in rows:
            db = np.asarray(r["db"], dtype=np.float32)
            i0 = int(round((int(r["hz_low"]) - start) / bw))
            i1 = min(n, i0 + db.size)
            level[i0:i1] = db[: i1 - i0]
            covered += i1 - i0
        return {"start": start, "stop": stop, "bin_width": bw, "points": n,
                "level": level, "date": rows[0].get("date"),
                "time": rows[0].get("time"), "segments": len(rows),
                "contiguous": covered >= n}

    def sweep_passes(self, f_min_hz: float, f_max_hz: float, *,
                     bin_width: float | None = None,
                     lna: int = 16, vga: int = 20, amp: bool = False,
                     bias_tee: bool = False,
                     num_sweeps: int | None = None
                     ) -> Generator[dict[str, Any], None, None]:
        """Stream a sweep as whole passes: one stitched spectrum per pass.

        sweep() with iter_sweep_passes() applied: the consumer gets a
        contiguous, frequency-sorted float32 array per complete pass instead
        of interleaved segments. Same validation, snapping and child
        lifecycle as sweep(); break out of the loop (or close the generator)
        to stop hackrf_sweep. Edges snap outward to whole MHz, so "start" and
        "stop" are the swept edges, not the requested ones. bias_tee powers
        the antenna connector while the sweep runs; read the note in sweep().
        """
        rows = self.sweep(f_min_hz, f_max_hz, bin_width=bin_width, lna=lna,
                          vga=vga, amp=amp, bias_tee=bias_tee,
                          num_sweeps=num_sweeps)
        assert rows is not None               # print_cmd is not offered here

        def _gen() -> Generator[dict[str, Any], None, None]:
            try:
                yield from SweepMixin.iter_sweep_passes(rows)
            finally:
                rows.close()                  # reaps hackrf_sweep on early exit
        return _gen()

    def monitor_frequencies(self, freqs_hz: list[float], *,
                            span_hz: float = 2_000_000,
                            duration: float | None = None,
                            on_update: Callable[..., Any] | None = None,
                            split_ranges: bool = False,
                            lna: int = 16, vga: int = 20,
                            amp: bool = False, bias_tee: bool = False) -> Any:
        """Track power over time at several frequencies via one sweep.

        Yields (or passes to on_update) {freq: dB} per sweep pass; the reading
        is the sweep bin covering the frequency (max of that bin +/-1), not a
        segment average. Power only -- use scan_frequencies for IQ.

        split_ranges=True sweeps only the surroundings of each frequency
        instead of everything from the lowest to the highest: many more updates
        per second if they are far apart, no change if they are close.
        examples/sweep_ranges_compare.py measures both on your board. bias_tee
        powers the antenna connector meanwhile; read the note in sweep().
        """
        # Watch POWER over time at several frequencies, backed by hackrf_sweep's
        # fast internal hardware retuning. This is DELIBERATELY a different
        # method from scan_frequencies():
        #   - scan_frequencies() returns IQ SAMPLES (complex64) per frequency,
        #     via separate hackrf_transfer captures (re-open gap between each).
        #   - monitor_frequencies() returns POWER (dB) per frequency over time,
        #     via one continuous hackrf_sweep. No IQ -- spectrum bins only.
        # Use this for "is there activity on these channels?" monitoring; use
        # scan_frequencies for "give me the samples at each frequency."
        #
        # Yields dicts: {freq_hz: power_db, ...} once per sweep pass, mapping
        # each requested frequency to the dB of the sweep bin covering it.
        # Runs until `duration` seconds elapse, on_update returns False, or the
        # caller stops iterating (the underlying sweep is reaped on exit).
        import time as _time
        if not len(freqs_hz):
            raise HackRFValueError("monitor_frequencies needs a frequency")
        for f in freqs_hz:
            self._check_hard_range("frequency", f, C.FREQ_MIN_HZ, C.FREQ_MAX_HZ)
        # the margin must not push a valid frequency's sweep out of range
        lo = max(min(freqs_hz) - span_hz, min(C.FREQ_MIN_HZ, min(freqs_hz)))
        hi = min(max(freqs_hz) + span_hz, max(C.FREQ_MAX_HZ, max(freqs_hz)))
        t0 = _time.time()

        def _nearest_power(rows_by_low: dict[int, Any], f: float) -> Any:
            # find the sweep segment whose [hz_low, hz_high) covers f and
            # return the dB of the BIN covering f (max of that bin +/-1 for
            # tuning slop). Averaging the whole segment diluted a narrowband
            # carrier toward the noise floor: in a 5 MHz segment a strong
            # signal occupying one bin barely moved the mean.
            for low in sorted(rows_by_low):
                r = rows_by_low[low]
                if r["hz_low"] <= f < r["hz_high"]:
                    db = r["db"]
                    if not db:
                        return float("-inf")
                    idx = int((f - r["hz_low"]) / r["bin_width"])
                    idx = max(0, min(idx, len(db) - 1))
                    return max(db[max(0, idx - 1):idx + 2])
            return None

        from .._stream_ctx import StreamCtx
        results = []
        stopped = False
        extra: list[tuple[float, float]] | None = None
        if split_ranges:
            first, *rest = self._ranges_around(freqs_hz, span_hz)
            lo, hi = (first[0] * 1e6, first[1] * 1e6)
            extra = [(a * 1e6, b * 1e6) for a, b in rest]
        _rows = self.sweep(lo, hi, lna=lna, vga=vga, amp=amp,
                           bias_tee=bias_tee, extra_ranges=extra)
        assert _rows is not None          # print_cmd not passed -> real generator
        with StreamCtx(_rows) as gen:
            rows_by_low: dict[int, Any] = {}
            for row in gen:
                # A pass is complete when the sweep WRAPS: the same segment
                # (hz_low) arriving again means a new pass began. The old
                # boundary was a timestamp change -- but real hackrf_sweep
                # timestamps each ROW individually, so over a wide span the
                # "pass" flushed on nearly every row batch, emitting partial
                # updates where most watched frequencies read None (the test
                # stubs share one timestamp per pass, which is why stubs
                # passed while real hardware showed a wall of "--"). Segment
                # revisit is timestamp-independent and matches the physical
                # sweep cycle, so every update now covers every watched
                # frequency the span covers.
                if row["hz_low"] in rows_by_low:
                    update = {f: _nearest_power(rows_by_low, f) for f in freqs_hz}
                    if on_update is not None:
                        if on_update(update) is False:
                            stopped = True
                            break
                    else:
                        results.append(update)
                    rows_by_low = {}
                    if duration is not None and _time.time() - t0 >= duration:
                        break
                rows_by_low[row["hz_low"]] = row
            # flush the final buffered pass (stream ended before its timestamp
            # rolled over) -- unless we were explicitly stopped by on_update
            if rows_by_low and not stopped:
                update = {f: _nearest_power(rows_by_low, f) for f in freqs_hz}
                if on_update is not None:
                    on_update(update)
                else:
                    results.append(update)
        return None if on_update is not None else results

    def sweep_to_file(self, f_min_hz: float, f_max_hz: float, out: str, *,
                      binary: bool = False, inverse_fft: bool = False,
                      bin_width: float | None = None, lna: int = 16,
                      vga: int = 20, amp: bool = False, bias_tee: bool = False,
                      one_shot: bool = False,
                      num_sweeps: int | None = None,
                      fft_plan: str | None = None, wisdom_file: str | None = None,
                      pass_timestamps: bool = False,
                      print_cmd: bool = False) -> str | None:
        """Run hackrf_sweep writing to a file (CSV, or -B/-I binary).

        binary=True (-B) and inverse_fft=True (-I) produce unparsed binary
        passthrough; the library parses only the CSV text format. bias_tee
        powers the antenna connector while the sweep runs; read the note in
        sweep(). fft_plan, wisdom_file and pass_timestamps: see sweep().
        """
        # Write sweep output straight to a file instead of yielding parsed
        # rows. This is the home for hackrf_sweep's binary-output flags, which
        # don't fit the text-CSV generator:
        #   binary=True       -> -B  raw binary FFT-bin output
        #   inverse_fft=True  -> -I  binary inverse-FFT output (implies binary)
        # With neither, this writes the normal CSV text to the file via -r.
        # Returns the output path. The binary formats are NOT parsed by this
        # library (parse_sweep_line is text-only); you own the format on read.
        f_min_hz = self._check_hard_range("f_min", f_min_hz,
                                          C.FREQ_MIN_HZ, C.FREQ_MAX_HZ)
        f_max_hz = self._check_hard_range("f_max", f_max_hz,
                                          C.FREQ_MIN_HZ, C.FREQ_MAX_HZ)
        if f_min_hz >= f_max_hz:
            raise HackRFValueError("f_min must be < f_max")
        lna = self._snap_gain("lna_gain", lna, C.LNA_GAIN)
        vga = self._snap_gain("vga_gain", vga, C.VGA_GAIN)
        self._record_params(f_min=f_min_hz, f_max=f_max_hz, lna=lna, vga=vga,
                            amp=amp, bias_tee=bool(bias_tee),
                            bin_width=bin_width, mode="rx")
        lo = int(f_min_hz // 1_000_000)
        hi = -int(-f_max_hz // 1_000_000)      # ceil: never truncate the top
        argv = ["sweep", "-f", f"{lo}:{hi}", "-l", lna, "-g", vga,
                "-a", 1 if amp else 0,
                "-p", 1 if bias_tee else 0, "-r", out]
        if bin_width is not None:
            argv += ["-w", int(bin_width)]
        argv += self._sweep_options(fft_plan, wisdom_file, pass_timestamps,
                                    print_cmd)
        if one_shot:
            argv += ["-1"]
        if num_sweeps is not None:
            argv += ["-N", self._check_count("num_sweeps", num_sweeps)]
        if inverse_fft:
            argv += ["-I"]          # binary inverse FFT (binary output mode)
        elif binary:
            argv += ["-B"]          # raw binary output
        self._run(argv, mode="blocking", print_cmd=print_cmd)
        return None if print_cmd else out

    def sweep_stream(self, f_min_hz: float, f_max_hz: float, **k: Any) -> Any:
        """Return a StreamCtx over parsed sweep rows (reaped on context exit)."""
        # Context manager around the sweep generator so the underlying
        # hackrf_sweep is ALWAYS reaped on exit -- including KeyboardInterrupt
        # out of a live consumer loop (e.g. a waterfall). Without this, a
        # caller that breaks out or Ctrl-C's relies on GC to close the
        # generator, which can orphan the child:
        #     with h.sweep_stream(88e6, 108e6) as rows:
        #         for row in rows: ...
        from .._stream_ctx import StreamCtx
        gen = self.sweep(f_min_hz, f_max_hz, **k)
        if gen is None:                   # print_cmd=True -> nothing to stream
            raise HackRFValueError(
                "sweep_stream() has no stream to yield with print_cmd=True; "
                "call sweep(..., print_cmd=True) for a dry-run preview.")
        return StreamCtx(gen)

    @staticmethod
    def parse_sweep_line(line: str) -> dict[str, Any] | None:
        """Parse one hackrf_sweep CSV line into a row dict, or None if invalid."""
        # Returns {date,time,hz_low,hz_high,bin_width,num_samples,db:[...]} or
        # None for blank/garbled lines.
        line = line.strip()
        if not line:
            return None
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 7:
            return None
        try:
            return {
                "date": parts[0],
                "time": parts[1],
                "hz_low": int(parts[2]),
                "hz_high": int(parts[3]),
                "bin_width": float(parts[4]),
                "num_samples": int(parts[5]),
                "db": [float(x) for x in parts[6:]],
            }
        except ValueError:
            return None
