# Changelog

All notable changes to hackrfpy are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.4.0] - 2026-12-30

Antenna port power for live receiving, and the fixes from an audit of the whole
library. Upgrade if you transmit: several time limits did not hold.

**Upgrade notes:**
- `duration=` captures and transmits now raise `HackRFDeviceError` if the tool
  fails, as `num_samples=` ones did. They used to return normally.
- `segment_secs` now stops at `num_samples` or `duration` if you pass one.
- `AMP_DB` is 11, not 14. `gain_db()` and `relative_power_db()` change by 3 dB
  with the amplifier on: measure a saved `offset_db` again if it was made so.
- The baseband filter is rounded down, not to the nearest: at some sample rates
  recordings are filtered more narrowly, e.g. 10 MHz instead of 12 at 15 Msps.
- `num_samples` and `num_sweeps` below 1 are refused.
- `capture(out="name.wav")` writes a WAV file. It used to write plain int8 I/Q
  under that name; `load_iq()` still reads such files.
- `transmit()` refuses WAV files.
- `PersistentReceiver.callback(max_samples=)` counts from that call on.

### Added
- `bias_tee` on `open_receiver()` / `PersistentReceiver`, `sweep()`,
  `sweep_passes()`, `monitor_frequencies()` and `sweep_to_file()` (and through
  `sweep()` on `sweep_collect()` and `sweep_stream()`), and `--bias-tee` on
  `hrf sweep` and `hrf monitor`. It powers the antenna connector, as
  `capture()` and `transmit()` could already. Off by default.
- `last_params["bias_tee"]`, for every receive, sweep and transmit call.
- A warning when a tool is killed with antenna power on, because the power can
  then stay on.
- `monitor_frequencies(split_ranges=True)` and `hrf monitor --split-ranges` skip
  what lies between the frequencies, and `sweep(extra_ranges=)` takes several
  bands in one run. Off by default. `examples/sweep_ranges_compare.py` compares
  speed and readings.
- `open_receiver(settle_secs=)` and `receiver.start()` start receiving before the
  first read, and can drop the first moments, e.g. while an antenna amplifier
  warms up. Off by default.
- `hackrf_biast`: `bias_tee_reset()`, `bias_tee_power()` and `bias_tee_rules()`,
  and `hrf biast`. Rules that can leave the port powered need `confirm=True`.
- **Experimental:** hardware trigger, `trigger=True` with `trigger_timeout` and `on_armed` on
  `capture()`, `transmit()` and `transmit_cw()`, and `--trigger`.
- Crystal correction: `ppm=` on receive and transmit, in hackrfpy or, with
  `ppm_native=True`, by `hackrf_transfer -C`; `ppm_error()`; `--ppm`.
- `explicit_tuning=` (`hackrf_transfer -i -o -m`).
- `sweep()` and `sweep_to_file()`: `fft_plan`, `wisdom_file`, `pass_timestamps`.
- `clkin_detected()`, `set_clkout()`, and `set_p1()` / `set_p2()` for HackRF Pro.
- `spiflash_status()`, `spiflash_clear_status()`, `address=` for reading and
  writing, `reset=` and `skip_compatibility_check=` for writing.
- `--json` for `hrf info`, `hrf detect` and `hrf doctor`; `preflight(show=False)`.
- `detect()` has each board's hardware revision, Opera Cakes and self-test
  failures; sidecars note `ppm` and antenna power.
- Examples `triggered_capture.py`, `crystal_correction.py` and
  `antenna_power_off.py`.
- `transmit_array()` and `transmit_stream()` transmit from memory, and from a
  generator while it runs, through `hackrf_transfer -t -`; `hrf tx -` does so
  with what is piped in. They need TX mode and an end, report gaps, and work
  around the tool's handling of its input, above all on Windows.
  `examples/transmit_generated.py`.
- WAV recordings for SDR# and others: `capture(out="name.wav")`, the tool's own
  `-w` with `wav_native=True`, `iq_to_wav()`, `wav_to_iq()`, `wav_info()`,
  `hrf wav`. `load_iq()` reads them. The README describes how `-w` and `-t -`
  behave by themselves.
- `write_sigmf_meta(header_bytes=)`.
- `HackRF(tx_text_workaround=False)` and `hrf tx - --no-text-workaround`, for a
  `hackrf_transfer` that reads its input as binary on Windows. See Known limits.
- A warning when `hackrf_transfer` ends before everything from
  `transmit_array()` or `transmit_stream()` was transmitted.
- `tools/new_features_check.py` tries all of this on a real board.
- User presets may write frequencies as "433.92M".
- `hrf sweep -o -` writes to stdout, like `hrf rx -o -`.

### Fixed: transmitting, found on a real board
- The end of a transmission below 4 Msps was cut off by the automatic
  builds of hackrf-tools since May 2026, the Windows download among them. `transmit_array()` and `transmit_stream()` send
  zeros after it, `transmit()` warns and says how much is missing.
- `transmit_stream()` did not notice that its source had stopped, and stayed on
  the air until `duration`. It ends after 1.5 seconds without samples.

### Fixed: antenna power
- Every command now sends `-p 0` or `-p 1`. Nothing was sent when off, and 2026.01
  firmware remembers an earlier "on" and applies it to later runs.
- Power could stay on after a stream was closed: if the program had paused
  before closing, the teardown killed the tool before it told the board to go
  idle. Streams with power on now keep reading until the tool has exited.
- Linux: when Python was killed outright, the tool died of the broken pipe
  before it could close the board. It now gets to do so.

### Fixed: transmitting
- `max_duration` was ignored unless `repeat=True` was the only other bound. It
  is now a ceiling on every transmit, and `hrf tx --max-duration` with it.
- The OS dead-man covered only open-ended transmits. Bounded ones kept their
  time limit in Python, so killing Python left them transmitting.
- Any exception but Ctrl-C while waiting (a `sys.exit()` in a signal handler, a
  `duration` that is not a number) left the transmitter running.
- A tool that ignored both stop signals was waited for without end; it is now
  killed.
- An open-ended transmit whose handle was not kept dropped off the exit backstop.
- `hrf tx --cw` refuses `-R` and `-n`, which it ignored.

### Fixed: lost or wrong data
- A USB error in the middle of a run was taken for "device busy" and the command
  run again: a recording was overwritten, a transmission repeated. Only a failure
  to open the board is retried now.
- `segment_secs` with `strict=True` did not notice short files.
- `duration` was ignored by `capture(to_stdout=True)`, `capture_stream()` and
  `capture_callback()`.
- Linux: an open-ended capture ended with the thread that started it, and could
  not start at all where Python is process 1 (containers).
- `sweep_passes()` shifted bins and could report a false gap on wide, fine
  sweeps: it added up a bin width that `hackrf_sweep` rounds.
- `PersistentReceiver.blocks()` lost what `read()` had left over if the stream
  then ended; `is_alive()` stayed True after the tool had exited.
- `parse_freq()` came out 1 Hz low for some values, e.g. "4.1G".
- `hrf rx --preset` overrode an explicit `-s`.
- `examples/scan_then_capture.py` could tune outside the band it swept.

### Fixed: SigMF
- Sidecars name the data file in `core:dataset`, without which SigMF readers
  can't open an `.iq` file, and write times with `Z` as the standard requires.
- `fm_98.1MHz` and `fm_98.5MHz` shared one sidecar. Names without a real
  extension now keep all of their name; old sidecars are still found.
- A value that is not JSON in `sigmf_extra` left half a sidecar.

### Fixed: other
- `parse_info()` kept only the last of several Opera Cakes, and scattered the
  report of a failed self-test over odd keys.
- The amplifier's gain was given as 14 dB, a mix-up with its output power in dBm
  that the HackRF documentation has since corrected.
- The baseband filter could be wider than libhackrf's own choice, or than what
  was asked for. A changed explicit value is now always reported.
- Windows: Ctrl-C had no effect until a blocking or timed call was over.
- Windows: stopping failed in programs without a console.
- A second Ctrl-C while a stream closed could leave the tool holding the board.
- A script that ended with a `buffer_stats` stream open hung on Python 3.11.
- `allow_out_of_spec` / `--force` had no effect on `hackrf_transfer` since
  hackrf-tools 2022.09, which has limits of its own. `-F` is now passed on.
- `detect()`, `preflight()` and `from_device()` say so when a board is there but
  can't be opened; the last two reported no problem. `from_device(serial=)`
  checks that this board is attached.
- `features()` went by the firmware's version for options of the tools.
- `monitor_frequencies()` refused frequencies near the ends of the range.
- `num_sweeps=0` never ended. NaN, infinity and numpy numbers are handled.
- `hrf`: errors instead of tracebacks for a bad frequency, an unwritable path
  and a mistake in presets.toml; `hrf sweep | head` ends quietly; a damaged
  mode file means `rx`; `--print-cmd` quotes names with spaces.
- `backstop_rx=False` captures ended a second after Python on Linux and macOS.
- `sweep_to_file()` did not update `last_params`.
- `tools/hackrfpy_diagnostics.py` left user names with accents in the report.
- README: rows of a sweep must not be grouped by timestamp.

### Tests
- The real `hackrf_sweep`, `hackrf_biast`, `hackrf_clock` and `hackrf_spiflash`
  are tested too, against a fake board that also sweeps, transmits and waits for
  a trigger.
- Mutation testing found 100 deliberate breakages that no test noticed, mostly
  options lost on the way to the tool. `tests/test_forwarding.py` covers them.
- `test_transmit_cw_requires_tx_mode` would have transmitted if the TX gate had
  ever broken. Hardware tests find the board through `HACKRFPY_TOOLS_DIR` too;
  they used to skip.

### Known limits
- Antenna port power has not been measured with a voltmeter yet, on or off; only
  the commands are confirmed on a real board. Measure yours before you connect
  anything that DC could damage.
- The hardware trigger is experimental: a start on a real pulse is not tested.
- On Windows, `transmit_array()`, `transmit_stream()` and `hrf tx -` change up to
  1 % of the bytes by one step of 128, a temporary way around hackrf issue 1838.
- On Windows with hackrf-tools older than 2026.01.1, stopping early kills the
  tool, so antenna power can stay on. Those versions do not handle Ctrl-Break.
  See "Antenna port power" in the README.

## [1.3.1] - 2026-12-23

Two stream fixes. The first can silently corrupt samples on Windows; the
second affects programs that stop a receiver from another thread.

### Fixed
- Windows: samples from a stream with only 1 to 7 0x0A bytes in it were left
  corrupted, without a warning. The newline repair waited for 8 before acting,
  and gave up if the stream ended first. That affects short captures and also
  long ones of a weak signal. Affects `capture_array()`, `capture_stream()`,
  `scan_frequencies()`, `open_receiver()` and `hrf rx -o -`, not file captures.
- `PersistentReceiver.stop()` and `close()` did not stop `hackrf_transfer` if
  another thread was inside `read()`, `blocks()` or `callback()`: they returned
  at once and `is_alive()` said False, while `blocks()` and `callback()` kept
  receiving. They now end the child first, and it has exited when they return.
  The pending read returns what it has. This also covers a stalled child, a
  stop during the device-busy retry or while the receiver is still opening, a
  stop from a signal handler, and the cleanup when Python exits.
- `PersistentReceiver.is_alive()` stays True after `stop()` if the child could
  not be ended, and the exit backstop then tries again.
- `examples/collect_sample_data.py` labelled noise "burst captured", and
  `--hunt` could stop on it: it compared the single loudest sample with the
  median, which is about 12 dB in pure noise. It now compares 1 ms blocks.
- `examples/sample_data/README.md`: `ism433_2Msps.iq` holds a steady tone, not
  a burst, and `fm_2Msps.iq` has its station 100 kHz above the centre.

## [1.3.0] - 2026-12-23

Lost-sample reporting, fuller SigMF provenance, and a fix for corrupted
streams on Windows. All additions are opt-in or return more information
without changing what was already returned.

**Upgrade note for Windows users:** samples from the pipe-based paths
(`capture_array()`, `capture_stream()`, `capture_callback()`,
`scan_frequencies()`, `capture(to_stdout=True)`, `open_receiver()`) were
corrupted in earlier versions; see Fixed. File captures were not affected.

### Added
- Lost-sample reporting. `buffer_stats=True` on `capture()`, `capture_array()`
  and `open_receiver()` (and everything that forwards to them) passes
  `hackrf_transfer -B`, which has the board count overruns. Results are in
  `HackRF.last_transfer_stats`, `PersistentReceiver.transfer_stats` after
  `close()`, and `transfer_stats()` on an open-ended capture's handle. A
  non-zero count warns. `None` means unknown, never zero.
- `parse_transfer_stats(stderr_text)`, the parser behind it, as public API.
- `strict=True` on `capture()` and `capture_array()`: raise
  `HackRFDeviceError` on overruns or a short capture. The file and its sidecar
  are kept. Implies `buffer_stats`.
- SigMF sidecars now record the baseband filter bandwidth, board serial and
  firmware, hackrf-tools and hackrfpy versions, a sha256 of the data
  (`sigmf_sha256=False` to skip; off by default for segmented captures), and
  the overrun count when it was requested. `capture(sigmf_extra={...})` adds
  caller keys. Every non-core namespace used is declared in `core:extensions`.
- `write_sigmf_meta(start_time=...)`.
- `hrf rx` and `hrf scan`: `--buffer-stats` (print overruns) and `--strict`
  (non-zero exit on overruns or a short capture). `hrf rx` also takes
  `--no-hash` and a repeatable `--meta KEY=VALUE` for sidecar fields.
- `hrf --tools-dir` (before or after the subcommand) and a
  `HACKRFPY_TOOLS_DIR` environment variable, which `HackRF()` also reads when
  `tools_dir` isn't given. Until now `hrf` couldn't use tools that weren't on
  PATH, and the error message pointed at a `[tools].dir` config setting that
  nothing read.
- `hrf rx -o -`: raw int8 I/Q on stdout for piping, through the library's
  stream path (so repaired on Windows), with messages on stderr. A reader
  that closes the pipe early (`| head -c ...`) ends the run cleanly, and
  `--strict` doesn't count that as lost samples.
- `hrf scan --bias-tee` and `--bw`, as on `hrf rx`.
- `examples/sample_data/` is back: three 0.5 s recordings at 2 Msps (FM,
  433 MHz, 915 MHz) with sidecars and sweep CSVs. It was deleted in September
  while the README still documented it.
- Device management in `hrf`: `hrf clock`, `hrf operacake` and `hrf debug`
  pass their options straight to the matching `hackrf_*` tool (bare
  `hrf operacake` lists boards); `hrf spiflash read|reset|write`; and
  `hrf cpldjtag`. Flash writes need `--confirm`, as in the library, and
  before writing `hrf` also checks that the image exists and isn't empty, and
  asks for `--serial` if several boards are connected.

### Changed
- `hrf tx -R` requires `--max-duration` (or `-d`/`-n`), as `hrf tx --cw`
  already required `-d`. Before, it started the transmitter and exited at
  once, which stopped it again.
- `hrf rx` and `hrf scan` print their overrun summary on stderr.
- The PyPI classifiers list Linux as well as Windows. It was verified on real
  hardware in September.
- `capture()` runs `hackrf_info` once after a file capture to fill in the
  board's identity. `sigmf=False` skips it.
- `capture(num_samples=N)` compares the file with N and warns on a mismatch. A
  full disk previously passed silently: `hackrf_transfer` exits 0.

### Fixed
- Ctrl-C during `spiflash_write()` or `cpldjtag()` no longer kills the tool
  part-way through writing firmware, which could leave the board needing DFU
  recovery. The write now finishes first.
- `HackRF(serial=...).cpldjtag()` ignored the serial and programmed whichever
  board the tool opened first; it now passes `-d` like the other tools.
- Corrupted samples from `capture_array()`, `capture_stream()`,
  `capture_callback()`, `scan_frequencies()`, `capture(to_stdout=True)` and
  `open_receiver()` on Windows. `hackrf_transfer` writes `-r -` in text mode
  there, so every 0x0A byte arrives as 0x0D 0x0A and I and Q swap from that
  point on. How often depends on signal strength, not sample rate. hackrfpy now
  detects this in the stream and undoes it exactly; streams from a tool that
  doesn't translate are left alone. A one-time warning says when it happens,
  and `last_newline_repair` / `PersistentReceiver.newline_repair` report it.
  File captures were never affected.
- The first file of a segmented capture recorded the end of the capture as its
  start time in the sidecar.
- SigMF `core:datetime` is the start of the capture, not the time the sidecar
  was written (after the end).
- `hrf rx` with neither `-n` nor `-d` exited immediately with a few
  milliseconds of samples; it now records until Ctrl-C, stops cleanly and
  writes the sidecar. `hrf rx -o -` wrote nothing and left a file named
  `-.sigmf-meta`.
- `examples/benchmark.py` understated the sustained rate (7.2 of 8 Msps at the
  default 6 s run) and so reported a "possible real limit" on machines that
  kept up: it stopped the clock after shutting the stream down. Its overrun
  fallback read an attribute `HackRF` doesn't have, so it always found none;
  it now uses `buffer_stats=True`.
- README: documented `encode_iq`, `sweep_passes`, `iter_sweep_passes` (added in
  1.2.0) and `features(firmware_version=...)`. `CITATION.cff` now names this
  release (it said 1.0.1). `CONTRIBUTING.md` describes the current CI jobs,
  the tools and the real-tool tests, and no longer tells contributors to run
  `ruff format` (which would rewrite almost every file).
- `PersistentReceiver.read()` no longer re-copies its whole buffer for every
  chunk, and serves small reads from what it already holds. Previously each
  call pulled at least one new chunk, so many small reads grew the internal
  buffer without bound.

### Tools and CI
- `tools/`: receive-only scripts for checking real hardware:
  `hackrfpy_diagnostics.py` (full check and bug-report zip),
  `throughput_sweep.py`, `soak_test.py`, `gain_survey.py`,
  `check_recording.py`, `verify_hackrf_stdout.py` and `hrf_check.py` (every
  `hrf` command against a board, without writing firmware or transmitting).
  Their `diagnostics/` output folder is in `.gitignore`. Tested against stub
  binaries on every CI platform.
- A Linux job that builds the real `hackrf_transfer` from Great Scott
  Gadgets' source (a current release and 2021.03.1) against a fake libhackrf
  and runs hackrfpy against it (`tests/test_real_tool.py`). It covers the
  tool's real shutdown, statistics and option handling, which the stubs only
  imitate.
- A Windows job that runs the newline repair against the real C runtime's
  text mode, and fails if that test is skipped rather than passed.
- Tests for open-ended transmits (`transmit(repeat=True)` without
  `max_duration`, `transmit_cw()` without a duration): the handle is live, on
  the atexit backstop, stopped by the clean interrupt, and reaped if the child
  ignores it. Stub binaries only; nothing transmits.
- Removed three tests that only ran where hackrf-tools was installed (never in
  CI) and duplicated CLI tests that do run; the fourth now uses stub binaries.

## [1.2.0] - 2026-11-14

The hackrf-web 0.3 support release; all additions are backward compatible.

### Added
- `encode_iq(iq) -> bytes` (module-level, also `HackRF.encode_iq`): the
  exact inverse of `decode_iq` / `load_iq`. Multiplies by 128, rounds to
  nearest, clips to int8, interleaves I,Q. `decode -> encode -> decode` is
  lossless and a stream re-encoded from decoded blocks is byte-identical,
  which is the property a recorder built on `open_receiver()` needs; until
  now that inverse lived in downstream code next to a comment saying "exact
  inverse of hackrfpy.decode_iq", where a change to either side would have
  broken recordings silently. Tested against `sample_real.iq`, every int8
  code, and the rint/clip edge cases.
- `SweepMixin.iter_sweep_passes(rows)` (pure, static) and
  `HackRF.sweep_passes(...)`: group `sweep()` rows into whole passes and
  yield one contiguous, frequency-sorted float32 array per pass
  (`start`, `stop`, `bin_width`, `points`, `level`, `segments`,
  `contiguous`). The pass boundary is segment revisit, the rule
  `monitor_frequencies` learned from hardware in 1.1.0 -- real `hackrf_sweep`
  stamps each row individually, so any consumer grouping by timestamp emits
  partial spectra on a real board while passing against stubs that share one
  stamp per pass. That rule now has a name and tests instead of living
  inside one method. Gaps between segments are NaN with `contiguous: False`.
  `sweep_passes()` closes the row generator on early exit, so breaking out of
  the loop still reaps `hackrf_sweep`.
- `constants.RECOMMENDED_LNA = 32` and `RECOMMENDED_VGA = 28`, with the
  2026-09-17 rationale (16/20 produced ~3-bit captures on a typical
  antenna). The API defaults on `capture()`/`open_receiver()`/`sweep()` are
  unchanged for compatibility; `examples/collect_sample_data.py` now reads
  the constants instead of repeating the numbers, and new consumers should
  reference them by name.

### Fixed
- `PersistentReceiver.blocks()` could swap I and Q for the rest of a stream.
  A pipe may return fewer bytes than `read1()` asked for, so a raw chunk can
  end mid-pair; `blocks()` handed each chunk straight to `decode_iq`, which
  drops an odd trailing byte, and from that point every sample's I and Q
  were exchanged -- power statistics stay healthy while the phase is
  garbage. `capture()`'s stream path already carried the odd byte forward;
  `blocks()` now does the same, through the carry buffer `read()` uses, so
  the two can be mixed on one receiver. Two regression tests feed odd-sized
  chunks directly and check the decoded ramp byte-for-byte. Anything that
  streamed through `open_receiver().blocks()` (the `waterfall_persistent` and
  `persistent_capture` examples, downstream `IQSource` adapters) is affected.

## [1.1.0] - 2026-09-19

Hardening-and-verification release: process lifecycle, cross-platform
support, CLI/API surface, and docs. Everything here is hardware-verified on
Windows and Linux against real boards. Behavior changes: `sweep()` edges now
snap outward to whole MHz; `monitor_frequencies()` reads the covering bin
(not a segment mean) and emits one complete update per sweep pass.

### Added
- Linux promoted from experimental to hardware-verified. Verification run
  2026-09-19 on Debian 12 (bookworm, kernel 6.12.95, Dell Latitude 7420)
  with `hackrf` 2022.09.1 and firmware 2024.02.1: full test suite including
  all hardware tests, 227/227, cross-checked the same day on Windows with
  hardware at 227/227 on identical bytes. Per the platform policy, Linux
  re-enters the CI matrix under the same standards as Windows (85% coverage
  gate, hardware evidence for core changes), which also returns the Linux
  `pdeathsig` dead-man path to regression testing. The verification itself
  surfaced the two process-lifecycle bugs fixed below (frozen-writer USB
  claim leak; open-retry race) -- the strongest possible argument for
  requiring it. Debian-family setup notes and the verification sequence are
  merged into the main README (Linux Setup section); platform language
  updated in both READMEs and CONTRIBUTING; macOS remains experimental
  pending its own board run.
- Housekeeping: `hackrfpy/tests/fm_testdata/` outputs are regenerable and
  were never meant to be committed; the `.gitignore` entry pointed at the
  wrong path (`tests/fm_testdata/`), so three generated files were tracked.
  Path fixed, files untracked.
- Type annotations across the entire shipped package, and `mypy` promoted to a
  blocking CI gate (`disallow_untyped_defs`). The package has always shipped a
  `py.typed` marker, which tells downstream type-checkers the inline annotations
  are real; previously only 1 of ~114 definitions was annotated, so that marker
  was a false promise. It is now enforced.
- `HostOps` protocol (`_host.py`) making the contract between `HackRF` and the
  command mixins explicit and type-checkable. The mixins call ~27 methods on
  `self` that live on the host class; that dependency was previously implicit in
  a comment. Runtime composition and MRO are unchanged.
- Continuous integration: GitHub Actions workflow running the test suite across
  Windows, Linux, and macOS on Python 3.11-3.13, plus a ruff + mypy lint job.
- CLI test suite covering argument parsing, the mode state file, preset
  resolution, `info`/`detect`/`doctor`, `rx`/`tx`/`sweep` dispatch, and the
  module-level exit-code mapping. Overall coverage raised from 73% to 86%
  (`cli.py` from 12% to ~98%).
- Community health files: `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`,
  `SECURITY.md`, issue templates, and a pull request template.
- `examples/channel_monitor.py`: live multi-channel power meter driven by
  `monitor_frequencies` (one continuous sweep, ASCII bar output, no plotting
  extra) -- the library's sweep-backed monitoring style previously had no
  example.
- `examples/tx_test_tone.py`: the first and only transmitting example. A
  constant-wave test tone behind the deliberate RX->TX mode switch, with a
  required and capped duration (10 s), a deliberately low default TX gain, the
  RF amp never enabled, and `--print-cmd` dry-run support.
- `tests/collect_real_FM_data.py`: records one named FM broadcast station as a
  reference dataset for comparison against a hardware receiver implementation.
  Writes the IQ + SigMF sidecar plus a machine-readable `.report.json` pinning
  down exact settings, firmware/tools versions, raw-IQ health (power, clipping,
  DC), and an FM-discriminator check for the 19 kHz stereo pilot with its SNR
  -- the definitive "this really is the station" test. Deliberately split from
  `tests/collect_real_data.py`, which freezes tiny verbatim parser fixtures.
- `tests/collect_fm_testdata.py`: repeatable FM test-data generator with a
  five-stage hardware pipeline -- discover (top-N sweep candidates), calibrate
  (walks LNA/VGA until peak amplitude lands in [0.25, 0.70]), verify (short
  probe per candidate; the 19 kHz pilot must show at the tuning offset before
  any full recording, making the script robust to time-of-day and weather
  propagation changes), record (station parked at +300 kHz, clear of the DC
  spike), validate. Falls back (`--fallback auto|always|never`) to a
  deterministic synthetic FM recording (fixed-seed; byte-identical every run)
  in the identical int8 + SigMF format, so downstream pipelines are never
  blocked by RF conditions or a missing board. Reports log every candidate
  tried with its pilot SNR, keeping runs at different times comparable.
- Per-capture validation in `examples/collect_sample_data.py`: short reads,
  dead/quiet front end, gain-induced clipping, stuck DC, and ADC utilization
  (peak amplitude < 0.1, i.e. fewer than ~13 of 127 int8 codes) are flagged.
  Validation is band-aware: bands are tagged `continuous` (fm), `bursty`
  (airband, ism433, ism915), or `scheduled` (noaa), and low utilization is a
  hard SUSPECT only for continuous bands -- on bursty bands a quiet window is
  correct data and is annotated as a noise-floor reference instead. A
  peak-to-median burst-ratio metric reports detected activity. Suspect
  captures are kept on disk but flagged on stderr, marked in the generated
  sample-data README, and the script exits 2 so a bad collection run cannot
  silently ship. (Motivated by a real 2026-09-17 run whose captures spanned
  only +/-4 of 127 int8 codes -- effectively 3-bit recordings -- while passing
  every earlier check.)
- `--hunt` / `--hunt-secs` in `examples/collect_sample_data.py`: for bursty
  bands, probe in 100 ms slices until a transmission appears (burst ratio
  >= 10 dB), then take the real capture -- so an ISM sample can be made to
  actually contain a burst (e.g. by pressing a key fob during the hunt window).
- The generated sample-data README now annotates each IQ file as a
  *(noise-floor reference)* or *(burst captured)*.
- `.gitignore`: `tests/fm_testdata/` (deterministic, regenerable output).
- `tests/test_interrupt_clean.py`: the clean-interrupt contract as a tested
  guarantee on BOTH platforms, replacing the "untested on Windows" caveat in
  `core.py`. The stub child now records WHICH signal it caught, so the tests
  distinguish the clean interrupt (SIGINT on POSIX; SIGBREAK from
  CTRL_BREAK_EVENT on Windows, traversing the `.bat` launcher layer like the
  real tools) from the `terminate()` escalation -- previously a broken
  CTRL_BREAK path could hide behind a working escalation. Also asserted:
  output written by the child's interrupt handler is drained into `stop()`'s
  result (the no-truncated-capture contract), and a child that ignores the
  interrupt is still reaped and reported unclean. The Windows CI leg proves
  the Windows path on the next push.
- OS dead-man for handle-mode children (closes the long-standing
  `TODO(os-deadman)` in `core.py`): the atexit backstop never runs on
  SIGKILL / TerminateProcess, so a hard-killed parent could leave a
  transmitter on the air. Now the OS itself ends the child when the parent
  dies: Linux children set `PR_SET_PDEATHSIG` to SIGINT in preexec (the
  CLEAN interrupt -- the dead-man is the flush path, with a `getppid()`
  check closing the fork-window race), and Windows children are assigned to
  a Job Object with `KILL_ON_JOB_CLOSE` (terminating the whole
  `.bat` -> python tree; the job handle lives on the `_Process`). macOS has
  no equivalent primitive; the atexit backstop remains the net there,
  documented. Gated exactly like the atexit registry: TX always, RX unless
  `backstop_rx=False`. `tests/test_deadman.py` proves it with a real
  SIGKILL of an intermediate parent on POSIX -- the child dies AND its
  interrupt handler ran -- plus the opt-out gate; the Windows Job Object
  leg proves on the next CI push.
- No-board detection reported nothing useful on Linux: `hackrf_info` there
  prints its version lines and "No HackRF boards found." to STDOUT and
  exits 1 with an empty stderr, so `detect()` raised on the exit code and
  discarded everything -- `problem` came back blank and `tools_version`
  `None`. `detect()` now parses whatever the tool printed regardless of
  exit code and reports the tool's own words, and tool errors in general
  fall back to the last stdout line when stderr is empty. Found and
  verified against the real 2023.01.1 Linux binaries (no board attached);
  regression tests pin both behaviors.
- Documentation refresh across both READMEs and CONTRIBUTING: the root
  README's claim that an OS-level dead-man was "not yet implemented" (it now
  is, and is tested), four dangling links to a `project_summary.md` that does
  not exist (scope statements are now inline), the CLI reference extended
  with `monitor`, `scan`, `sweep -o/-B/-I`, and `tx --cw`, the
  `monitor_frequencies` notes now state the covering-bin semantics, the
  package README's features/platform/transmit sections updated for the
  lifecycle-safety work, CONTRIBUTING's "mypy (advisory for now)" corrected
  to blocking, and the PR checklist extended (changelog entry, docstring
  gate, coverage gate).
- SigMF spec compliance is now tested, not trusted: the official
  `sigmf` package joined the dev dependency group, and the sidecar writer's
  output is validated with it -- including that the `hackrf` extension is
  DECLARED, not just used (a strict-validator rejection that regressed once
  pre-1.0). GNU Radio / IQEngine interop is a tested property.
- Docstrings across the entire public API: every public method on
  `HackRF` and `PersistentReceiver`, both classes, and the module-level
  functions -- 60 docstrings where `help()` previously returned nothing.
  The documentation used to live only in `#` comments, invisible to
  `help()`, IDE tooltips, and doc generators; the comments (which carry the
  rationale) remain, and the docstrings carry the contract. Includes the
  print-cmd caveat on `transmit`/`transmit_cw`: duration bounds are
  enforced parent-side, so a copied `--print-cmd` argv carries NO time
  bound. `tests/test_docstrings.py` gates the whole surface so it cannot
  drift back to undocumented.
- CLI caught up with the library, each command with tests:
  `hrf tx --cw` (a bounded CW test tone; requires `-d/--duration` because an
  unbounded carrier is exactly the orphan-transmitter risk the library
  exists to prevent; `--cw-amplitude` defaults below full scale),
  `hrf monitor` (sweep-backed multi-frequency power to stdout),
  `hrf scan` (per-frequency capture power), and `hrf sweep -o FILE` with
  `-B` / `-I` binary passthrough (which refuse the CSV stdout path, since
  that output is unparsed).
- Thread-safety documented (rescued by the roadmap-comment cleanup; it was
  recorded nowhere else): a `HackRF` instance is not safe to share across
  threads -- per-instance mutable state (`last_params`, persisted mode,
  logging wiring) and per-child drain threads. One instance per thread;
  instances are cheap. In the README and on the class.
- `hackrfpy.__version__`, resolved from installed package metadata
  (`importlib.metadata`), with a `0.0.0+unknown` fallback for uninstalled
  checkouts.
- `examples/fm_demod_to_wav.py`: the missing last mile -- demodulate a
  captured broadcast-FM IQ file to an audible mono 16-bit WAV using only
  numpy and the stdlib. Channelize (staged windowed-sinc decimation to
  200 kHz), FM-discriminate, 75 us de-emphasis (`--deemph 50` for regions
  using 50 us), 15 kHz audio lowpass to a 50 kHz WAV. Handles off-center
  stations via `--offset` (e.g. 300e3 for `collect_fm_testdata.py` output)
  and prints a multiplex readout proving the 19 kHz pilot, 38 kHz stereo
  subcarrier, and 57 kHz RDS are present in the discriminator output.
  Developed and verified against the 2026-09-17 98.1 MHz reference capture:
  the output audio shows music-shaped spectra, syllabic-band envelope
  modulation, and spectral flatness 0.09 (structured content, not noise).

### Changed
- CI platform policy: the test matrix contains hardware-verified platforms,
  held to an 85% minimum coverage gate (`--cov-fail-under=85`) on every leg;
  with Linux verified (see Added), the matrix is Windows (primary), Linux,
  and macOS pending its own verification. Codecov reporting moved to the
  Windows 3.12 leg.
- CONTRIBUTING policy rewrite to match: 85% minimum coverage, the
  hardware-verified-platforms rule, and a new requirement that any change
  under `src/hackrfpy/` include evidence of a full-suite run (hardware tests
  passing) on Windows with a real board -- CI cannot attach hardware, so
  that gate is enforced by review. The `needs_tools` test category (real
  binaries on PATH, no board needed) is now documented, which is why
  passed/skipped counts differ between machines.
- Second documentation pass: the root README's local-install line pinned a
  two-versions-stale wheel name (now a wildcard), its testing notes still
  described the Windows CTRL_BREAK path as untested (it now points at the
  tests that prove it), and its repo tree was missing three examples; the
  package README's platform section now records the real-binaries Linux
  verification and the Windows-EXE-on-Linux non-goal, and gained a CLI
  quick-start.
- Library diagnostics now go through the standard `logging` module instead of
  `print()`. Records are emitted on the `hackrfpy` logger: warnings at
  `WARNING`, verbose progress messages at `INFO`. A consumer can now route,
  reformat, or silence hackrfpy's output like any other library.
  - **Diagnostics no longer touch stdout.** `print_message` previously wrote to
    stdout, so `hrf sweep -v > out.csv` prepended `[*] mode: rx` into the CSV.
    stdout is now reserved for data (sweep CSV, IQ on `-r -`) and explicitly
    requested output (`--print-cmd`). Diagnostics go to stderr.
  - Console behavior is unchanged for scripts and the CLI: warnings still appear
    with no setup at all, and `verbose=True` / `-v` still prints progress. If the
    host application has configured logging, hackrfpy stays out of the way and
    simply propagates records to it.
- Packaging classifiers: removed the contradictory `Operating System ::
  OS Independent` (the library shells out to the Windows `hackrf-tools`
  binaries and Linux/macOS operation is unverified), leaving `Operating System
  :: Microsoft :: Windows`. Development status raised from `3 - Alpha` to
  `5 - Production/Stable` to match the 1.0.0 release.
- Ruff configuration added (`line-length = 100`, `select = ["E", "F", "W"]`), and
  the codebase made lint-clean so the CI lint job is meaningful.
- `examples/persistent_capture.py` rewritten to match its name and the README's
  description: a gapless segment collector draining ONE long-lived
  `open_receiver()` stream into back-to-back `seg_NNN.iq` files with SigMF
  sidecars (contrast with `capture(segment_secs=...)`, whose per-file process
  re-open leaves a short gap between files). The file had been a near-duplicate
  of `waterfall_persistent.py` whose own header pointed at the wrong filename.
- `examples/waterfall_persistent.py` absorbed the improvements stranded in that
  duplicate: frame-averaged spectra, DC/LO-leakage spike suppression, and
  large-block reads so the pipe drains fast enough to keep `hackrf_transfer`
  streaming at 10 Msps.
- `hackrfpy/README.md` examples list corrected (`persistent_capture.py` entry
  now matches the code) and extended with the new examples, including a new
  Transmit section.
- `examples/collect_sample_data.py` defaults: collects three bands (fm,
  ism433, ism915) instead of one, and exposes `--lna` / `--vga` with defaults
  raised to 32 / 28 (the old library defaults of 16 / 20 produced the 3-bit
  captures described above).
- `tests/collect_real_FM_data.py` defaults: gains raised to LNA 32 / VGA 28,
  and default sample rate raised from 2 Msps to 8 Msps -- the HackRF's
  baseband filter bottoms out at 1.75 MHz, so rates under 8 Msps admit
  aliases; a reference recording deserves the alias-free version at the price
  of larger files.
- `tests/collect_fm_testdata.py` captures at an integer multiple of the
  requested output rate that clears 8 Msps and decimates in software
  (windowed-sinc FIR) back down, so output files are unchanged (2 Msps int8 +
  SigMF by default) while discovery and demodulation run alias-free. Offline
  verification: an interferer 1.7 MHz off-channel, which a direct 2 Msps
  capture folds onto the demod region, is suppressed ~45 dB while the pilot
  survives at ~72 dB SNR.

### Fixed
- `monitor_frequencies()` emitted partial updates several times per sweep
  pass on real hardware: the pass boundary was a timestamp change, but real
  `hackrf_sweep` timestamps each row individually (the test stubs shared one
  timestamp per pass, which hid it), so over a wide span most watched
  frequencies read `None` in every update -- seen live as a wall of `--`.
  The boundary is now the sweep wrap (a segment arriving a second time),
  which is timestamp-independent; every update covers every watched
  frequency the span covers, pinned by a regression test with per-row
  timestamps. The `channel_monitor.py` example also now redraws its meter
  in place (ANSI, Windows VT enabled, scrolling fallback when piped)
  instead of scroll-printing each frame.
- Abandoning a live stream could leak a child that held the USB claim for
  the rest of the process: with the consumer gone, the 64 KB stdout pipe
  fills in milliseconds at capture rates and the child blocks inside
  write(); hackrf tools' SIGINT/SIGTERM handlers only set an exit flag that
  a blocked write never returns to check, and the breakout teardown ended
  at an unreaped terminate() -- so hackrf_transfer stayed frozen in
  write(), and every later open in the same process failed
  `hackrf_open() failed: Resource busy (-1000)`. Found on the Linux
  hardware verification run: a wall of 7 failures starting immediately
  after the two stream-breakout tests, unmoved by open-retries (the claim
  was held, not slow to release). Teardown now gives the clean interrupt a
  short window with the pipe open (well-behaved children still flush and
  exit cleanly -- tested), then closes the read end so a frozen write
  becomes EPIPE and the child can die (the kernel releases the USB claim
  on any death), then completes the terminate -> kill ladder. Three
  regression tests reproduce the frozen-writer state with a deaf, flooding
  stub and pin bounded teardown, immediate reopen, and the preserved
  clean-exit window.
- Rapid back-to-back device operations could fail with
  `hackrf_open() failed: Resource busy (-1000)`: after a `hackrf_*` child
  exits, the kernel takes a moment to release its USB claim, and the next
  open can lose that race -- found on the first real-hardware Linux run,
  where 7 hardware tests failed with exactly this error (Windows' USB stack
  never exposed it). The library now absorbs it with bounded, backed-off
  retries in every acquisition mode: blocking/timed runs re-invoke, and
  streaming paths (sweep, monitor, the persistent receiver) respawn only if
  the child died busy BEFORE yielding anything -- once data has flowed, a
  busy error cannot be a stale-claim race and is raised as-is. Tunable via
  `busy_retries` (default 3) and `busy_backoff` (0.25 s, doubling);
  `busy_retries=0` restores fail-fast. The test stub can now simulate the
  race (`busy_fails=N`), and five tests pin the behavior across modes.
- The `atexit` backstop never reaped an orphaned `PersistentReceiver`.
  `PersistentReceiver` registers itself in the live-handle registry, whose
  shutdown hook calls `if h.is_alive(): h.stop()` -- but `is_alive()` did not
  exist on the class, so the resulting `AttributeError` was swallowed by the
  hook's bare `except Exception` and the receiver was silently left running.
  Found by the typing pass; `is_alive()` added and pinned with a regression test.
- Reading from a closed `PersistentReceiver` raised a bare
  `TypeError: 'NoneType' object is not iterable` instead of a typed error; it now
  raises `HackRFDeviceError` with an actionable message.
- `sweep_stream(..., print_cmd=True)` would hand `StreamCtx` a `None` and crash;
  it now raises `HackRFValueError` pointing at `sweep(..., print_cmd=True)`.
- Unbounded memory growth on long-lived RX/TX handles: `_Process` drained child
  stdout/stderr into lists that were never trimmed, so an open-ended capture or
  repeat transmit retained every per-second stats line for the life of the
  process. Both drain paths now share a 64 KB cap (`_DRAIN_CAP`).
- `transmit()` now verifies the source file exists *before* arming TX and
  spawning `hackrf_transfer`, raising `HackRFEnvironmentError` instead of
  failing with a generic non-zero exit from the tool. The TX-mode gate is still
  checked first, and `print_cmd` dry runs skip the check.
- SigMF sidecars now declare the `hackrf` namespace in `core:extensions`.
  Previously the `hackrf:*` gain keys were written without declaring the
  extension, which strict SigMF validators reject.
- Removed unreachable dead code in `core.py` (an orphaned `return load_iq(...)`
  after a `return`, referencing three undefined names).
- The test suite no longer writes a stray `capture.sigmf-meta` into the working
  directory on every run.
- `CITATION.cff` version and release date corrected to `1.0.0` / `2026-06-16`,
  aligning the citation metadata with `pyproject.toml` and the tagged release.
- Removed a stray `hackrfpy/capture.sigmf-meta` at the package root, left over
  from a July test run at 433.92 MHz.
- `examples/fm_demod_to_wav.py` de-emphasis was accidentally quadratic: each
  64 K block was convolved against a full-block-length geometric kernel
  (~5e10 multiply-adds for a 2 s / 8 Msps capture), stalling the script after
  the multiplex readout. The kernel is now truncated where its weight falls
  below 1e-9 (a few hundred taps at 200 kHz); a 2 s reference file demodulates
  in ~3 s end to end, with output identical to within 1 LSB. Stage timings are
  now printed so a future stall is self-locating.
- `sweep()` / `sweep_to_file()` silently truncated the TOP of the requested
  band: both MHz edges were floored, so `sweep(433.9e6, 434.1e6)` ran
  `433:434` and never covered 434.0-434.1 MHz even while warning about the
  snap. Edges now snap OUTWARD (floor the low edge, ceil the high edge) so
  the swept range always contains the requested band; the warning text says
  so.
- `monitor_frequencies()` reported the MEAN dB of the whole covering sweep
  segment as the power "at" a frequency, diluting a narrowband carrier
  toward the noise floor (a -20 dB carrier in one bin of a 10-bin segment
  read as -74). It now reads the bin covering the frequency (max of that
  bin +/-1 for tuning slop). Behavior change for `examples/channel_monitor.py`
  and any monitor consumer: readings of narrowband signals rise to their
  true level.
- Handle-mode output was not visible to the parent until process exit unless
  the child flooded: the drain thread read pipes with `BufferedReader.read(N)`,
  which blocks until N bytes (64 KB) accumulate, so small periodic writes --
  e.g. hackrf_transfer's ~60-byte-per-second stats lines -- sat invisible for
  what would be ~18 minutes of real capture. Now `read1()`: bytes appear in
  the drain as soon as the child writes them. Found by the new clean-interrupt
  tests; also cut the test suite's wall time roughly in half by removing the
  same latency from every stubbed lifecycle test. (Found by the new
  clean-interrupt tests.)
- `_Process.stop()`'s escalation fired `terminate()` and returned without
  reaping: a child that ignored the interrupt could outlive `stop()`, and
  `result()` reported `returncode None`. The escalation is now a bounded,
  reaped ladder (interrupt -> terminate -> kill), so `stop()` always returns
  with the child dead and a real exit status. (Found by the new
  clean-interrupt tests.)
- `from_device()` guarded its parsed-info invariant with a bare `assert`,
  which `python -O` strips, letting raw text flow onward; it now raises
  `HackRFDeviceError`.

## [1.0.0] - 2026-06-16

Initial public release.

### Added
- Python wrapper and non-GUI command-line tool (`hrf`) for the HackRF One,
  driving the `hackrf-tools` binaries directly (no libhackrf bindings).
- Receive: bounded and streaming capture, with decode to `complex64` and
  self-describing SigMF (`.sigmf-meta`) sidecars.
- Spectrum sweep with streaming CSV parsing.
- Transmit: file playback and constant-wave source, guarded by an explicit
  operating-mode gate (transmit refuses unless the instance is switched to TX
  mode, which emits a one-time safety banner) and a TX gain ceiling.
- Device management passthroughs (clock, Opera Cake, SPI flash, debug) and
  preflight `info` / `detect` / `doctor` helpers.
- Cross-platform process lifecycle handling with best-effort clean interrupt
  (SIGINT on POSIX, CTRL_BREAK on Windows) and an atexit backstop for live
  RX/TX handles.
- Validation layer with hard-range checks, gain snapping to real device steps,
  and a parameter readback (`last_params`) reflecting the values actually used.

[Unreleased]: https://github.com/LC-Linkous/hackRF_python/compare/V1.4.0...HEAD
[1.4.0]: https://github.com/LC-Linkous/hackRF_python/compare/V1.3.1...V1.4.0
[1.3.1]: https://github.com/LC-Linkous/hackRF_python/compare/V1.3.0...V1.3.1
[1.3.0]: https://github.com/LC-Linkous/hackRF_python/compare/V1.2.0...V1.3.0
[1.2.0]: https://github.com/LC-Linkous/hackRF_python/compare/V1.1.0...V1.2.0
[1.1.0]: https://github.com/LC-Linkous/hackRF_python/compare/V1.0.0...V1.1.0
[1.0.0]: https://github.com/LC-Linkous/hackRF_python/releases/tag/V1.0.0