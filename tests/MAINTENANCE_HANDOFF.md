# Cecilia 5 maintenance handoff

## Merged changes as of 2026-12-24

Cecilia5 `master` at `0d7160f` includes the following changes. See [SONIC_REGRESSIONS.md](SONIC_REGRESSIONS.md) for the earlier regression history.

| PR | Reviewed commit | Behavior |
| --- | --- | --- |
| [#7](https://github.com/kaseypocius/cecilia5/pull/7) | `5123b26` | Live and offline mute bypass count only reachable output cables. |
| [#6](https://github.com/kaseypocius/cecilia5/pull/6) | `af5ff1c` | Preflight checks the FLAC channel limit, RIFF padding, per-channel float WAV headers and normalization staging size. Missing default audio devices fall back to index zero. |
| [#3](https://github.com/kaseypocius/cecilia5/pull/3) | `b29dc2a` | Normalization preserves headroom until encoding, converts silent exports and reports the encoded sample peak. |
| [#4](https://github.com/kaseypocius/cecilia5/pull/4) | `d5973e5` | Masters, stems and stitched chunks report post-encoding sample peaks, including deferred output. The writer accounts for PCM WAV rounding and clipping and rescans formats such as OGG after closing the file. |

Pyo `master` at [`f5a88f7a`](https://github.com/kaseypocius/pyo/commit/f5a88f7a) includes the Harmonizer, delay, oscillator and interpolation fixes from Pyo PRs #2, #4, #5 and #6. [Pyo #1](https://github.com/kaseypocius/pyo/pull/1) remains open for additional Harmonizer tests and CI.

## Pending Draft PRs (Round 2)

| Repo / PR | Branch & Commit | Behavior & Verification |
| --- | --- | --- |
| [cecilia5 #8](https://github.com/kaseypocius/cecilia5/pull/8) | `antigravity/chaosmod-mono-and-plugin-curve-guards` (`9d5b276`, base `c39274f`) | Keeps `CeciliaChaosModPlugin` LFOs mono when `len(self.input) < 2` (fixing +6 dB doubling and 2-ch bypass expansion on mono outputs) and adds `CeciliaPlugin._findGraphLine` fallback to `LinTable`/flat knob endpoints on missing or empty grapher curves. Adds `tests/test_master_plugins.py` (pre-fix: 3 fail, 1 error / 5; post-fix: **66/66 passed** in `77.72s` across 7 suites; stereo/quad `ChaosMod` bit-exact `max_abs_diff = 0.0`). |
| [pyo #8](https://github.com/kaseypocius/pyo/pull/8) | `antigravity/phasevoc-bounds-and-wrap` (`08a8f3f`, base `24bf433`) | Fixes `phasevocmodule.c` bounds, infinite-loop phase wraps, and non-finite guards across 10 PV objects (310/310 ASan+UBSan, 191/191 `pyo64` UBSan, 20/20 normal cases bit-exact `0.0`). |
| [pyo #9](https://github.com/kaseypocius/pyo/pull/9) | `antigravity/sfplayer-pan-table-waveguide-bounds` (`fa42741`, base `24bf433`) | Replaces unbounded `SfPlayer`/`SfMarkerLooper` stack VLAs with bounded zero-initialized heap buffers and adds NaN-safe/bounds guards across `Switcher`, `Selector`, `TableMorph`, and `Waveguide` (271/271 ASan+UBSan, 152/152 `pyo64` UBSan, 15/15 normal cases bit-exact `0.0`, 0 merge conflicts vs pyo #8). |

## Current Linux checks

**48 of 48 passed** on Debian 13 x86-64 with Python 3.13.5, wxPython 4.2.3, NumPy 2.2.4 and Debian Pyo 1.0.6. This run used the merged Cecilia5 code and the packaged Pyo dependency. The separate Pyo source checks are recorded in [Pyo #3](https://github.com/kaseypocius/pyo/pull/3).

Reproduce from the repository root in Bash with the DSP dependencies installed.

```bash
CECILIA_DSP_TESTS=1 python -m unittest \
  tests.test_audio_file_io tests.test_offline_pcm_exports tests.test_offline_peak_reporting \
  tests.test_offline_preflight_and_headless tests.test_routing_mute \
  tests.test_offline_engine.OfflineEngineTests.test_{normalize_known_peak_matches_full_scan,stitch_creates_output_directory_and_rejects_damaged_intermediates,branch_mix_rejects_missing_or_invalid_intermediates,trim_and_export_branch_matches_separate_passes}
```

During review, 52 additional comparisons matched the writer's peak to the decoded file across WAV, AIFF, FLAC and OGG. These spot checks are separate from the 48 automated tests.

## Earlier Linux results on Cecilia5 `85f5a71`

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

## Remaining Work (Requires macOS / Apple Silicon / Hardware)

- **Untested on macOS arm64**: Native Apple Silicon `pyo`/`pyo64` build verification, macOS wxPython GUI/OSC/undo event ordering, Max/MSP UDP burst testing.
- **Untested on Apple Silicon hardware**: Unified memory pressure, swap behavior, thermal throttling during sustained 50/64-channel 96/192 kHz sessions, and external drive (APFS/exFAT) bounce/rollback performance.
- **Untested physical audio**: All Phase 5 CoreAudio hardware & listening checks documented in [COREAUDIO_VALIDATION.md](COREAUDIO_VALIDATION.md).
