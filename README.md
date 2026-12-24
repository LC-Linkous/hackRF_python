# hackRF_python

[![PyPI version](https://badge.fury.io/py/hackrfpy.svg)](https://badge.fury.io/py/hackrfpy)
[![Python versions](https://img.shields.io/pypi/pyversions/hackrfpy.svg)](https://pypi.org/project/hackrfpy/)
[![PyPI - Wheel](https://img.shields.io/pypi/wheel/hackrfpy.svg)](https://pypi.org/project/hackrfpy/)
[![Downloads](https://static.pepy.tech/badge/hackrfpy)](https://pepy.tech/project/hackrfpy)
[![License: GPL v2](https://img.shields.io/badge/License-GPL_v2-blue.svg)](https://www.gnu.org/licenses/old-licenses/gpl-2.0.en.html)
[![Tests](https://github.com/LC-Linkous/hackRF_python/actions/workflows/tests.yml/badge.svg)](https://github.com/LC-Linkous/hackRF_python/actions/workflows/tests.yml)
[![codecov](https://codecov.io/gh/LC-Linkous/hackRF_python/branch/main/graph/badge.svg)](https://codecov.io/gh/LC-Linkous/hackRF_python)


## An UNOFFICIAL Python CLI + scripting wrapper for the HackRF One

A non-GUI Python wrapper and command-line tool for the [HackRF One](https://greatscottgadgets.com/hackrf/one/) software-defined radio. Designed to work on Windows, also works on other OS.

This repository uses official resources and documentation but is **NOT** endorsed by Great Scott Gadgets or the HackRF project. See the [references](#references) section for further reading. See the [official HackRF documentation](https://hackrf.readthedocs.io/) and the [GitHub project](https://github.com/greatscottgadgets/hackrf) for official documentation of device behavior.

This is a library designed to work on Windows. Historically, that has been difficult, but there have been improvements the last few years. There still exists a gap with some functional needs and installer streamlining. Unlike libraries that bind to `libhackrf` through C extensions, this library interfaces directly with the standard `hackrf-tools` command-line binaries (`hackrf_info`, `hackrf_transfer`, `hackrf_sweep`, and the device-management tools). There are no compiled bindings to build, which is what makes it practical to install and run on Windows. The cost of that choice is that the host `hackrf-tools` binaries must be installed and reachable; see [Requirements](#requirements).

This README documents the library's methods, the operating envelope it enforces, and the exact `hackrf-tools` invocation each method builds, with runnable examples in the `examples/` directory. While the library does argument validation, it is **not exhaustive**, and the device and binaries do their own checks. It is strongly advised to read the official documentation before scripting your HackRF, especially before transmitting. **Transmitting into the wrong load, band, or power level can damage your device, connected equipment, or violate radio regulations.**

The primary GitHub: [https://github.com/LC-Linkous/hackRF_python](https://github.com/LC-Linkous/hackRF_python)


## Table of Contents

* [The HackRF One Device](#the-hackrf-one-device)
* [How This Library Works (Architecture)](#how-this-library-works-architecture)
* [Library Usage](#library-usage)
    * [Local Install Using UV](#local-install-using-uv)
    * [Installing hackrf-tools](#installing-hackrf-tools)
    * [Linux Setup (Debian)](#linux-setup-debian)
* [Requirements](#requirements)
* [Structure](#structure)
* [The Operating Envelope](#the-operating-envelope)
* [Operating Modes and the TX Gate](#operating-modes-and-the-tx-gate)
* [Running Tests](#running-tests)
* [Error Handling](#error-handling)
* [Example Implementations](#example-implementations)
    * [Preflight: Checking Your Environment](#preflight-checking-your-environment)
    * [Detecting and Identifying Hardware](#detecting-and-identifying-hardware)
    * [Device Info](#device-info)
    * [Bounded Capture to a File](#bounded-capture-to-a-file)
    * [Checking a Capture for Lost Samples](#checking-a-capture-for-lost-samples)
    * [In-Memory Capture (no file)](#in-memory-capture-no-file)
    * [Live Streaming with Clean Shutdown](#live-streaming-with-clean-shutdown)
    * [Spectrum Sweep](#spectrum-sweep)
    * [Scan-then-Capture Pipeline](#scan-then-capture-pipeline)
    * [Transmitting](#transmitting)
    * [Reading Recordings Back](#reading-recordings-back)
    * [Diagnostics and Checking Tools](#diagnostics-and-checking-tools)
    * [Sample Data (no board required)](#sample-data-no-board-required)
    * [Runnable Examples](#runnable-examples)
* [Method Reference](#method-reference)
    * [Receive / Capture](#receive--capture)
    * [Sweep](#sweep)
    * [Transmit](#transmit)
    * [Info and Preflight](#info-and-preflight)
    * [Device Management (advanced)](#device-management-advanced)
    * [Decoding and File Helpers](#decoding-and-file-helpers)
    * [Power and Relative Calibration](#power-and-relative-calibration)
    * [Mode, Validation, and Feedback](#mode-validation-and-feedback)
* [Device Capability Coverage](#device-capability-coverage)
* [CLI Reference](#cli-reference)
* [Library Development](#library-development)
* [Notes for Beginners](#notes-for-beginners)
    * [Vocab Check](#vocab-check)
    * [What an SDR Is (and Isn't)](#what-an-sdr-is-and-isnt)
    * [Some General HackRF Notes](#some-general-hackrf-notes)
* [FAQs](#faqs)
* [References](#references)
* [Licensing](#licensing)


## The HackRF One Device

The [HackRF One](https://greatscottgadgets.com/hackrf/one/) is a wide-band, half-duplex software-defined radio from Great Scott Gadgets. It tunes from 1 MHz to 6 GHz and samples at up to 20 Msps (2 Msps floor). It is **half-duplex** (it receives or transmits, but never both at once) and **8-bit**: samples are quantized to signed 8-bit I and Q, interleaved. That interleaved int8 I/Q is the native format this library reads and writes, on both the receive and transmit paths.

Because there is one radio and it can't do both directions at once, the library carries an explicit operating mode (RX or TX), with a deliberate gate before transmit — see [Operating Modes and the TX Gate](#operating-modes-and-the-tx-gate).

Official documentation is at [hackrf.readthedocs.io](https://hackrf.readthedocs.io/); the firmware and tools source is at [github.com/greatscottgadgets/hackrf](https://github.com/greatscottgadgets/hackrf). Those track firmware and tooling more closely than this repo will — read them before driving the hardware experimentally.


## How This Library Works (Architecture)

**The library does not talk to the HackRF directly. It runs the `hackrf-tools` binaries as subprocesses and manages their input, output, and lifecycle.** When you call `h.capture(...)`, the library builds a `hackrf_transfer` command line, launches it, and — depending on how you asked for the data — waits for it, times it, streams its stdout, or hands you a controllable process handle.

Wrapping the binaries instead of binding the C library shapes everything downstream:

* **No compiled dependencies.** This is the largest change from previous versions of this tool and other Python libraries. There is no `libhackrf` to link, no build step, and no wheel that has to match your platform's C toolchain. The tradeoff is that the binaries for the SDR are a *system* dependency you install separately, but it is what lets this library run on Windows without managing multiple installs.
* **The library manages the hackrf-tools child processes.** It handles draining stdout/stderr without deadlocking, stopping hackrf_transfer cleanly so recordings aren't truncated mid-sample-pair, reaping children when a consumer exits early, and shutting down the transmitter if the script dies. Tests cover these paths.
* **Everything funnels through one method.** Every binary invocation goes through `_run(argv, mode=...)`. The `mode` selects the lifecycle: `blocking` (run to completion), `timed` (run N seconds then stop), `handle` (return a controllable process), or `stream` (yield output as it arrives). Centralizing this is what makes the lifecycle testable.
* **The library yields `complex64`; it does not interpret samples.** Decoding interleaved int8 to normalized `complex64` is the boundary. Filtering, demodulation, FFTs, waterfalls — deliberately *not* in the library API; this project is transport + control, and signal processing belongs downstream. The `examples/` directory may *demonstrate* downstream processing (`fm_demod_to_wav.py` turns a capture into audible audio) precisely to show where the boundary sits.


## Library Usage

This is a development repository. The installable package lives in the `hackrfpy/` subdirectory (the one with `pyproject.toml`).

Several usage examples are in the [Example Implementations](#example-implementations) section; runnable versions live in the `examples/` directory.


### Local Install Using UV

This project is set up for [uv](https://docs.astral.sh/uv/) with a `src/` layout and PEP 735 dependency groups.

```bash
# install uv (if not already)
pip install uv

# navigate to the package directory (the one with pyproject.toml)
cd hackrfpy

# create the venv, install numpy + the dev group, and editable-install
# hackrfpy. Writes uv.lock + .python-version.
uv sync

# add plotting deps (matplotlib) when running the examples
uv sync --extra plotting
```

To build a distributable wheel:

```bash
# produces dist/ in the package directory
uv build
pip install dist/hackrfpy-*-py3-none-any.whl   # match the version uv build produced
```

You can use another package manager if you prefer; the package metadata is all in `pyproject.toml`. Manual install equivalents:

```bash
pip install "hackrfpy[plotting]"   # library + example plotting deps
pip install -e .                   # editable, library only
```


### Installing hackrf-tools

This library requires the `hackrf-tools` binaries on the host. They are **not** a pip dependency; they are installed at the OS level. This package cannot install them.

Only the command line tools are required. (`hackrf_info`, `hackrf_transfer`, `hackrf_sweep`, and the device-management utilities). 

* **Linux:** `sudo apt install hackrf` (Debian/Ubuntu) or your distribution's equivalent — full setup notes in [Linux Setup (Debian)](#linux-setup-debian) below.
* **macOS:** `brew install hackrf`.
* **Windows:** Great Scott Gadgets publishes the tools as CI build artifacts for some workflow runs. You do **not** need GNU Radio, SoapySDR, or a full SDR distribution. If you have radioconda installed, then you have the binaries, and GNU Radio and a full conda environment you don't need for this library. Download the prebuilt `hackrf-tools` from the [Great Scott Gadgets github](https://github.com/greatscottgadgets/hackrf) (or via a package manager that provides them). 

    1. Sign in to GitHub (artifact downloads need it) and open the [Actions tab](https://github.com/greatscottgadgets/hackrf/actions) of the HackRF repo.
    2. Click a recent successful workflow run (one with a green check).
    3. Under **Artifacts** on the run page (files at the bottom of the page, link at the top), download the Windows build — a zipped folder of the binaries.
    4. Unzip it, then either add the folder to your `PATH` or pass it as `HackRF(tools_dir=r"C:\path\to\hackrf-tools")`. The library resolves `hackrf_transfer.exe` etc. by extension, so a bare-name `PATH` entry is not required.

Verify the install before scripting:

```bash
hackrf_info
```

If that prints a board (or at least runs), the binaries are reachable. If it is not on your `PATH`, use `HackRF(tools_dir=...)` in Python, `hrf --tools-dir` on the command line, or set the `HACKRFPY_TOOLS_DIR` environment variable, which both read.

### Linux Setup (Debian)

**Linux is verified with real hardware** (2026-09-19: Debian 12 bookworm, kernel 6.12.95, `hackrf` 2022.09.1, firmware 2024.02.1 — full test suite including all hardware tests, 227/227) and sits in the CI matrix under the same standards as Windows (see the platform policy in `CONTRIBUTING.md`). Mechanics were additionally verified on Ubuntu 24.04 with `hackrf` 2023.01.1, so both tools versions are known-good. macOS remains experimental pending its own board run.

Unlike Windows, no artifact download is needed: `sudo apt install hackrf` installs all the `hackrf_*` binaries onto `PATH` (no compiling, no `tools_dir` configuration) **and** the udev rules for USB access. `hackrf_info` then has two healthy outcomes — with no board: version lines, then `No HackRF boards found.`, exit code 1 (the library reports this verbatim from `detect()`); with a board: `Found HackRF` with serial, board ID, and firmware.

**USB permissions — no sudo, no exceptions.** The package ships `/lib/udev/rules.d/60-libhackrf0.rules`, which grants the HackRF One (USB `1d50:6089`) to the **`plugdev`** group. Never run the tools or the library with `sudo`; join the group instead:

```bash
sudo usermod -aG plugdev "$USER"
# log out and back in (or `newgrp plugdev`), then REPLUG the board
hackrf_info          # must work without sudo before going further
```

The Python environment is identical to Windows (`uv sync`, then run everything through `uv run`). Without a board, the hardware-marked tests self-skip and everything else runs against stub binaries; with a board attached, the hardware tests run too. The verification sequence — the same run that verified Linux on 2026-09-19 — is:

```bash
uv run pytest -q                          # full suite, hardware included
uv run hrf detect                         # library sees the board
uv run hrf monitor 98.1M -d 10            # live sanity: FM power moves
uv run python examples/collect_sample_data.py   # validated captures
```

If you reproduce a fully green suite on another distribution or tools version, please report it (distribution, kernel, `hackrf` package version, firmware version) — each new combination widens the known-good record, and the original verification run surfaced two real process-lifecycle bugs, so running this sequence is not a formality.

| Symptom | Cause / fix |
|---|---|
| `hackrf_info: command not found` | `sudo apt install hackrf`; new shell |
| `No HackRF boards found.` | Board unplugged, bad cable/port, or DFU mode |
| Permission denied without sudo | `plugdev` group + replug (above) |
| Works as root only | Same — fix the group, don't keep sudo |
| Old tools version in apt | Fine for this library (verified with 2022.09.1 and 2023.01.1); build from source only if you need newer device features |
| Pointing `tools_dir` at the Windows `.EXE` bundle | Never works on Linux — each platform uses its own native tools |


## Requirements

The core library depends only on [numpy](https://pypi.org/project/numpy/) for sample decoding. The plotting examples additionally need matplotlib, grouped under the optional `[plotting]` extra:

```bash
# core library only
pip install hackrfpy
# with the plotting example dependencies
pip install "hackrfpy[plotting]"
```

matplotlib draws the example figures using a native GUI backend (TkAgg on Windows and most platforms, which ships with Python — no extra install). If a live window doesn't appear, your matplotlib may have selected a non-interactive backend; set one explicitly with `MPLBACKEND=TkAgg` before running.

Python 3.11+ is required (the library uses `tomllib` and modern typing). The examples default to common ISM/broadcast bands but take frequency arguments for other ranges.

Note that this is separate from the `hackrf-tools` binaries, which are a **system** dependency installed at the OS level, not via pip — see [Installing hackrf-tools](#installing-hackrf-tools).

## Structure

The public API is `from hackrfpy import HackRF`. Per-command methods live in mixin modules under `_commands/` and are composed onto the `HackRF` class in `core.py`, which holds shared state, binary resolution, the validation envelope, the `_run` process machinery, and IQ decoding. `constants.py` holds the operating envelope (frequency range, sample-rate range, gain tables, baseband filter set, the tool table).

```
hackRF_python/                  repo root (this README, CITATION, etc.)
├── README.md
├── hackrfpy/                   the installable package + its dev tree
│   ├── pyproject.toml
│   ├── README.md               package README (dev/install quickref)
│   ├── src/
│   │   └── hackrfpy/
│   │       ├── __init__.py
│   │       ├── core.py         HackRF class: _run, validation, decode, modes
│   │       ├── constants.py    the operating envelope (single source of truth)
│   │       ├── exceptions.py   typed exception hierarchy
│   │       ├── presets.py      band presets (user convenience)
│   │       ├── sigmf.py        SigMF sidecar write/read
│   │       ├── transfer_stats.py  overrun/statistics parser (hackrf_transfer -B)
│   │       ├── cli.py          the `hrf` command-line shell
│   │       ├── _stream_ctx.py  context manager for live streams
│   │       ├── _receiver.py    PersistentReceiver (open_receiver)
│   │       ├── _newlines.py    Windows stdout newline repair
│   │       ├── _host.py        typing protocol shared by the mixins
│   │       ├── py.typed
│   │       └── _commands/
│   │           ├── capture.py    CaptureMixin (hackrf_transfer -r)
│   │           ├── transmit.py   TransmitMixin (hackrf_transfer -t)
│   │           ├── sweep.py      SweepMixin (hackrf_sweep)
│   │           ├── info.py       InfoMixin (hackrf_info)
│   │           └── device.py     DeviceMixin (clock/spiflash/operacake/…, preflight)
│   ├── examples/
│   │   ├── capture_to_file.py
│   │   ├── scan_then_capture.py
│   │   ├── sweep_collect.py
│   │   ├── waterfall_realtime.py
│   │   ├── waterfall_persistent.py  single-freq FFT waterfall (persistent RX)
│   │   ├── device_explorer.py       detect + identify + capabilities (read-only)
│   │   ├── power_meter.py           live dBFS meter via capture_callback
│   │   ├── persistent_capture.py    multi-segment capture, one process
│   │   ├── benchmark.py             measure decode/throughput/latency
│   │   ├── calibrate.py             calibration workflow (Levels 2-3)
│   │   ├── channel_monitor.py       multi-frequency power meter (one sweep)
│   │   ├── tx_test_tone.py          the one transmitting example (gated, bounded)
│   │   ├── collect_sample_data.py   real sample-data collector (read-only)
│   │   ├── fm_demod_to_wav.py       capture -> audible WAV (downstream demo)
│   │   └── sample_data/             committed real recordings + SigMF + README
│   ├── tools/                    receive-only diagnostics and checking scripts
│   └── tests/
│       ├── conftest.py           cross-platform stub-binary factory
│       ├── collect_real_data.py  freezes real tool output as fixtures
│       ├── fixtures/             frozen hackrf_info / sweep / iq samples
│       ├── fm_reference/         reference FM captures and demodulated audio
│       ├── realtool/             builds the real hackrf_transfer for CI
│       └── test_*.py
```


## The Operating Envelope

Everything the library treats as a "limit" lives in `constants.py`, so there is exactly one place to edit as firmware evolves, and the tests import the same numbers they validate against. These describe the **library's checking envelope**, not live device state. Editing them changes what the library accepts, not anything on the board.

| Parameter | Value | Behavior |
|---|---|---|
| Frequency | 1 MHz – 6 GHz | **Reject-by-default** outside this. A 60 GHz value is almost always a typo for 6 GHz, which is exactly what reject-by-default catches. `--force` / `allow_out_of_spec` downgrades the reject to a warning. |
| Sample rate | 2 – 20 Msps | Reject outside. **Warn** below 8 Msps (the commonly recommended floor) without rejecting. |
| LNA (IF) gain | 0–40 dB, 8 dB steps | Snapped **down** to the real device step. A request that snaps to a different value is reported (e.g. `lna=30 → 24`). |
| VGA (baseband RX) gain | 0–62 dB, 2 dB steps | Snapped down, reported. |
| TX VGA gain | 0–47 dB, 1 dB steps | Snapped down. A value over the ceiling (default 47) is **rejected** as a likely order-of-magnitude typo. |
| Front-end amp | ~14 dB, on/off | Boolean only. |
| Baseband filter BW | discrete MAX2837 set | Auto-derived as ~0.75 × sample rate, snapped to the nearest supported value; explicit values are snapped too. |

Gain snapping and other safety notices are printed to **stderr** regardless of the verbose setting. This may be changed as the library is tested and made more stable.


## Operating Modes and the TX Gate

The HackRF is half-duplex, so the library carries an explicit mode: `rx` (default) or `tx`. Receiving, capturing, and sweeping require RX mode; transmitting requires TX mode. Switching to TX is a **deliberate, one-time action** that prints a safety banner. That means it is not something you can do by accident in the middle of a capture call.

```python
h = HackRF()
h.set_mode("tx")     # prints the TX-mode safety banner
h.require_mode("tx") # now passes; transmit() is allowed
```

The mode persists across CLI invocations (stored in a small state file), so `hrf mode tx` once, then subsequent `hrf tx ...` calls honor it. The gate exists because an accidental transmit is the one operation that can damage equipment or break the law; making it explicit is the point. Frequency is never policed on transmit (you may legitimately transmit anywhere in range); the gain ceiling guards only against a fat-finger.


## Running Tests

This is primarily for development. The suite uses [pytest](https://docs.pytest.org/) and must be run from the `hackrfpy` project directory (the one with `pyproject.toml`), since the `hardware` marker and pytest config live there.

```bash
# full suite (hardware tests self-skip with no device connected)
uv run pytest

# hardware-free only (explicitly skip device tests)
uv run pytest -m "not hardware"

# hardware only (requires a connected HackRF One)
uv run pytest -m hardware

# with coverage
uv run pytest --cov=hackrfpy --cov-report=term-missing
```

> **Note:** this is a configured uv project, so `uv run pytest` uses the synced venv and editable install. **Run the scripts the same way** (such as `uv run python tests/collect_real_data.py ...`), not with the bare `python ...`. The bare `python` call might work with some setups, but it is an easy source of error if uv creates a second virtual environment on a lower level. 

The suite is split into hardware-free tests and tests marked `@pytest.mark.hardware`, which auto-skip when no board is detected. Hardware detection is intentionally **not cached**, so you can plug/unplug between runs.

**A note on cross-platform coverage:** the process-lifecycle tests (the riskiest code) use **cross-platform stub binaries**, not bash scripts, so they run on Windows, which is the platform this library targets. Stubs are generated by a factory in `conftest.py` that writes a small Python program plus a launcher (`.bat` on Windows, a shebang'd file on POSIX). The Windows interrupt path (`CTRL_BREAK_EVENT`, used to stop a running `hackrf_transfer`) is tested explicitly: `tests/test_interrupt_clean.py` asserts the interrupt signal itself arrives (not the terminate escalation) and that the child's final flush survives into the result, and `tests/test_deadman.py` proves a hard-killed parent cannot orphan a child. Run `pytest tests/test_lifecycle_xplat.py tests/test_interrupt_clean.py tests/test_deadman.py` on Windows to prove the reap/stop machinery before attaching hardware.

**Hardware-validated parsing.** The parsers (`parse_info`, `parse_sweep_line`, IQ decode) are tested against included sample data in `tests/fixtures/*_real.*`. The tests are in `tests/test_real_output.py`; to collect data from your own board, run `uv run python tests/collect_real_data.py`.


## Error Handling

The library raises a **typed exception hierarchy** (rather than returning sentinel values), so importing scripts get more accurate (and catchable) exceptions and the CLI maps them to stderr messages and exit codes.

| Exception | Exit code | Raised when |
|---|---|---|
| `HackRFError` | 1 | Base class — catch this to catch everything the library raises. |
| `HackRFValueError` | 2 | A parameter is outside the operating envelope (freq/rate/gain) and `--force` was not given; also bad presets, bad parse input. |
| `HackRFModeError` | 3 | An operation was attempted in the wrong mode (e.g. transmit while in RX). |
| `HackRFDeviceError` | 4 | A `hackrf_*` binary is missing, no board found, or a subprocess exited non-zero. |
| `HackRFEnvironmentError` | 5 | The host can't support the request (insufficient disk for a capture, permissions). |

Two feedback toggles control how chatty the library is:

* `set_verbose(True/False)` (or `HackRF(verbose=True)`) — prints status/diagnostic messages (which mode it's in, capture size estimates, what a method did).
* `allow_out_of_spec` (or `--force` on the CLI) — downgrades a reject-by-default range error to a stderr warning instead of an exception. Use with care; it exists for the rare legitimate out-of-spec case, not as a way to silence validation.

Safety and correctness warnings (gain snapping, sub-recommended sample rate, forced out-of-spec, outward MHz edge snapping on sweep) print to **stderr unconditionally**. This is not blocked by the `verbose` toggle, because these are places where the library is still not fully stable.

Validation is not exhaustive, and the binaries and device do their own checks, so always consult the official documentation for valid ranges.


## Example Implementations

Runnable versions of these are in the `examples/` directory; the snippets here are illustrative. All examples are single files you can copy out.

### Preflight: Checking Your Environment

Before anything else, confirm the tools are reachable and (optionally) a board is present. `preflight()` (also available as the alias `doctor()`, which is popular in some domains) checks the binaries, board enumeration, free disk, the tools version, and derived feature flags.

```python
from hackrfpy import HackRF

h = HackRF()
report = h.preflight()          # prints a readable report, returns a dict
if report["problems"]:
    print("not ready:", report["problems"])
```

On the CLI:

```bash
hrf doctor
```

### Detecting and Identifying Hardware

The HackRF is not a serial device, so there are no COM ports to scan for an autoconnect. In this library, `detect()` is the equivalent: it runs `hackrf_info`, confirms each enumerated board is actually a HackRF, and reports identity and firmware. It never raises for "no board"; that's a normal result you inspect.

```python
from hackrfpy import HackRF

h = HackRF()
det = h.detect()
if not det["ready"]:
    print("no usable HackRF:", det["problem"])
else:
    for b in det["boards"]:
        print(f"[{b['index']}] {b['name']}  fw={b['firmware']}  sn={b['serial']}")
    if det["multiple"]:
        print("multiple boards — pass serial=... to target one")

# "what am I about to talk to?"
board = h.identify()                 # first board, or identify("<serial>")
```

On the CLI (exits non-zero if no usable board, so it chains: `hrf detect && hrf rx ...`):

```bash
hrf detect
```

### Device Info

```python
from hackrfpy import HackRF

h = HackRF()
info = h.info()                 # parsed dict by default
for board in info["boards"]:
    print(board.get("serial_number"), board.get("firmware_version"))

raw_text = h.info(raw=True)     # the verbatim hackrf_info output
```


### Bounded Capture to a File

A fixed number of samples to an `.iq` file, with a SigMF metadata sidecar written alongside so the recording is self-describing.

```python
from hackrfpy import HackRF

h = HackRF(verbose=True)
h.capture(433.92e6, 8e6, num_samples=2_000_000,
          out="capture.iq", lna=24, vga=20)
```

This writes `capture.iq` (interleaved int8 I/Q) and `capture.sigmf-meta` (frequency, sample rate, gains, baseband filter, start time, board serial and firmware, tool versions, and a sha256 of the data). The actual *snapped* gains are recorded, not the requested ones. Pass `sigmf_extra={...}` to add your own keys. The sidecar contains your board's serial number; keep that in mind before publishing recordings.

### Checking a Capture for Lost Samples

If the computer doesn't read fast enough, the board's buffer fills and samples are lost. `buffer_stats=True` has the board count those *overruns*; `strict=True` turns them, or a file of the wrong length, into an error.

```python
h.capture(433.92e6, 20e6, num_samples=40_000_000, out="capture.iq",
          buffer_stats=True)
print(h.last_transfer_stats["overruns"])    # 0 = complete, None = unknown

h.capture(433.92e6, 20e6, num_samples=40_000_000, out="capture.iq",
          strict=True)                       # raises HackRFDeviceError instead

with h.open_receiver(100e6, 8e6, buffer_stats=True) as rx:
    iq = rx.read(1_000_000)
print(rx.transfer_stats["overruns"])        # available once the stream ends
```

`None` means the count is **unknown**, not zero. That happens with `hackrf-tools` older than 2022.09.1, and on Windows with tools older than 2026.01 for streams or `duration=` captures under about a second (those tools end on the interrupt without printing their summary).

### In-Memory Capture (no file)

For scripting, get samples straight back as a normalized `complex64` array. This has the benefit of no file round-trip. 

In more advanced examples, this is the entry point downstream signal-processing code will lean on (not featured in this library).

```python
from hackrfpy import HackRF

h = HackRF()
iq = h.capture_array(433.92e6, 8e6, num_samples=1_000_000)
print(iq.dtype, len(iq))        # complex64, 1000000

# want the actual parameters used (after snapping)?
iq, params = h.capture_array(433.92e6, 8e6, num_samples=1_000_000,
                             lna=30, return_params=True)
print(params["lna"])            # 24 (snapped from 30)
```

### Live Streaming with Clean Shutdown

Stream decoded blocks as they arrive, with a context manager that guarantees the receiving `hackrf_transfer` is reaped on exit (including a Ctrl-C out of the loop).

```python
from hackrfpy import HackRF

h = HackRF()
with h.capture_stream(433.92e6, 8e6) as blocks:
    for iq in blocks:           # each iq is a complex64 block
        process(iq)             # break or Ctrl-C is safe; child is reaped
```

### Spectrum Sweep

`hackrf_sweep` emits CSV rows continuously. 

```python
from hackrfpy import HackRF

h = HackRF()
rows = h.sweep_collect(400e6, 500e6, num_sweeps=1)   # bounded -> list
for r in rows:
    print(r["hz_low"], r["hz_high"], min(r["db"]), max(r["db"]))
```

For a live, indefinite sweep (e.g. a waterfall), use `sweep_stream` so the child is reaped on exit:

```python
with h.sweep_stream(88e6, 108e6) as rows:
    for row in rows:
        update_display(row)
```

Rows arrive one segment at a time and out of frequency order. `sweep_passes` does the stitching for you and yields one contiguous, frequency-sorted spectrum per complete pass:

```python
for p in h.sweep_passes(88e6, 108e6, num_sweeps=3):
    print(p["start"], p["stop"], p["points"], p["level"].max())   # level: float32 dB array
```

### Scan-then-Capture Pipeline

A pipeline the class can express that CLI-only tools cannot: sweep a band, find the strongest bin, and capture there.

```python
import numpy as np
from hackrfpy import HackRF

h = HackRF(verbose=True)
rows = h.sweep_collect(430e6, 440e6, num_sweeps=1)

best_freq, best_db = None, -1e9
for r in rows:
    db = np.array(r["db"]); i = int(np.argmax(db))
    if db[i] > best_db:
        best_db = float(db[i])
        span = r["hz_high"] - r["hz_low"]
        best_freq = r["hz_low"] + (i + 0.5) * span / len(db)

h.capture(best_freq, 8e6, num_samples=4_000_000, out="peak.iq")
```

### Transmitting

Transmit requires TX mode — the deliberate gate. The source is an int8 I/Q file.

```python
from hackrfpy import HackRF

h = HackRF()
h.set_mode("tx")                # prints the safety banner
h.transmit(433.92e6, 8e6, "signal.iq", txvga=20)

# open-ended repeat with a hard time cap (dead-man), in case the script dies:
h.transmit(433.92e6, 8e6, "beacon.iq", repeat=True, max_duration=30.0)
```

`max_duration` stops the child on schedule from within the process. Beneath it sit two more safety tiers: an `atexit` backstop that reaps live handles on normal interpreter exit, and an **OS dead-man** for the deaths `atexit` cannot see — on Linux the child sets `PR_SET_PDEATHSIG` to SIGINT (the clean flush path) so the kernel ends it the moment the parent dies, and on Windows the child runs inside a Job Object with `KILL_ON_JOB_CLOSE`, so even a `kill -9` / TerminateProcess of the parent cannot leave a transmitter on the air (power loss takes the device down with the host anyway). macOS has no equivalent, so there only `max_duration` and the `atexit` backstop apply. The Linux and Windows paths are covered by `tests/test_deadman.py` with a real parent hard-kill.

### Reading Recordings Back

The decode and metadata helpers work standalone — no device, no `HackRF()` instance — so any consumer can use them.

```python
from hackrfpy import load_iq, read_sigmf_meta

iq = load_iq("capture.iq")                      # int8 file -> complex64
first_second = load_iq("capture.iq", count=8_000_000)
tail = load_iq("capture.iq", offset_samples=1_000_000)

meta = read_sigmf_meta("capture.iq")            # accepts the .iq or .sigmf-meta path
fs = meta["global"]["core:sample_rate"]
fc = meta["captures"][0]["core:frequency"]
```

### Diagnostics and Checking Tools

`hackrfpy/tools/` holds receive-only scripts for checking a setup and reporting problems: a full diagnostics run that produces a bug-report zip, a sweep that finds the highest sample rate your computer keeps up with, a multi-hour soak test, a gain survey, a recording checker, and a standalone check for the Windows `hackrf_transfer` stdout bug. See `hackrfpy/tools/README.md`. When reporting a bug, attach the zip from `uv run python tools/hackrfpy_diagnostics.py`.

### Sample Data (no board required)

Real recordings have been included under `examples/sample_data/` so the library basics can be tested without hardware. Each
`.iq` is interleaved int8 I/Q with a `.sigmf-meta` sidecar, plus sweep CSVs. The paths below are relative to the `hackrfpy/` project directory. The README in `examples/sample_data/` notes the firmware/tools that produced the data.

```python
from hackrfpy import load_iq, read_sigmf_meta
iq = load_iq("examples/sample_data/fm_2Msps.iq")
meta = read_sigmf_meta("examples/sample_data/fm_2Msps.iq")
```

To collect your own (read-only; never transmits), use the sample collector. It preflights for a board, then captures real IQ + sweep data per band with SigMF metadata:

```bash
uv run python examples/collect_sample_data.py --band fm --band ism433
```

Defaults are kept small (0.5 s at 2 Msps, below the 8 Msps floor, fine for small samples) so they can live in the repo; use `--seconds` / `--sample-rate` for larger local datasets. This is distinct from `tests/collect_real_data.py`, which freezes tiny verbatim slices as parser test fixtures rather than usable sample datasets.

### Runnable Examples

The `examples/` directory has end-to-end scripts you can run against a board (all read-only except where noted):

| Script | What it shows |
|---|---|
| `device_explorer.py` | The "first thing you run": `detect` + `identify` + `features`, reporting board, firmware, capabilities, and any device warnings. |
| `capture_to_file.py` | Bounded capture to a file with a SigMF sidecar, then read it back. |
| `power_meter.py` | Live dBFS power meter at one frequency via `capture_callback` — the callback API on a real stream, with the gain-normalized relative reading. |
| `scan_then_capture.py` | Sweep a band, find the strongest bin, then capture there — a pipeline the class expresses that CLI tools can't. |
| `sweep_collect.py` | One sweep across a band saved to CSV. |
| `waterfall_realtime.py` | Live spectrum waterfall (needs the `[plotting]` extra). |
| `waterfall_persistent.py` | Single-frequency FFT waterfall over time, driven by a persistent receiver — the complement to the sweep waterfall (one channel evolving vs. a wide band). Needs the `[plotting]` extra. |
| `persistent_capture.py` | Gapless back-to-back segments at one frequency from one long-lived receive process — contrast with `capture(segment_secs=...)`, whose files have a short re-open gap. |
| `channel_monitor.py` | Live power meter on several frequencies at once via `monitor_frequencies` — one continuous sweep, no plotting extra needed. |
| `benchmark.py` | Measure decode throughput, sustained-rate drop behavior, and callback latency on your hardware. |
| `calibrate.py` | Calibration workflow (Levels 2–3): derive an absolute-ish `offset_db` from a known reference and/or a frequency-response curve, saved to `calibration.json`. |
| `collect_sample_data.py` | Collect real sample datasets into `examples/sample_data/`, with per-capture validation. |
| `fm_demod_to_wav.py` | Demodulate a captured FM broadcast IQ file to an audible mono WAV — the downstream-processing boundary demo (numpy + stdlib only; never touches the device). |
| `tx_test_tone.py` | The one transmitting example: a bounded CW test tone behind the TX-mode gate, with `--print-cmd` dry-run. |

Run any of them through uv so the project environment is used, e.g. `uv run python examples/device_explorer.py`.


## Method Reference

The `HackRF` class is composed from mixins. Methods build a `hackrf-tools` command and run it through `_run` in one of four lifecycle modes (`blocking`, `timed`, `handle`, `stream`). Pass `print_cmd=True` to most methods to print the exact command that *would* run, without running it. This is useful for debugging and for learning the underlying tool invocation.

### Receive / Capture

#### `capture`
* **Builds:** `hackrf_transfer -r <file|-> -f <hz> -s <sps> -l <lna> -g <vga> -a <0|1> -b <bw> [-p 1] [-n <n>] [-B]`
* **Signature:** `capture(freq, sample_rate, *, out="capture.iq", num_samples=None, duration=None, lna=16, vga=20, amp=False, bias_tee=False, baseband_bw=None, to_stdout=False, sigmf=True, segment_secs=None, print_cmd=False, buffer_stats=False, strict=False, sigmf_extra=None, sigmf_sha256=None)`
* **Consumption mode is chosen by argument:**
    * `num_samples` → bounded, runs to completion (`blocking`)
    * `duration` → timed, stops after N seconds (`timed`)
    * neither → open-ended; returns a controllable process handle (`handle`) you `.stop()`
    * `to_stdout=True` → streams `-r -` and decodes to `complex64` in Python (`stream`)
    * `segment_secs` → rolling files `out_000.iq`, `out_001.iq`, … (each a whole bounded capture; there is a short re-open gap between segments — they are not gapless)
* **Aliases:** `rx`, `capture_samples`, `capture_seconds`
* **Notes:** writes a SigMF sidecar by default (`sigmf=True`) for file captures; records snapped gains. Requires RX mode.
    * A `num_samples` file is checked against its size on disk, and a mismatch warns.
    * `buffer_stats=True` counts overruns into `last_transfer_stats`; `strict=True` (implies it) raises on overruns or a short `num_samples` file, keeping the file and sidecar. `strict` needs a capture that ends by itself.
    * The sidecar hash is on by default except for segmented captures, where it would widen the gap between files; `sigmf_sha256=True/False` overrides.
    * Board identity comes from one `hackrf_info` run after the capture (once per segmented run); `sigmf=False` skips it.

#### `capture_array`
* **Signature:** `capture_array(freq, sample_rate, num_samples, *, return_params=False, buffer_stats=False, strict=False, **kwargs)`
* **Returns:** exactly `num_samples` as a `complex64` ndarray (or `(iq, params)` if `return_params=True`).
* **Notes:** built on the `to_stdout` stream path; closes the child as soon as enough samples arrive. The scripting/DSP entry point.

#### `capture_stream`
* **Signature:** `capture_stream(freq, sample_rate, **kwargs)`
* **Returns:** a context manager yielding decoded `complex64` blocks; reaps `hackrf_transfer` on exit.

#### `capture_callback`
* **Signature:** `capture_callback(freq, sample_rate, on_block, *, max_samples=None, max_blocks=None, **kwargs)`
* **Returns:** total samples delivered.
* **Notes:** callback-style receive — `on_block(iq, n_so_far)` fires with each decoded `complex64` block as it streams; return `False` to stop. This is the ergonomic analog of libhackrf's RX callback (the loop is inverted so calling code resembles the C-binding libraries), riding the same subprocess stream as `capture_stream`. The child is always reaped on exit. Stops on `False`, on `max_samples`/`max_blocks`, or when the source ends.

#### `scan_frequencies`
* **Signature:** `scan_frequencies(freqs, sample_rate, num_samples, *, on_capture=None, **kwargs)`
* **Returns:** `{freq: complex64}` dict, or `None` if `on_capture` is given.
* **Notes:** sequentially captures `num_samples` at each frequency, retuning between them. Makes multi-frequency capture one call. **Not gapless**! Each retune is a fresh `hackrf_transfer` with a short re-open (the binary can't retune mid-stream); pass `on_capture(freq, iq)` to process-and-discard instead of holding every array.

#### `open_receiver`
* **Signature:** `open_receiver(freq, sample_rate, *, lna=16, vga=20, amp=False, baseband_bw=None, read_samples=131072, buffer_stats=False)`
* **Returns:** a `PersistentReceiver` (use as a context manager).
* **Notes:** opens **one long-lived** `hackrf_transfer` you drain in segments, so you pay the ~startup cost **once** instead of per capture — the efficient path for collecting many segments over time. **Fixed-frequency by design** (the binary can't retune mid-stream); for multiple frequencies use `scan_frequencies` or `monitor_frequencies`. The receiver offers `read(n)` (exactly *n* `complex64`), `blocks()` (iterate raw decoded blocks), and `callback(on_block, max_samples=)`. The child is reaped on `__exit__` and registered on the atexit backstop. `read_samples` tunes the stdout read granularity (larger = higher sustained throughput).
* **Stopping from another thread:** `stop()` (or `close()`) may be called while a different thread is inside `read()`, `blocks()` or `callback()`. The pending `read()` returns what it has, `blocks()` and `callback()` end, and `hackrf_transfer` has exited when `stop()` returns. A `read()` started after that raises `HackRFDeviceError`. Reading itself is for one thread at a time.

```python
with h.open_receiver(100e6, 8e6) as rx:
    a = rx.read(1_000_000)      # exact count
    b = rx.read(1_000_000)      # again, NO new process spin-up
    for block in rx.blocks():   # or iterate decoded blocks
        ...
```

### Sweep

#### `sweep`
* **Builds:** `hackrf_sweep -f <lo:hi MHz> -l <lna> -g <vga> -a <0|1> [-w <bin_hz>] [-1] [-N <n>]`
* **Signature:** `sweep(f_min_hz, f_max_hz, *, bin_width=None, lna=16, vga=20, amp=False, one_shot=False, num_sweeps=None, print_cmd=False)`
* **Returns:** a generator of parsed rows: `{date, time, hz_low, hz_high, bin_width, num_samples, db: [...]}`. `None` for blank/garbled lines (filtered out).
* **Notes:** band edges are taken in integer MHz; sub-MHz edges are snapped and a warning is printed. A single sweep over a wide band arrives as multiple rows sharing one timestamp. **Real `hackrf_sweep` does not emit segments in frequency order** — it interleaves them (e.g. 88, 98, 93, 103 MHz). To reconstruct a contiguous spectrum, group rows by timestamp and sort segments by `hz_low`; never assume the rows arrive low-to-high.

#### `sweep_collect`
* **Signature:** `sweep_collect(f_min_hz, f_max_hz, num_sweeps=1, **kwargs)`
* **Returns:** a list (bounded — relies on `-N` terminating the sweep).

#### `monitor_frequencies`
* **Signature:** `monitor_frequencies(freqs_hz, *, span_hz=2_000_000, duration=None, on_update=None, lna=16, vga=20, amp=False)`
* **Returns:** a list of `{freq_hz: power_db}` dicts (one per sweep pass), or `None` if `on_update` is given.
* **Notes:** watch **power over time** at several frequencies, backed by `hackrf_sweep`'s fast internal retuning. Deliberately separate from `scan_frequencies`: that one returns **IQ samples** (per-frequency captures); this returns **power** (spectrum bins) and never yields IQ. The reported value is the sweep **bin covering the frequency** (max of that bin ±1 for tuning slop), not a segment average — a narrowband carrier reads at its true level. Use it for "is there activity on these channels?" monitoring. `on_update(update)` returning `False` stops it.

#### `sweep_stream`
* **Signature:** `sweep_stream(f_min_hz, f_max_hz, **kwargs)`
* **Returns:** a context manager around the sweep generator; reaps `hackrf_sweep` on exit. Use for live/indefinite consumers.

#### `sweep_passes`
* **Signature:** `sweep_passes(f_min_hz, f_max_hz, *, bin_width=None, lna=16, vga=20, amp=False, num_sweeps=None)`
* **Returns:** a generator of whole passes: `{start, stop, bin_width, points, level, date, time, segments, contiguous}`, where `level` is a `float32` array in ascending frequency.
* **Notes:** `sweep()` with `iter_sweep_passes()` applied. A pass ends when a segment repeats, not when the timestamp changes (real `hackrf_sweep` stamps every row separately). Bins a pass never covered are NaN and `contiguous` is False. Close the generator, or break out of the loop, to stop `hackrf_sweep`.

#### `iter_sweep_passes` (staticmethod)
* **Signature:** `iter_sweep_passes(rows)`
* **Returns:** the same pass dicts as `sweep_passes`, from rows you already have (from `sweep()`, `sweep_collect()` or `parse_sweep_line()`). Pure; no device.

#### `sweep_to_file`
* **Builds:** `hackrf_sweep -f <lo:hi> -l -g -a -r <out> [-w] [-1] [-N] [-B|-I]`
* **Signature:** `sweep_to_file(f_min_hz, f_max_hz, out, *, binary=False, inverse_fft=False, bin_width=None, lna=16, vga=20, amp=False, one_shot=False, num_sweeps=None, print_cmd=False)`
* **Returns:** the output path.
* **Notes:** writes sweep output straight to a file. `binary=True` selects raw binary FFT output (`-B`); `inverse_fft=True` selects binary inverse-FFT output (`-I`). With neither, it writes the normal CSV text. The binary formats are **not** parsed by this library (`parse_sweep_line` is text-only) — you own the format on read.

### Transmit

#### `transmit`
* **Builds:** `hackrf_transfer -t <file> -f <hz> -s <sps> -x <txvga> -a <0|1> -b <bw> [-p 1] [-R] [-n <n>]`
* **Signature:** `transmit(freq, sample_rate, source, *, txvga=20, amp=False, bias_tee=False, baseband_bw=None, repeat=False, num_samples=None, duration=None, max_duration=None, print_cmd=False)`
* **Aliases:** `tx`, `transmit_file`
* **Notes:** **requires TX mode** (the gate). `max_duration` caps even an open-ended `repeat`. Frequency is not policed; the TX VGA ceiling guards against a fat-finger.

#### `transmit_cw`
* **Builds:** `hackrf_transfer -c <amplitude> -f <hz> -s <sps> -x <txvga> -a <0|1> -b <bw> [-p 1]`
* **Signature:** `transmit_cw(freq, sample_rate, *, amplitude=127, txvga=20, amp=False, bias_tee=False, baseband_bw=None, duration=None, max_duration=None, print_cmd=False)`
* **Notes:** constant-wave / signal-source test mode — transmits a fixed signal at `amplitude` (0–127, clamped) instead of a file. **Requires TX mode.** Useful for antenna and range testing. Open-ended unless bounded by `duration`/`max_duration` (the dead-man applies).

### Info and Preflight

#### `info`
* **Builds:** `hackrf_info`
* **Signature:** `info(raw=False, print_cmd=False)`
* **Returns:** a parsed dict (`{library: {...}, boards: [...], warnings: [...]}`) by default, or verbatim text if `raw=True`. Alias: `get_info`.

#### `detect`
* **Builds:** `hackrf_info` (then interprets it)
* **Signature:** `detect()`
* **Returns:** an autodetection/identification report dict: `found` (a board enumerated), `ready` (≥1 confirmed HackRF with usable tooling), `count`, `boards` (each with `index`, `serial`, `name`, `firmware`, `is_hackrf`, `firmware_stale`), `tools_version`, `libhackrf_version`, `multiple` (more than one board → disambiguate with `serial=`), `warnings` (free-text notes from the tool, e.g. other devices sharing the USB bus), and `problem`.
* **Notes:** the HackRF is **not** a serial device — there are no COM ports to scan — so "detection" means running `hackrf_info`, confirming each board identifies as a HackRF, and reporting firmware/identity. **Never raises for "no board"** (that's a normal result you inspect); only raises if `hackrf_info` can't run at all. This is the analog of a serial-port autodetect for a non-serial device.

#### `identify`
* **Signature:** `identify(serial=None)`
* **Returns:** the identity dict for one board — the one matching `serial` (substring match), or the first detected board if `serial=None`; `None` if not found. Convenience for "what am I about to talk to?" before a capture/transmit.

#### `preflight`
* **Signature:** `preflight(capture_path=".")` — alias `doctor`
* **Returns:** a report dict (`tools`, `boards`, `mode`, `tool_version`, `features`, `disk_free_bytes`, `problems`) and prints a readable summary. Only the **core** tools (info, transfer, sweep) count as problems when missing; the device-management extras are optional.

#### `features`
* **Signature:** `features(tool_version=None, firmware_version=None)`
* **Returns:** capability flags (`stdout_streaming`, `sweep_num_sweeps`, `bias_tee`) derived from the version strings, plus the versions themselves (`tool_version`, `firmware_version`, `version_known`, `is_git_build`). The firmware version (e.g. `2024.02.1`) is the reliable signal; the tools version is often a git hash. Probes the device if neither is passed. Lets callers gate behavior on tool capability instead of re-deriving it per call.

#### `from_device` (classmethod)
* **Signature:** `HackRF.from_device(*, tools_dir=None, verbose=False, serial=None)`
* **Returns:** a `HackRF` that has already probed the board (raises if tools missing or no board), warning on firmware too old for streaming/`-N`. Use for a fail-fast handle.

### Device Management (advanced)

These wrap the less-common tools. The firmware-writing operations are **brick-guarded** (for lack of a better term). They refuse unless `confirm=True` is passed explicitly, because a bad image or interrupted write can leave the board unbootable until it is recovered in DFU mode.

The goal here is **full scripting access**: even where the library doesn't model every flag of a tool, the wrapping method forwards arbitrary arguments so nothing on the device is unreachable from Python.

#### Opera Cake antenna switch — `operacake`

* **Builds:** `hackrf_operacake <args...>`
* **Signatures:** `operacake(*args, print_cmd=False)`, `operacake_list()`
* **Full passthrough.** Every Opera Cake capability is reachable by forwarding the tool's own flags. Opera Cake is an antenna-switching add-on with three switching modes — manual, frequency-based, and time-based.

```python
h = HackRF()
h.operacake_list()                        # -l : list connected Opera Cake boards
h.operacake("-m", "manual", "-a", "0", "-b", "1")   # manual: A0->port0, B0->port1
h.operacake("-m", "frequency",
            "-f", "0:100:500",            # auto-route port 0 for 100-500 MHz
            "-f", "1:500:1000")           # auto-route port 1 for 500-1000 MHz
h.operacake("-m", "time", "-t", "0:10", "-t", "1:10", "-w", "1000")  # time mode
h.operacake("-g")                         # -g : GPIO self-test
```

Modes (`-m manual|frequency|time`), port assignment (`-a`/`-b`), frequency routing (`-f port:min:max`), time dwell (`-t port:dwell`, `-w dwell`), board address (`-o`), and the GPIO test (`-g`) are all reachable. See `hackrf_operacake -h` for the authoritative flag set.

#### Clock configuration — `clock`

* **Builds:** `hackrf_clock <args...>`
* **Signature:** `clock(*args, print_cmd=False)`
* **Full passthrough.** Reads and writes the HackRF's clock input/output configuration (the reference clock used to synchronize multiple devices or lock to an external source).

```python
h = HackRF()
h.clock("-r", "3")       # read settings for clock 3 (CLKOUT); -r needs a clock num
h.clock("-a")            # read settings for ALL clocks
h.clock("-i")            # get CLKIN status
h.clock("-o", "1")       # enable CLKOUT
```

Note that `-r` requires a clock number (e.g. `-r 3`); calling `clock("-r")` alone prints the tool's usage rather than reading anything. Refer to `hackrf_clock -h` for the full set on your tools version (it has varied across releases — newer builds add HackRF Pro P1/P2 connector signal selection).

#### Debug register access — `debug`

* **Builds:** `hackrf_debug <args...>`
* **Signature:** `debug(*args, print_cmd=False)`
* **Full passthrough.** Low-level read/write of the radio's chip registers (MAX2837, Si5351C, RFFC5072) for debugging and advanced configuration. **Use with care:** writing registers can put the radio in an undefined state. Read access is harmless; write access is your responsibility.

```python
h = HackRF()
h.debug("--si5351c", "-n", "0", "-r")     # read Si5351C register 0
h.debug("--max2837", "-r")                # dump MAX2837 registers
h.debug("--rffc5072", "-r")               # dump RFFC5072 registers
```

#### SPI flash and CPLD — `spiflash_*`, `cpldjtag`

These read and (dangerously) write the device's firmware storage. The write paths are brick-guarded. DO NOT USE THIS IF YOU DON'T KNOW WHAT YOU'RE DOING.

| Method | Builds | Guard |
|---|---|---|
| `spiflash_read(out, length=None)` | `hackrf_spiflash -r <out> [-l <n>]` | — (read is safe) |
| `spiflash_reset()` | `hackrf_spiflash -R` | — |
| `spiflash_write(firmware, confirm=False)` | `hackrf_spiflash -w <firmware>` | **`confirm=True` required** (can BRICK) |
| `cpldjtag(firmware, confirm=False)` | `hackrf_cpldjtag -x <firmware>` | **`confirm=True` required** (can BRICK) |

```python
h.spiflash_read("backup.bin")                       # dump current firmware
h.spiflash_write("new_firmware.bin", confirm=True)  # flash (guarded)
```

The `confirm=True` requirement exists because flashing firmware is the single most dangerous operation in the library: a bad image, an interrupted write, or unstable power can leave the board unbootable. The guard fires *before* any subprocess runs, so a forgotten `confirm` costs you nothing. Once a write has started, Ctrl-C is ignored until it finishes. With several boards connected, choose one with `HackRF(serial=...)`; without it, the tool writes to whichever board it opens first. `cpldjtag` is only needed for firmware older than 2021.03.1.

### Decoding and File Helpers

| Function / method | Purpose |
|---|---|
| `decode_iq(raw)` | bytes of interleaved int8 → normalized `complex64`. Drops a dangling odd byte rather than crashing. |
| `encode_iq(iq)` | `complex64` → interleaved int8 bytes, the exact inverse of `decode_iq`: decoding then encoding gives back the same bytes. Clips to the int8 range. Module-level, and also `HackRF.encode_iq`. Use it to write samples back out, e.g. as a `-t` transmit source. |
| `load_iq(path, count=None, offset_samples=0)` | file → `complex64`; the file twin of `decode_iq`, with bounded/offset reads. Module-level, no device needed. |
| `write_sigmf_meta(...)` / `read_sigmf_meta(path)` | write/read the `.sigmf-meta` sidecar. The reader accepts the `.iq` or `.sigmf-meta` path. |
| `parse_transfer_stats(stderr_text)` | `hackrf_transfer` stderr → dict of overruns, per-second rows, end-of-run totals, stalls. Module-level. |
| `parse_info(text)` (staticmethod) | `hackrf_info` text → dict. |
| `parse_sweep_line(line)` (staticmethod) | one `hackrf_sweep` CSV row → dict, or `None`. |
| `parse_freq(txt)` | `"433.92M"`, `"1.09G"`, `"2.5k"`, `"100MHz"`, or plain Hz → float Hz. Module-level. |

### Power and Relative Calibration

The HackRF is **not a calibrated instrument**. Its raw dBFS amplitude is relative to ADC full scale, not power at the antenna, and it depends on the gain you set. These helpers (Level 1) make readings *consistent*; turning them into approximate dBm (Levels 2–3) is a hardware-and-reference workflow shown in `examples/calibrate.py`. This calibration example is not meant to be exhaustive, and the value it adds to an individual project or process is dependent on external tools.

| Method | Purpose |
|---|---|
| `power_dbfs(iq)` | mean power of a `complex64` block in dBFS (≤ 0; raw, uncalibrated). |
| `gain_db(lna, vga, amp)` | total RX gain through the chain in dB. The quantity that makes a raw dBFS reading ambiguous. |
| `relative_power_db(iq_or_dbfs, *, lna=, vga=, amp=, offset_db=0, freq_hz=, freq_correction=)` | gain-normalized power: subtracts the gain chain so readings at *different gains are comparable*. Gains default from `last_params`. Pass `offset_db` (from a calibration run) to approximate dBm, and a `freq_correction(freq)→dB` callable to flatten the front-end response. |

The key property: the **same physical signal reads the same `relative_power_db` value regardless of gain**, where raw dBFS would shift by the gain delta. The library does only pure math here. To derive `offset_db` (feed a known power) or a `freq_correction` curve (sweep a flat source), run `examples/calibrate.py`; it saves a `calibration.json` you feed back in.

### Mode, Validation, and Feedback

| Method | Purpose |
|---|---|
| `set_mode(value)` / `get_mode()` / `require_mode(needed)` / `restore_mode(value)` | the RX/TX mode machine and gate. `set_mode("tx")` prints the safety banner; `restore_mode` rehydrates state without it. |
| `validate_rx(...)` / `validate_tx(...)` | apply the envelope (range checks + gain snapping); return the actual values used. |
| `estimate_capture(...)` | predict capture size/time and check free disk before committing. |
| `resolve(key)` | locate a `hackrf-tools` binary (handles Windows `.exe`/`.bat`/`.cmd` in `tools_dir`). |
| `set_verbose` / `get_verbose` / `print_message` / `warn` | feedback. `warn` always goes to stderr; `print_message` is verbose-gated. |
| `last_params` (attribute) | the snapped parameters from the most recent rx/tx/sweep call. |
| `last_transfer_stats` (attribute) | counters from the most recent receive (see `parse_transfer_stats`), plus `samples_written` / `samples_requested` for file captures. Streams fill it in when they end, and only with `buffer_stats=True`. |


## Device Capability Coverage

Great Scott Gadgets ships nine `hackrf-tools` binaries (eight before 2024.02.1). This library wraps all of them except `hackrf_biast`; see [Not wrapped](#not-wrapped). The average device user doesn't need them all.

| Binary | Wrapped by | Coverage |
|---|---|---|
| `hackrf_info` | `info`, `get_info`, `detect`, `identify`, `from_device` | Full — parsed + raw, plus autodetect/identify. |
| `hackrf_transfer` (RX) | `capture`, `capture_array`, `capture_stream`, `rx`, … | Full. |
| `hackrf_transfer` (TX) | `transmit`, `tx`, `transmit_file`, `transmit_cw` | Full, including CW signal-source mode (`-c`). |
| `hackrf_sweep` | `sweep`, `sweep_collect`, `sweep_stream`, `sweep_passes`, `monitor_frequencies`, `sweep_to_file` | Full — text generator plus binary/inverse-FFT file output (`-B`/`-I`). |
| `hackrf_clock` | `clock(*args)` | Passthrough — any `hackrf_clock` argument. |
| `hackrf_operacake` | `operacake(*args)`, `operacake_list` | Passthrough — any Opera Cake argument. |
| `hackrf_spiflash` | `spiflash_read`, `spiflash_write`, `spiflash_reset` | Read / write / reset; write is brick-guarded. |
| `hackrf_cpldjtag` | `cpldjtag` | Wrapped; brick-guarded. |
| `hackrf_debug` | `debug(*args)` | Passthrough — any register/debug argument. |

### Passthrough commands (full tool access)

`clock`, `operacake`, and `debug` accept arbitrary arguments and forward them verbatim, so the **entire** capability of those tools is reachable even though the library doesn't model each flag individually. Each has its own documented subsection under [Device Management](#device-management-advanced) with worked examples. In short:

```python
h = HackRF()
h.operacake_list()                       # hackrf_operacake -l
h.operacake("-m", "frequency", "-f", "0:100:500")
h.clock("-a")                            # hackrf_clock -a (all clocks)
h.debug("--si5351c", "-n", "0", "-r")    # read a register
```

### Binary and test-signal modes (now wrapped)

The handful of flags that don't fit the main capture/sweep paths each have a dedicated method, so they're first-class rather than escape-hatch-only:

* `hackrf_sweep -B` / `-I` (binary / inverse-FFT output) → **`sweep_to_file(..., binary=True)`** / **`sweep_to_file(..., inverse_fft=True)`**. The text generator (`sweep`) stays CSV; the file method owns the binary formats. The library does not *parse* the binary output, that has to be done in code later.
* `hackrf_transfer -c` (constant-wave signal source) → **`transmit_cw(freq, sample_rate, amplitude=...)`**, TX-gated like any transmit.

### Not wrapped

* `hackrf_biast` (added in 2024.02.1) — sets when the board's bias tee turns on by default. To power the antenna port for one capture, scan or transmit, use `bias_tee=True` or `hrf ... --bias-tee`.
* `hackrf_transfer -H` (hardware sync / wait-for-trigger) — a multi-device synchronization feature outside the single-device model here.
* The exact flag set of `clock`/`operacake`/`debug` is version-dependent; the library forwards whatever you pass but doesn't validate it against your tools version.

If you need `-H` before it's wrapped, drop to the internal runner ( `h._run(["transfer", "-t", "f.iq", "-H", ...], mode="handle", kind="tx")`) accepting that you're then responsible for the invocation. Wrapping it properly (a typed parameter + a construction test) has not been added to this library yet.


## CLI Reference

The `hrf` entry point (installed by `pip`/`uv`) is a thin shell over the API.

```bash
hrf --help
hrf info                          # device + firmware info
hrf detect                        # autodetect + identify connected HackRF(s)
hrf doctor                        # environment preflight
hrf mode [rx|tx]                  # get or set the persisted mode
hrf presets                       # list band presets

# receive
hrf rx -f 433.92M -s 8M -n 2000000 -o capture.iq
hrf rx --preset ads-b -n 4000000  # a preset can supply the frequency
hrf rx -f 433.92M -s 20M -n 40000000 --buffer-stats   # also print lost samples
hrf rx -f 433.92M -n 2000000 --strict                 # fail if any were lost
hrf rx -f 433.92M -n 2000000 --meta core:description="roof antenna"
hrf rx -f 433.92M -s 8M -o long.iq                    # no -n/-d: records until Ctrl-C
hrf rx -f 98.1M -s 2M -o - | my_demod                 # raw int8 I/Q on stdout, for piping

# sweep (CSV to stdout, or to a file; -B / -I binary passthrough need -o)
hrf sweep --f-min 88M --f-max 108M
hrf sweep --f-min 88M --f-max 108M -o fm.csv
hrf sweep --f-min 88M --f-max 108M -o fm.bin -B

# power monitoring and multi-frequency scanning
hrf monitor 98.1M 103.7M -d 10    # power over time via one sweep
hrf scan 98.1M 433.92M -n 262144  # per-frequency capture power (dBFS)
hrf scan 98.1M 433.92M --buffer-stats                 # ...and overruns per frequency
hrf scan 1.575G --bias-tee --bw 1.75M                 # powered antenna, narrow filter

# transmit (TX mode required)
hrf mode tx
hrf tx signal.iq -f 433.92M -s 8M -x 20
hrf tx signal.iq -f 433.92M -s 8M -R --max-duration 30   # repeat needs a time cap
hrf tx --cw -f 433.92M -s 2M -d 2 # bounded CW test tone; -d is mandatory

# device management (options after hrf's own go to the hackrf_* tool unchanged)
hrf clock -a                      # hackrf_clock: read settings for all clocks
hrf clock -i                      # is there a CLKIN signal?
hrf operacake                     # list Opera Cake boards (hackrf_operacake -l)
hrf operacake -- -h               # hackrf_operacake's own help
hrf debug --si5351c -n 0 -r       # hackrf_debug: read a register (advanced)
hrf spiflash read backup.bin      # copy the firmware flash to a file
hrf spiflash reset                # reboot the board
hrf spiflash write hackrf_one_usb.bin --confirm   # flash firmware (see below)
hrf cpldjtag default.xsvf --confirm   # only for firmware older than 2021.03.1
```

`hrf spiflash write` and `hrf cpldjtag` refuse to run without `--confirm`, because an interrupted write or the wrong image can leave the board needing DFU recovery. They also stop if the image file is missing or empty, or if several boards are connected and no `--serial` says which one. Once a write has started, Ctrl-C is ignored until it finishes. Take a `hrf spiflash read` backup first. `--print-cmd` shows the command without any of these checks. For `clock`, `operacake` and `debug`, put hrf's own options (`--serial`, `--print-cmd`, `-v`) before the tool's.

`hrf rx` with neither `-n` nor `-d` records until Ctrl-C, then stops `hackrf_transfer` cleanly and writes the sidecar. `-o -` sends raw int8 I/Q to stdout instead of a file, for piping into another program; on Windows it goes through the same newline repair as the library's stream paths, and all messages go to stderr. `hrf tx -R` needs `--max-duration` (or `-d`/`-n`), just as `hrf tx --cw` needs `-d`.

If the `hackrf_*` tools aren't on your PATH (common on Windows), pass `--tools-dir C:\path\to\hackrf-tools` to any command, or set the `HACKRFPY_TOOLS_DIR` environment variable once. The library reads the same variable when `tools_dir` isn't given.

On `rx` and `scan`, `--buffer-stats` reports overruns (samples the board lost because the computer fell behind) and `--strict` turns them, or a capture shorter than asked for, into a non-zero exit. `rx` also takes `--no-hash` to leave the sha256 out of the sidecar and `--meta KEY=VALUE` (repeatable) to add your own sidecar fields.

`--print-cmd` prints the underlying `hackrf_*` command without running it (`info`, `rx`, `tx`, `sweep` and the device-management commands). `--force` downgrades range rejects to warnings (`rx`, `tx`, `sweep`, `monitor`, `scan`). `--serial` selects a board on every command that uses just one (`info` and `detect` list them all), and most commands take `-v/--verbose`; `hrf <command> -h` lists a command's options. Frequencies accept unit suffixes (`433.92M`, `1.09G`).


## Library Development

The package layout, the `plotting` optional-dependency, the `dev` group, and the `hardware` pytest marker are all defined in `pyproject.toml`. To work on the library, from the `hackrfpy` project directory:

```bash
uv sync                 # installs numpy + dev group, editable-installs hackrfpy
uv run pytest           # hardware tests self-skip without a device
```

Per-command methods live in mixin modules under `src/hackrfpy/_commands/` and are composed onto the `HackRF` class in `core.py`. Adding a command usually means: add a method to the appropriate mixin, then add a command-construction test (assert the exact `hackrf_*` argv on the happy path via `print_cmd`, and assert nothing runs on the validation-error path). Process-lifecycle changes should be exercised with the cross-platform stub factory in `tests/conftest.py` so they are covered on Windows as well as POSIX.

The boundary of this project is transport + control: it hands you normalized `complex64` and takes back files to transmit. Signal processing and visualization belong to downstream projects; the examples show where that line sits.


## Notes for Beginners

This is a brief section for anyone who jumped in a little ahead of the reading. It is strongly suggested to *read the official documentation* before driving the hardware, especially before transmitting.

### Vocab Check

* **I/Q** — the two components (in-phase and quadrature) of a complex sample. The HackRF delivers them interleaved as signed 8-bit values. "int8 I/Q" is the native format; this library normalizes it to `complex64` for you.
* **Sample rate (Msps)** — millions of complex samples per second. It sets the instantaneous bandwidth you can see (roughly equal to the sample rate).
* **LNA / VGA gain** — two stages of receive gain (IF and baseband). They step in fixed increments; the library snaps your request down to a real step.
* **Bias tee** — a switch that puts DC on the antenna port to power an external amplifier. Off by default; don't enable it unless you know your antenna setup wants it.
* **SigMF** — a simple open format for recording the *metadata* of an I/Q capture (frequency, rate, gains) alongside the raw samples, so a headerless int8 blob becomes self-describing.

### What an SDR Is (and Isn't)

A software-defined radio moves the radio's "knobs" (that is, functions for tuning, filtering, demodulation) into software. The HackRF is a *wide-band, half-duplex, 8-bit* SDR: it covers an enormous frequency range but sees one band at a time, can't receive and transmit simultaneously, and quantizes coarsely (8-bit). That makes it a superb tool for exploration, capture, and experimentation, and a poor choice when you need high dynamic range or full-duplex operation. It is not a spectrum analyzer (though `hackrf_sweep` approximates one), and it is not a vector network analyzer.

### Some General HackRF Notes

* It is **half-duplex**. You cannot receive and transmit at once. The library's mode gate reflects this.
* **Transmitting is regulated.** You are responsible for operating within the law and within your equipment's limits. The TX gate and gain ceiling are guardrails, not permission.
* An interrupted capture can leave a partially written file; the library stops children with a clean interrupt (not a hard kill) specifically so recordings aren't truncated mid-sample-pair.
* Tool version matters. Stdout streaming (`-r -`) and bounded sweeps (`sweep -N`) need reasonably modern `hackrf-tools`; `preflight`/`features` will warn on versions too old.
* On Windows, `hackrf_transfer` writes its stdout stream (`-r -`) in text mode, which inserts a 0x0D before every 0x0A sample byte. hackrfpy detects and undoes this on every stream path, so you don't need to do anything; captures to a file were never affected.
* On Windows, point `tools_dir` (or `hrf --tools-dir`, or the `HACKRFPY_TOOLS_DIR` environment variable) at your `hackrf-tools` folder if the binaries aren't on `PATH` — the library resolves the `.exe` names for you.


## FAQs

### How should I be using this?

For scripting and automating HackRF capture, sweep, and transmit from Python when you don't need a GUI, and as a cleaner CLI (`hrf`) over the raw `hackrf-tools`. It is especially useful for capture pipelines (sweep → find signal → capture), batch recording with self-describing SigMF metadata, and feeding samples into downstream processing.

### Does this replace the official hackrf-tools?

No. What this library does is *wraps* `hackrf-tools` to make working with the HackRF One a bit easier on Windows. You still install `hackrf-tools`; this library orchestrates them and gives you a Python API and a friendlier CLI on top.

### Why wrap the binaries instead of using libhackrf bindings?

Portability, especially on Windows. No C extension to compile means no toolchain matching, no build failures, and an install that works once the binaries are present. The trade-off is the system dependency on `hackrf-tools` and a dependence on their stdout/exit behavior, which the library probes and version-checks.

### Will there be signal processing (demod, FFTs, waterfalls)?

Not in this library — it stops at delivering `complex64`, and signal processing belongs downstream. The examples show where that boundary sits: `fm_demod_to_wav.py` demodulates a capture to audible audio using only numpy and the stdlib, as a demonstration rather than an API.

### How often is this updated?

As development continues and as behavior is confirmed on hardware. This repository tracks the working version.


## References

* HackRF official documentation: [https://hackrf.readthedocs.io/](https://hackrf.readthedocs.io/)
* HackRF firmware + tools source (Great Scott Gadgets): [https://github.com/greatscottgadgets/hackrf](https://github.com/greatscottgadgets/hackrf)
* HackRF One product page: [https://greatscottgadgets.com/hackrf/one/](https://greatscottgadgets.com/hackrf/one/)
* `hackrf_transfer`, `hackrf_sweep`, `hackrf_info` man pages / `--help` output (your installed version is the authoritative reference)
* SigMF specification: [https://github.com/sigmf/SigMF](https://github.com/sigmf/SigMF)
* This project's sibling libraries (same author, same structural approach):
    * [tinySA_python](https://github.com/LC-Linkous/tinySA_python)
    * [nanoVNA_python](https://github.com/LC-Linkous/nanoVNA_python)


## Licensing

This project is licensed under the GNU General Public License v2.0. See the [LICENSE](LICENSE) file for details.

The **code in this repository** is released under GPL-2.0-or-later. This licensing does NOT take priority over the official HackRF releases or the decisions of Great Scott Gadgets, and does NOT apply to their products or firmware.

This software is released **AS-IS** — there may be bugs, especially under active development. It is **UNOFFICIAL**: Great Scott Gadgets does not support, maintain, or bear responsibility for it. You are responsible for operating your hardware safely and legally, particularly when transmitting.