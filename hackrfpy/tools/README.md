# tools/

Scripts for checking hackrfpy on real hardware and collecting evidence for bug
reports. None of them transmit, except `new_features_check.py --tx`,
which asks first. Run them from the `hackrfpy/` folder with
`uv run python tools/<name>.py`; every script takes `--help`, and `--tools-dir`
if `hackrf_transfer` isn't on your PATH.

| Script | Board needed | What it answers |
|---|---|---|
| `hackrfpy_diagnostics.py` | yes | Does everything work on this machine? Runs every receive path and writes a zip to attach to a bug report, with serial numbers, user name and computer name removed. Start here. |
| `new_features_check.py` | yes | Do the features added in the `[Unreleased]` changes work on this board? Receiver start, WAV files, split sweeps, `ppm`, trigger timeout, Ctrl-C, clock and flash status, and writes a zip. Receive-only unless you add `--tx FREQ` (transmits into a **dummy load**) or `--bias-tee` (3.3 V on the antenna connector, for a **voltmeter**); both ask again before they start. `--trigger` and `--trigger-from SERIAL` (experimental) record on a real trigger pulse. |
| `hrf_check.py` | yes | Do the `hrf` commands work on this board? Runs every command, including `clock`, `debug` and `spiflash read`, and writes a zip. Never writes firmware; transmit commands are only printed. `--reset` also reboots the board. |
| `throughput_sweep.py` | yes | What's the highest sample rate this computer keeps up with, through a file and through a pipe? `--consumer-ms` shows how much processing time per block a pipe leaves you. |
| `soak_test.py` | yes | Does it stay healthy for hours? Watches for occasional overruns, memory growth, leftover processes and the board refusing to open. |
| `gain_survey.py` | yes | Which LNA/VGA gains suit this antenna and frequency without clipping? |
| `check_recording.py` | no | Is this recording intact? Length, sha256, overruns recorded at capture time, Windows newline damage, clipping. |
| `verify_hackrf_stdout.py` | yes | Does this `hackrf_transfer` corrupt `-r -` output? Standard library only, independent of hackrfpy: for reporting the Windows text-mode bug upstream. |

Each script's output folder or files are named with the date and time, so
repeated runs don't overwrite each other. The scripts are tested against stub
binaries on every CI platform (`tests/test_tools.py`).
