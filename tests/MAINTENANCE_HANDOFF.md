# Maintenance Handoff — Cecilia 5

Concise cross-agent status tracker for **Codex**, **Antigravity**, and the repository owner.
See also [SONIC_REGRESSIONS.md](SONIC_REGRESSIONS.md) (Codex PR #2 history) and [COREAUDIO_VALIDATION.md](COREAUDIO_VALIDATION.md) (Phase 5 physical CoreAudio procedure).

## Baseline & Active Branches (2026-12-23)

- **`kaseypocius/cecilia5` `master`**: `85f5a71` (includes merged PR #1 and PR #2 `regression/sonic-correctness`).
- **`kaseypocius/pyo` `master`**: `658c074` (includes upstream `8d34db9` Harmonizer envelope fix; open PR #1 `fix/harmonizer-envelope` adds CI + audio regression tests).
- **Antigravity Draft PRs open for review**:
  1. [PR #3](https://github.com/kaseypocius/cecilia5/pull/3) — `antigravity/normalize-before-pcm-encode` (`da4935d`): Stage non-float normalized renders in 32-bit float WAV before scaling and target encoding; transcode silent staged renders to target format.
  2. [PR #4](https://github.com/kaseypocius/cecilia5/pull/4) — `antigravity/offline-true-peak-reporting` (`b99aab5`): Report exact true-sample `peak_db` across Single-Pass, Auto, Time Chunks, Parallel Branches, and 1..64 channels; clamp integer PCM `peak_db` at `0.0 dBFS`; decode pyo's squared GUI meter amplitude in live progress.
  3. [PR #6](https://github.com/kaseypocius/cecilia5/pull/6) — `antigravity/preflight-format-and-headless-guards` (`1b6fa79`): Validate `> 8 ch` FLAC and `> 4 GiB` RIFF WAV (including float32/float64) during preflight before spawning workers; guard `Resources/Variables.py` against `None` default devices from PortAudio-free `pyo` builds.
  4. `antigravity/handoff-and-coreaudio-guide` ([PR #5](https://github.com/kaseypocius/cecilia5/pull/5)) — This handoff document and [COREAUDIO_VALIDATION.md](COREAUDIO_VALIDATION.md).
  - Companion `kaseypocius/pyo` Draft PRs:
    - [PR #2](https://github.com/kaseypocius/pyo/pull/2) — `antigravity/harmonizer-buffer-bounds` (`dc47e1f`): Fix circular delay-line heap buffer over-read (`winsize=0.15, transpo=0` at 48/96/192 kHz) and multi-wrap `pointerPos` out-of-bounds `ENVELOPE` indexing (`|inc| >= 1.0`) in `src/objects/harmonizermodule.c`.
    - [PR #4](https://github.com/kaseypocius/pyo/pull/4) — `antigravity/delay-circular-buffer-bounds` (`11ad28b`): Fix circular-buffer heap over-reads, `AllpassWG` pre-clamp `detune` underflow, and `NaN` guards across `Delay`, `Allpass`, `AllpassWG`, `SDelay`, `SmoothDelay`, `WGVerb`, and `STRev`.

## Verified Environment & Test Results (Linux x86_64)

- **Host**: Ubuntu 24.04 x86_64, 4 vCPU, 15 GiB RAM, Python 3.12.3, wxPython 4.2.1 (Xvfb `1440x950`), NumPy 1.26.4, libsndfile 1.2.2, native `pyo`/`pyo64` 1.1.0 built from `kaseypocius/pyo@658c074`.
- **Confirmed passing baseline on `85f5a71` + native `pyo@658c074`**:
  - `check_pitch_window_stability.py --repeats 2`: **12/12 renders passed** (`ChordMaker`, `Harmonizer`, `MultiBandHarmonizer`, 0 errors, 5.14s).
  - `check_osc_editors.py` (default, `--raw`, `--shared-port`, `--shared-port --raw`): **4/4 passed**.
  - Full native DSP suites (`test_shipped_modules`, `test_spectral_audio`, `test_synthesis_audio`, `test_new_synthesis_audio`, `test_physical_and_spatial_audio`, `test_ultimate_wavetable`, `test_core_dsp_utilities`, `test_detuned_voice_routing`): **67/67 passed** (270.8s).
  - Mosaïque native DSP & OSC suites (`test_mosaique`, `test_mosaique_source_and_memory`): **57/57 passed** (99.4s).
  - Focused offline/multichannel/cache/memory/I/O/OSC suites (`10` modules): **151/151 passed** (163.2s).
  - Non-audio unit/session/desktop suites (`11` modules + `test_desktop`): **84 passed, 7 skipped**, 0 failed.
  - GUI suites under Xvfb (`test_offline_ui`, `test_chain_integration`, `test_popup_menu`): **75 passed, 2 platform-skipped** (Windows/macOS-specific), 0 failed.
- **P1 Render Comparison (Single-Pass vs Auto vs Time Chunks, 8ch 48 kHz stateful delay fixture, 192,037 frames)**:
  - Float32 WAV: Auto vs Single `max_diff = 0.0`, Time Chunks vs Single `max_diff = 0.0` (including chunk seam), exact repeatability `True`.
  - Master vs stem alignment after pyo's 240-sample startup ramp: `max_diff = 5.36e-7` (float32 rounding).
  - Integer/float exports (WAV 16/24/32/f32/f64, AIFF 24, FLAC 24): all exact frame counts and `<= 1 LSB` crossfade tie difference.
- **P2 Native Worker Memory & Endurance (Linux `/proc/<pid>/statm` + `psutil`)**:
  - 8 consecutive 50ch 48 kHz renders in one persistent worker: RSS stabilized `78.0 -> 78.5 MiB` (`+0.5 MiB` iter1->iter7), FDs constant `3 -> 3`, 0 leftover temp directories.
  - High-channel scaling: 16ch@48kHz peak worker RSS `60.6 MiB` (0.90s); 50ch@96kHz `85.6 MiB` (4.16s); 64ch@96kHz `96.2 MiB` (5.95s).
  - Large source (~117.2 MiB stereo 96 kHz, 160s file, 2s slice): estimate `490.4 MiB`, peak native worker RSS `187.8 MiB` (1.42s).
- **Combined fix verification (`antigravity/normalize-before-pcm-encode` + `antigravity/offline-true-peak-reporting`)**:
  - Clean merge with zero conflicts; **18/18 tests** in `test_offline_pcm_exports` + `test_offline_peak_reporting` passed.

## Remaining Work (Requires macOS / Apple Silicon / Hardware)

- **Untested on macOS arm64**: Native Apple Silicon `pyo`/`pyo64` build verification, macOS wxPython GUI/OSC/undo event ordering, Max/MSP UDP burst testing.
- **Untested on Apple Silicon hardware**: Unified memory pressure, swap behavior, thermal throttling during sustained 50/64-channel 96/192 kHz sessions, and external drive (APFS/exFAT) bounce/rollback performance.
- **Untested physical audio**: All Phase 5 CoreAudio hardware & listening checks documented in [COREAUDIO_VALIDATION.md](COREAUDIO_VALIDATION.md).
