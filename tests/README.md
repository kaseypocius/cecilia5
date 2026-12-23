# Cecilia 5 Test Suites

[Sonic and render regression pass](SONIC_REGRESSIONS.md) covers the five changes after `03405e1`, native comparison fixtures, timings and remaining hardware checks.

## Bit-exact parallel processing

The PCM tests force ordered stitching with the same chunk cuts and compare
every decoded sample with parallel stitching for float WAV and 24-bit FLAC.
Separate tests compare one-worker and multi-worker encoding and normalization.
Coordinator tests cover shared CPU and memory admission, aliased paths, and
cancellation after encoding but before publishing the master and module stem.
[PCM comparisons](test_offline_pcm_exports.py) · [Coordinator tests](test_offline_worker_activity.py)

The corpus tests compare manifest bytes, table samples, and warped ranks.
Resynthesis tests compare the bytes of every frequency, amplitude, and residual
noise value. A separate 96 kHz check matched the analysis of a 28-second
recording at a 65,536-sample FFT with one and two workers across all 166 frames
and 16 tracks. The native suite exercises the offline worker and the manual
pyo backend used for live module checks.
[Corpus construction tests](test_mosaique.py) · [Corpus playback and memory tests](test_mosaique_source_and_memory.py) · [Analysis tests](test_core_dsp_utilities.py)

December 10, 2026 medians on macOS arm64, with serial and parallel runs on
the same fixtures and the first run of each mode excluded. Every comparison
matched byte for byte.

| Measured operation | Serial | Parallel |
| --- | ---: | ---: |
| Stitch and encode the master and three 12-second, 8-channel, 96 kHz FLAC stems | 697 ms | 185 ms |
| Warp 250,000 XYZ points | 79.1 ms | 34.2 ms |
| Build an onset-sliced corpus from eight 30-second stereo WAV files | 756 ms | 431 ms |
| Analyze 30 seconds at 48 kHz with 16 sinusoidal tracks and an 8,192-sample FFT | 298 ms | 258 ms |

The parallel XYZ sort used 30.5 MiB of traced peak allocations, compared with
42.0 MiB when each thread also converted its own ranks and 26.7 MiB for serial
preparation. Speedups depended on the workload. A corpus of eight stereo noise
files at 120 ms per slice took 383 ms serially and 587 ms with four workers.
Sinusoidal analysis with a 2,048-sample FFT took 622 ms serially and 628 ms
with two workers.

```sh
CECILIA_DSP_TESTS=1 PYTHONFAULTHANDLER=1 cecillia/bin/python -B -m unittest discover -s tests -v
```

Full discovery finished with **313 passed and 70 skipped** across 383 tests.
The skips covered 68 opt-in GUI tests, one opt-in UDP loopback test, and one
Windows-only test.

## Bit-exact CPU regressions

The fixed-dry SpectralDelay tests compare float32 sample bits against the full
phase-vocoder graph. They cover master and tap output, a seeded downstream
effect, chunk replay, and an automated mix. SpectralPad tests compare master
and tap samples with zero-valued rotation automation at five channels and
48 kHz and at 50 channels and 96 kHz. They also exercise moving rotation.
[Spectral delay tests](test_spectral_audio.py) · [Pad tests](test_physical_and_spatial_audio.py)

A 65,536-sample, 16-overlap Mosaïque dry bounce fit a 256 MiB budget. The wet
version triggered the RAM guard. [Render memory tests](test_render_memory.py)

On macOS, a 6.1-second dry SpectralDelay bounce at 16 channels and 96 kHz
averaged 1.23 CPU seconds with the full graph and 0.23 CPU seconds with the
dry path. Its PCM matched byte for byte. Routing comparisons against the
previous worker matched serial, multi-output, selected-branch, and muted
master and stem samples. Mosaïque Concat and UltimateGrainer comparisons
matched live warp switches, plus saved warped and unwarped offline renders.
[Mosaïque tests](test_mosaique.py) · [Offline routing tests](test_offline_correctness.py)

Native DSP discovery finished with **291 passed and 70 skipped** across 361
tests. The skips covered opt-in GUI and UDP tests and a Windows-only test.

## Core DSP and shipped-module tests

```sh
CECILIA_DSP_TESTS=1 cecillia/bin/python -B -m unittest discover -s tests -p test_core_dsp_utilities.py -v
CECILIA_DSP_TESTS=1 cecillia/bin/python -B -m unittest discover -s tests -p test_shipped_modules.py -v
```

The catalog checks compile all 109 built-in modules and validate their widget
declarations, routing metadata, and factory presets. The audio suite compares
single-pass and chunked output for 35 modules using stereo fixtures that exceed
the chunking threshold. Each chunked case must reach the stitching stage.
The core suite checks the module API, physical models, sinusoidal analysis,
automation import, random walks, and channel rotation.

Both suites passed all **24 tests**. Full discovery with native DSP enabled
finished with **242 passed and 70 skipped** out of 312 tests.
[Catalog and audio tests](test_shipped_modules.py) · [Core tests](test_core_dsp_utilities.py)

## Mosaïque corpus and bridge tests

Native audio checks exercise all 18 dedicated corpus variants through offline
workers and Cecilia's realtime DSP graph at four channels. They also move
between two distinguishable packed wavetable slices using XYZ automation,
compare a wavetable bounce to chunked replay, and check the exact range loaded
into MosaiqueBinWarper's FFT source. A simulated Max reply selects a wavetable slice
before an axis warp returns the module to local matching. Smoke bounces
exercised both corpus-fed warpers at 65,536 samples and MosaiqueWaveScanSynth at
50 channels and 96 kHz. Catalog tests verify separate stock and corpus entries.
Session tests confirm that old **Synthesis** and **Spectral** paths resolve to
stock modules, and earlier **Mosaique** paths resolve to the named variants.
All 109 built-in modules completed a four-channel FLAC bounce after the split.
Native DSP discovery finished with **254 passed and 70 skipped** out of 324 tests.
[Corpus tests](test_mosaique.py) · [Session tests](test_session.py)

The December 4 native DSP discovery run completed with **218 passed and 70
skipped** out of 288 tests. The corpus builder GUI test passed separately.

```sh
CECILIA_DSP_TESTS=1 cecillia/bin/python -B -m unittest discover -s tests -p test_mosaique.py -v
CECILIA_DSP_TESTS=1 CECILIA_OSC_TESTS=1 cecillia/bin/python -B -m unittest discover -s tests -p test_mosaique.py -v
CECILIA_GUI_TESTS=1 cecillia/bin/python -B -m unittest discover -s tests -p test_chain_integration.py -k test_mosaique_build_button -v
```

Builder tests cover whole files, fixed lengths, onset timing, deterministic XYZ,
mixed sample rates, and cancellation before replacing a saved corpus. Both
synthesis modules played a Cecilia-built corpus in live DSP, single-pass export,
and chunked export with a saved **Live Max** preset. The GUI test uses **Build…**
and verifies that the completed JSON is loaded into the active module.

Axis warp tests verify even rank spacing, shared ranks for ties, and collapsed
axes. Both modules match saved warp settings across live, single-pass, and
chunked renders. Live toggling checks that the chosen slice changes and that
queries pause and resume with a simulated Max bridge.
The December 7 native DSP run finished with **246 passed and 70 skipped** out
of 316 tests.

The Mosaïque v0.2 fixtures cover source files, packed slice bounds, XYZ
automation, four-channel playback, live reply selection, chunk replay, and
rendering a session set to **Live Max**. The granular tests also cover all three
neighbor modes, hold and resume, query cadence at high grain density, stale replies, occupied reply
ports, and pitch correction for a source with a different sample rate. A silent
slice beside a tone verifies that extreme transpose, position jitter, and grain
duration stay within the chosen range. The OSC loopback test checks reordered
replies and requires permission to bind UDP sockets.

A smoke test with Max 8.6.5 used a named two-point FluCoMa dataset and the
companion patch. The live granular capture used the slice returned by Max, and
an offline bounce of the same settings used the local match. The offline module
audit matched single-pass and chunked masters and taps sample for sample, and
parallel branch playback agreed within the normal tolerance.
[Audio and corpus tests](test_mosaique.py) [GUI test](test_chain_integration.py)

### Corpus memory regressions

The December 8 macOS probes used the same inputs and Python environment before
and after the changes. Peak RSS includes the interpreter and implementation's
native allocations. Traced peak measures Python and NumPy allocations tracked
by `tracemalloc` during the operation.

| Workload | Metric | Before | After |
| --- | --- | ---: | ---: |
| Pack 262,144 mono frames into a 64-channel CAF | Traced peak | 272.01 MiB | 2.31 MiB |
| Pack 262,144 mono frames into a 64-channel CAF | Peak RSS | 308.84 MiB | 48.75 MiB |
| Prepare wavetables from 4,096 separate 64-sample ranges | Peak RSS | 425.52 MiB | 244.95 MiB |
| Query 8 warped neighbors from 2 groups in a 250,000-point corpus | Traced peak | 9.54 MiB | 1.20 MiB |
| Project 50,000 slice descriptors onto XYZ | Traced peak | 27.85 MiB | 9.98 MiB |

The packing test checks the write size, channel wrapping, and silent guard
frames. Matching tests compare filtered and warped queries across block
boundaries. Audio tests exercise transitions between wavetable pages in live
DSP and offline, plus single-pass and chunked replay. The query and projection
probes produced identical results before and after the changes.
[Corpus and audio tests](test_mosaique.py) · [Memory guard tests](test_mosaique_source_and_memory.py)

Native DSP discovery completed with **278 passed and 70 skipped** across 348
tests, including the six offline engine integration cases.

## Physical modeling and multichannel tests — December 3, 2026

```sh
CECILIA_DSP_TESTS=1 PYTHONFAULTHANDLER=1 cecillia/bin/python -B -m unittest discover -s tests -p test_physical_and_spatial_audio.py -v
CECILIA_DSP_TESTS=1 PYTHONFAULTHANDLER=1 cecillia/bin/python -B -m unittest discover -s tests -q
```

Headless discovery with native DSP enabled finished with **203 passed and 68
skipped** out of 271 tests. All six offline engine scenarios passed.

- All six physical effects passed single-pass, chunked, and manual real-time
  processing of a four-channel recording. Timed live edits verified string
  retuning, material morphing, and position-dependent pickup response. A
  separate chain used all six effects in series with upstream audio.
- SpectralPad tests verified two imported wavetables, a saved frame offset,
  morphing, and five-channel rotation. ChaosSynth tests verified distinct
  signals and an automated three-channel rotation in eight outputs.
- Resynthesis tests verified the live sine count, independent sine and noise
  gain, and the combined mute through offline automation and live edits.
- Additional single-pass and manual live captures agreed for SpectralPad and
  ChaosSynth in mono at 44.1 kHz and 64 channels at 96 kHz, with orbit enabled.

[Native test cases](test_physical_and_spatial_audio.py)
[Module controls and sources](../whatsnew.md#physical-modeling-effects-and-multichannel-synthesis--december-3-2026)

## December 3, 2026 test results

```sh
CECILIA_DSP_TESTS=1 PYTHONFAULTHANDLER=1 cecillia/bin/python -B -m unittest discover -s tests -p test_new_synthesis_audio.py -v
CECILIA_DSP_TESTS=1 PYTHONFAULTHANDLER=1 cecillia/bin/python -B -m unittest discover -s tests -q
```

The initial December 3 headless run with native DSP enabled finished with
**197 passed and 68 skipped** out of 265 tests. All six offline engine
scenarios passed.

Six native tests cover the new modules through offline single-pass and chunk
renders and the live graph on pyo's manual backend. The tests compare float32
captures within `2e-6` away from transport fades and pace live edits at
256 samples per buffer. Coverage includes pick position, decay, dispersion and
coupling, PADsynth bandwidth and stereo output, editable partial profiles with
Hasegawa ratios, live switching between three attractors, mass–spring motion and
scrubbing, and separate partial and noise processing. Resynthesis checks also
cover reverse playback and a 65,536-sample FFT.
[Synthesis tests](test_new_synthesis_audio.py)
[Module controls and synthesis sources](../whatsnew.md#six-synthesis-modules--december-3-2026)

## December 1, 2026 test results

```sh
CECILIA_DSP_TESTS=1 PYTHONFAULTHANDLER=1 cecillia/bin/python -B -m unittest discover -s tests -q
```

Headless discovery with native DSP fixtures enabled finished with **191 passed
and 68 skipped** out of 259 tests. All six offline engine integration scenarios
passed. The 65,536-sample Spectrum display passed a separate macOS desktop
check with linear and logarithmic zoom.

The opt-in macOS desktop suites reported 16 failures and one error across the
chain and Offline Render Studio tests. The same failures and error reproduced
on the pre-FFT commit `d5e4c60`. The Windows-only native popup case skipped on
macOS. [Desktop test commands](#gui--studio-integration-tests)

## Spectral modules: real sound-file inputs and outputs

```sh
cecillia/bin/python tests/check_spectral_audio.py --full --prefix spectral_audio_full
cecillia/bin/python tests/check_spectral_audio.py --functional
CECILIA_DSP_TESTS=1 cecillia/bin/python -m unittest discover -s tests -p test_spectral_audio.py -v
cecillia/bin/python tests/write_spectral_audio_findings.py
```

The November 10 audit used recorded primary and secondary sources for all 13
spectral modules. Its 130 live/offline cases covered chunks, codecs and
channel/rate combinations, including 44.1 kHz and 50 channels at 96 and 192 kHz.
Twenty separate checks verified transposition, buffered playback,
auxiliary inputs and intentional gating. WAV24 exports have independent PCM
decoding checks. [Findings](reports/spectral_audio_findings.md) retain measured
results and audio hashes. Inputs, outputs, taps and reference WAVs use temporary
folders and are deleted on success, failure or Ctrl+C. The functional audit
generates its own references and can run independently. The earlier 28 saved
WAV examples have been removed. See [cleanup details](reports/spectral_audio/README.md).
The live DSP graph runs on a manual backend; no physical device is
opened. Module defaults remain unchanged.

The large-window regressions compare 65,536-sample offline renders and manual
real-time playback for the 13 spectral modules and ConvolutionReverb. The
fixtures exercise short sources in both warpers, minimum delay with a single
overlap in SpectralDelay, and both modulation stages in BinModulator. CrossSynth
resizes through 16,384, 32,768 and 65,536 during playback. The same suite checks
narrow peaks in the Spectrum display at all three sizes, a 65,536-sample
HardSync waveform, and import of two 65,536-sample wavetable frames.
[Spectral regression tests](test_spectral_audio.py)

Cleanup regressions cover successful runs and partial-output failures in all
four audit modes.

## Unit and Session Model Tests
Run the session model and unit tests from the repository root:

```sh
python3 -m unittest discover -s tests -v
```

## Synthesis modules

```sh
CECILIA_DSP_TESTS=1 cecillia/bin/python -m unittest discover -s tests -p test_synthesis_audio.py -v
CECILIA_DSP_TESTS=1 cecillia/bin/python -m unittest discover -s tests -p test_ultimate_wavetable.py -v
cecillia/bin/python -m unittest discover -s tests -p test_polyphony.py -v
```

The synthesis fixtures render SubtractiveSynth, FormantSynth, HardSync,
WaveTerrain, ModalPercussion, ModalMorph and WavetableMorph with offline
workers and the live graph. They cover chunk replay, four-channel polyphony,
timed slider edits, imported carrier frames, modal material and texture
morphing, and Hasegawa ratios in oscillators and sample playback.
[Synthesis tests](test_synthesis_audio.py)

UltimateWavetable tests check FM and phase modulation sidebands,
reciprocal FM, sync and feedback harmonics, AM, ring modulation and upper
and lower sideband selection. They also exercise live ratio and filter edits,
Hasegawa polyphony, chunk replay, and session reloads with separate pitch and
amplitude files whose positions automate independently.
[UltimateWavetable tests](test_ultimate_wavetable.py)

An additional offline and manual real-time check exercised all 36
combinations of the three file-driven pitch modes, four amplitude modes and
three cycle modes with both modulator files loaded.

## Offline Render Multithread Engine & Persistence Tests
Run the headless offline render engine test suite (exercises worker multiprocessing pools, single-pass rendering, time-chunked overlap crossfading, parallel branch decomposition, multi-stem tapping, batch rendering, and clean cancellation):

```sh
python3 tests/test_offline_engine.py
```

Run the cross-session preferences persistence test suite (exercises serialization and deserialization of all offline settings, type conversions, legacy preference fallback, DAC decoupling, and UI sync logic):

```sh
python3 tests/test_offline_persistence.py
```

## GUI & Studio Integration Tests

For separate wx application lifetimes, run the chain and Studio suites in
different Python processes. Enable `CECILIA_OSC_TESTS=1` for the two-editor
UDP test. On Linux, the [regression run](SONIC_REGRESSIONS.md#test-matrix)
used a virtual display, manual playback, offline workers and no audio device.

To include the full GUI integration tests (including the Offline Render Studio dialog, Routing Graph `[STEM]` badges and context menu toggles, ControlPanel buttons, batch preset tabs, render queue, and live VU meters), install Cecilia's normal wxPython and pyo dependencies and run with an available desktop display:

```sh
CECILIA_GUI_TESTS=1 python3 -m unittest discover -s tests -v
```

Or run the offline render UI and studio integration test directly:

```sh
CECILIA_GUI_TESTS=1 python3 tests/test_offline_ui.py
```

The December 1 macOS run used separate processes for the chain and Studio suites.

```sh
CECILIA_GUI_TESTS=1 PYTHONPATH=tests cecillia/bin/python -B -m unittest -q test_chain_integration test_popup_menu
CECILIA_GUI_TESTS=1 PYTHONPATH=tests cecillia/bin/python -B -m unittest -q test_offline_ui
```

The integration suite creates a temporary preferences profile, module fixtures,
audio files and session files. It exercises persistent editors, running pyo
processing with a manual server, offline rendering, recording, spectrum routing,
presets, shipped module declarations, and session recovery. Physical audio and
MIDI devices require a separate manual check.

On Windows with wxPython installed, the native popup check records the
platform, source hashes and test results. The Windows-hosted workflow also
publishes the JSON report as an artifact and in the run summary.
[Windows popup workflow](../.github/workflows/windows-popup.yml)

```powershell
$env:CECILIA_GUI_TESTS = '1'
python scripts/check_windows_popup.py --report windows-popup-results.json
```

## Offline render monitor

```sh
cecillia/bin/python -B -m unittest discover -s tests -p test_offline_worker_activity.py -v
CECILIA_DSP_TESTS=1 cecillia/bin/python -B -m unittest discover -s tests -p test_mosaique.py -k chunk_monitor -v
```

The monitor tests hold input checking and worker setup open to verify that
elapsed time advances while audio progress stays at zero. They also verify
separate progress for spectral analysis, start-offset playback, chunk replay,
stitching, and branch mixing. A native 50-channel, 96 kHz chunked render checks
Mosaïque corpus preparation, replay, and stitching.

The 91 modules shipped at the time of the render monitor audit completed
four-channel offline bounces to FLAC and reported preparation, rendering, and
encoding. Additional native bounces
checked the 65,536-sample FFT and start offset in BinWarper, custom wavetable
loading in UltimateWavetable and SpectralPad, and branch mixing, master output
writing, and normalization. Native DSP discovery completed with **249 passed
and 70 skipped** out of 319 tests.
[Worker activity tests](test_offline_worker_activity.py) · [Mosaïque tests](test_mosaique.py)

## Sample-level offline correctness regressions

Run real headless worker renders, without a GUI display:

```sh
CECILIA_DSP_TESTS=1 python3 -m unittest discover -s tests -p test_offline_correctness.py -v
```

Requires numpy, pyo and wxPython in the selected interpreter. The shipped-module
correctness suite runs real DSP workers during discovery. The separate replay
fixture suite below requires `CECILIA_DSP_TESTS=1` and skips without that flag.
Audio fixtures use temporary directories. The shipped-module correctness script
redirects HOME to `/tmp`; the separate opt-in replay fixtures do not change HOME.

Together the correctness and replay suites compare single-pass and two-worker
chunked passthrough, delay,
feedback delay, Freeverb and finite convolution renders. Four distinct channel
signals and impulses near the seam exercise sample alignment and channel order.
Independent tests check module taps, exact frame counts, disjoint output mixing
with master gain and muted outputs, shared-ancestor rejection, and cancellation
after worker progress (including process exit, temporary directories and taps).
Tap/master comparisons exclude startup and shutdown ramps; exact-length checks
are separate. Every render now asserts an exact frame count, including unaligned
integer WAV, AIFF and compressed FLAC exports. Additional regressions compare
curved automation, oscillator phase, seeded noise, fades, both overlap curves,
and feedback with a delay longer than the legacy preroll.

Chunks replay from the original session origin with the same seed, automation
and envelope duration, then discard the prefix. This reconstructs DSP history
instead of approximating it with finite preroll. It costs more CPU and temporary
storage, and is not guaranteed to accelerate a single job. Legacy preroll values
remain readable but are unused. Both overlap curves have unity-sum weights for
correlated audio; global fades are applied once during rendering. Master and tap
files are trimmed to the requested sample count after pyo finishes its last buffer.

The original frame-padding and chunk mismatch regressions now pass in the
bundled Python 3.13 environment. Worker shutdown also waits for killed processes,
joins pipe readers and closes all pipes. The follow-up replay suite adds branch fade/filter and warmup alignment checks.
Broader routing topologies and cancellation during worker startup remain outside
this validation.

## Audit all shipped modules

```sh
cecillia/bin/python tests/check_all_modules.py
```

This explicitly runs every `Resources/modules/**/*.c5` module with its init
settings and a generated four-channel source (including seam-adjacent impulses).
It checks single-pass/chunked master and tap samples, exact lengths, finite
samples, channel counts, and a two-source disjoint-branch sum with stem exports.
It repeats the five previously non-reproducible modules even when chunk
comparisons pass, and repeats any other module whose chunk comparison differs. Every job has a 60-second completion deadline.

The runner writes a per-module summary to `tests/reports/offline_modules.md`
and numerical results/errors to `tests/reports/offline_modules.json`. It exits
nonzero if any check fails or remains inconclusive. Audio is temporary. Equality tests cannot establish
correctness for silent init output; such cases are noted in the report. The audit
covers init settings, not every preset, channel configuration or routing graph.
The separate correctness suite tests cancellation and explicit channel identity.

## Earlier all-module routing results

The recorded 69-module retest passed all cases, including 65 with the original
init fixture and four with additional audible spectral diagnostics. Original
silent init results remain recorded; diagnostic passes do not imply those init
settings became audible. Every master, tap and branch stem has the expected
frame/channel count and finite samples. Single-pass/chunked and serial/parallel
comparisons use the unchanged absolute amplitude tolerance of **0.000002**.
The five previously non-reproducible modules also pass repeated single-pass runs.

Validation also passes **14 shipped-module correctness tests**, **14 focused
replay regressions**, **all six engine scenarios**, and general discovery with
**135 passed / 66 skipped** (201 total, native DSP checks enabled). GUI tests were not
enabled. The audit covers four channels at 44.1 kHz and 176,417 frames, init
settings plus the documented diagnostics, not every preset or routing topology.

See [debugging findings](reports/offline_findings.md),
[final per-module results](reports/offline_modules.md), and
[the failing baseline](reports/offline_modules_before_debug.md).

## Focused replay regressions

```sh
CECILIA_DSP_TESTS=1 python3 -m unittest discover -s tests -p test_offline_replay_regressions.py -v
```

This separate 14-test suite preserves coverage for exact lengths and channel
identity, stateful chunk seams, curved automation, oscillator phase, Python/pyo
randomness, fades, master filters, muted outputs, module-requested warmup, and
process/file cleanup during chunk and raw-branch cancellation. It skips without
the opt-in flag. General discovery with all replay fixtures enabled is:

```sh
CECILIA_DSP_TESTS=1 python3 -m unittest discover -s tests -v
```

The all-module runner retains the original silent init results and supplements
them with audible diagnostic fixtures: a half-second source at three times the
original amplitude, plus a -90 dB gate threshold for SpectralGate and Vectral.
Those four results are labeled `pass_with_diagnostic`; they do not imply that
the original init fixture was audible. The sample tolerance and exact-shape
checks are unchanged. Renderer fixes and the additional replay cost are detailed
in [the findings](reports/offline_findings.md).

## Multichannel and codec matrix

```sh
cecillia/bin/python tests/check_multichannel_formats.py --report-prefix multichannel_formats_final
```

The final audit passes **552/552 cases across 69 modules**, using 1/2/4/6/8 input
channels and 1/2/4/6/8/16/64 output channels. It covers WAV, AIFF, FLAC and CAF,
PCM16/24/32 and float32 variants at 44.1/48 kHz. Two scenarios compare chunked
exports against single-pass float references. Checks include exact metadata,
finite samples, input codec channel roundtrips and master/tap sample comparisons.

Ten silent init-fixture cases retain their original results and receive
**10/10 passing audible diagnostics**. `--audible-diagnostics` lowers the four
MultiBandGate thresholds to -80 dB, or extends the short 64-channel
MultiBandDelay/BucketBrigadeDevice cases to 1.25 seconds. It fails if output remains
silent. Per-case frame counts and diagnostic labels are recorded.

`--scenario NAME` and `--module TEXT` select targeted reruns. `--report-prefix NAME`
isolates artifacts from concurrent audits. The runner validates that every job
reaches a terminal state and logs complete failure records. Input-free synthesis
cases and silent cases are labeled rather than treated as file-input/DSP proof.

See [findings, fixes and coverage limits](reports/multichannel_findings.md),
[final matrix](reports/multichannel_formats_final.md), and
[failing baseline](reports/multichannel_formats_before_debug.md).

## PCM and pitch-window regressions

The Linux follow-up isolated a separate pyo 1.0.6 envelope endpoint defect
that can produce nonfinite pitch output even with the corrected window size.
See the [native reproduction and dependency patch](SONIC_REGRESSIONS.md#native-pyo-106-dependency).
The archived stress results below describe their original environment.


```sh
CECILIA_DSP_TESTS=1 python3 -m unittest discover -s tests -p test_offline_pcm_exports.py -v
cecillia/bin/python tests/check_pitch_window_stability.py --report-prefix pitch_window_stability_final
```

All **five focused PCM/window tests** pass: direct overload saturation,
master/tap/branch conversion, mono PCM24 RIFF padding, and native-window boundary
arithmetic. No tolerance was widened to hide the wraparound bug. Float scratch
filenames must end in `.wav` because pyo chooses its container from the extension.
Integer files are encoded after alignment, with saturation; float files preserve
headroom. Non-finite arrays fail instead of silently becoming integer samples.

The stress runner passes **300/300 renders** across ChordMaker, Harmonizer and
MultiBandHarmonizer, checking finite/exact-shaped masters and taps, PCM32 equality
and repeated float-master equality. The effective native window changes by at
most one sample to avoid the reproduced unison circular-read edge; pitch stays
unchanged. See the [stress report](reports/pitch_window_stability_final.md) and
[post-fix routing checks](reports/harmonizer_routing_retest.md).

Earlier general discovery with replay/PCM fixtures enabled: **203 tests,
136 passed and 67 skipped**. The six engine scenarios pass. GUI and physical
hardware checks were not enabled. Exact commands for the supplemental audible
fixtures and explicit scope limits are in the [findings](reports/multichannel_findings.md).

## File size performance and scaling benchmark

```sh
cecillia/bin/python tests/check_filesize_performance.py
```

This benchmark evaluates offline rendering across all **69 shipped modules** over four file size tiers and acceleration strategies:
- **Small (0.50 MB, 1.5s sound, 1.0s render @ 44.1 kHz, 2ch)**: Single-pass baseline.
- **Medium (5.05 MB, 15.0s sound, 5.0s render @ 44.1 kHz, 2ch)**: Medium single-pass file.
- **Large (21.97 MB, 60.0s sound, 10.0s render @ 48.0 kHz, 2ch)**: Extended single-pass file.
- **Chunked Large (21.97 MB, 60.0s sound, 15.0s render @ 48.0 kHz, 4ch)**: Multi-worker time-chunking with overlap crossfade.

High-channel & large-file stress testing is also conducted on dense topologies (`UltimateGrainer`, `Particle`, `Pelletizer`, `Harmonizer`, `StateVar2`, `ConvolutionReverb`) with **120-second (175.8 MB) audio at 96 kHz** across **8 channels** and **50 channels**.

Results:
- **276 / 276 benchmark cases passed** (100% pass rate, 0 failures).
- **12 / 12 high-channel stress tests passed**.
- **Average speedup: 14.2x realtime** (median 14.7x, up to 34.2x).

Reports are saved to [`tests/reports/filesize_performance.md`](reports/filesize_performance.md) and [`tests/reports/filesize_performance.json`](reports/filesize_performance.json).

## Historical 1 GB input throughput benchmark

```sh
cecillia/bin/python tests/check_1gb_performance.py
```

This historical harness rendered short 5–30 second outputs from inputs up to **1.00 GB** (`1,000,000,000 bytes` / 125,000,000 samples @ 48 kHz / 43.4 minutes of audio):
1. **File Size Progression**: Tests memory scaling and throughput across 250 MB, 500 MB, 750 MB, and 1.00 GB audio fixtures.
2. **Cross-Category Representative Modules**: Evaluates 18 modules across all 8 functional categories (`UltimateGrainer`, `Particle`, `Pelletizer`, `StateVar2`, `BrickWall`, `AMFMFilter`, `Distortion`, `DynamicsProcessor`, `FeedbackLooper`, `MultiBandDelay`, `MultiBandReverb`, `Harmonizer`, `ChordMaker`, `PitchLooper`, `SpectralWarper`, `SpectralDelay`, `MatrixReverb`, `StochGrains2`) processing 1.00 GB source files.
3. **Multichannel Outputs**: Bounces 1.00 GB files to Stereo (2ch), 5.1 Surround (6ch), and Octaphonic (8ch).
4. **Time-Chunked Multi-Worker Rendering**: Validates parallel chunking and seamless overlap-crossfading from 1.00 GB source files across multiple worker threads.
5. **Extended Bounces**: Tests long 30-second output renders directly from 1.00 GB audio.

Results:
- **42 / 42 tests passed (100% pass rate, 0 failures)**.
- **Average speedup: 7.5x realtime** (median 5.6x, ranging up to 31.1x).
- **Coordinator-only RSS**: The reported sub-140-MB values exclude native worker processes and do not establish renderer memory bounds or gigabyte-output behavior.

Reports are saved to [`tests/reports/large_file_1gb_performance.md`](reports/large_file_1gb_performance.md) and [`tests/reports/large_file_1gb_performance.json`](reports/large_file_1gb_performance.json).

## Native worker memory and large files

### Wide audio and session memory

The December 8 macOS probes used the same inputs before and after the changes.
The two DSP probes used a 1,048,576-frame mono file at 48 kHz and captured
32-channel output from the native live graph. RSS measures the whole test
process. Traced peak measures allocations tracked by `tracemalloc` during the
given operation.

| Workload | Metric | Before | After |
| --- | --- | ---: | ---: |
| WaveScanSynth with a mono input | Peak RSS | 232.23 MiB | 99.84 MiB |
| Convolve with a mono impulse file | Peak RSS | 234.53 MiB | 107.14 MiB |
| Prepare 50 folder render snapshots with a 36,001-point automation curve | Traced peak | 168.74 MiB | 0.08 MiB |
| Normalize a session with 150,001 automation points | Traced peak | 41.36 MiB | 20.67 MiB |

Bit-for-bit PCM comparisons covered WaveScanSynth with a saved file offset and
both convolution modules with mono and stereo IRs in live DSP and offline
renders. All 13 read-only table modules produced identical audible
eight-channel offline output with shared and independent mono tables. Tests
also cover independent per-file settings in a shared batch and corpus-index
reuse and eviction across consecutive jobs. [Audio regression](test_synthesis_audio.py) · [Batch tests](test_offline_engine.py) · [Corpus tests](test_mosaique_source_and_memory.py)

Native DSP discovery completed with **284 passed and 70 skipped** across 354
tests. The skips covered opt-in GUI and UDP tests and a Windows-only test.

### Large-file worker measurements

Current worker-memory scheduling and high-rate checks are documented in
[the optimization findings](reports/worker_memory_optimization.md). That run
recorded **167 tests / 68 skipped** (235 total); current discovery results are
listed above. Run the
50-channel, 64 MiB input matrix across all 69 modules at 96 and 192 kHz with:

```sh
cecillia/bin/python tests/check_worker_memory_multichannel.py
```

Each case submits two identical jobs with four requested workers and an explicit
8 GiB shared budget. It checks exact metadata, every sample for NaN/Inf, repeated
output equality, process/scratch cleanup, and native pool RSS. Silent init
outputs and timeouts remain distinct recorded outcomes. The default deadline is
60 seconds per pair. `--module`, `--rates`, `--input-mib`, `--budget-mib`,
`--timeout`, and `--report-prefix` select focused retests.
Use `--output-channels 2` for a stereo-output diagnostic with the same
50-channel input. `write_worker_memory_optimization.py` regenerates the current
Markdown findings from the saved matrix, baseline comparison and validation JSON.

`check_delay_memory_optimization.py --baseline-root /path/to/unmodified/source`
compares two-job MultiBandDelay queues against a physically written 1 GiB,
50-channel source at 96 and 192 kHz. It measures worker and pool RSS and compares
baseline/optimized samples. It requires the matching unmodified source snapshot
and writes a separate JSON artifact.

The earlier native size sweeps below are retained as historical measurements;
their fixed watchdog limits are test parameters, not the application's current
shared RAM policy.

```sh
cecillia/bin/python tests/check_offline_memory.py
cecillia/bin/python tests/check_offline_memory.py --resume
cecillia/bin/python tests/summarize_offline_memory.py
cecillia/bin/python tests/check_offline_aux_memory.py
cecillia/bin/python tests/check_offline_memory_utilities.py
cecillia/bin/python tests/check_offline_memory_manager.py
cecillia/bin/python tests/check_offline_memory_paired.py
```

The main sweep uses real 1 MiB/64 MiB/1 GiB/1.125 GiB payloads across all 69 modules, one native child at a time, with a sampled 3 GiB stop and 120-second deadline. It scans all output samples and checks exact metadata. File integrity, audible DSP correctness, timeouts and resource limits are distinct outcomes; silent cases are visible. Auxiliary-slot, 6/10 GiB input retries, and longer output retries are documented in [the findings](reports/offline_memory_findings.md). Do not run large-input copies together without budgeting their combined memory and disk use.

The coordinator integration probe requests six workers with a 1.125 GiB spectral source/impulse and verifies the resulting RAM-driven worker allowance, activity events, chunk export, normalization and cleanup. Its recorded earlier run scheduled serially; the current shared budget may permit more workers. The spectral short-output result is silent and does not establish audible warmup correctness. These checks measure native child RAM rather than coordinator-only `RUSAGE_SELF`. Standalone packaging, other operating systems and arbitrary presets still need validation.

## Reported 50-channel MultiBandDelay conversion

`cecillia/bin/python tests/check_multiband_delay_50ch.py` generates a dense 402-second/48 kHz/50-channel float32 source and renders 60 seconds at 96 kHz/50 channels through the actual coordinator. It requests six workers in Auto mode; the RAM plan schedules one. It validates exact metadata, every output sample, channel-specific frequencies and cleanup, with a 600-second/11-GiB external watchdog. This is a synthetic reproduction using init parameters, not the user's audio or preset. [Measured result](reports/multiband_delay_50ch_48k_96k.md): 101.42 seconds, 5.41 GiB sampled peak worker RSS.
