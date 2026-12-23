# Sonic and render regression pass

The comparison starts at `03405e1`. The five reviewed changes are `6a7c4c4`,
`88d290c`, `ff4b665`, `ad7c0b0` and `12656e8`. Fixes are on
`regression/sonic-correctness`, based on the last of those changes.

## Confirmed failures

* **OSC** — On the original head, two editors, three polling ticks and two
  bindings per editor produced 4 of 12 updates. Visibility filtering and an
  outstanding display batch both stopped polling. The new order delivers all
  12 callbacks to the right owners while still batching just two display
  updates. This exercises Cecilia's real slider/range methods and callback
  dispatch with simulated receivers and wx event delivery. The separate
  Mosaïque UDP round trip exercises real loopback and out-of-order replies.
  A separate two-port native probe changed selection before draining the
  queued calls. All six SigTo readings in each mode equalled the pyo
  receiver output exactly. Raw reception matched the packets. With default
  smoothing, 0.75 settled at 0.7499856948852539 in this fixture. The probe
  keeps the normal smoothing behavior in the application.
  OSC still uses Cecilia's deferred widget path, so GUI stalls can add latency.
* **Envelope timing** — With no tap, an output Sig could run before its fade
  and read the previous buffer. At 44.1 kHz the stereo feedback fixture had
  954 differing samples, maximum absolute error 0.009450932. A constant
  manual-backend source was silent at frame 239. Scheduling the fade first
  fixes master, live and branch paths. Adding a stem no longer changes this
  fixture's master.
* **Convolve** — The fully wet bypass omitted Interp rounding. Preblending
  the tables also changed native TableMorph results at fractional settings
  and at 1. Restored the native operations for those cases. Kept the dry
  bypass and direct first impulse at zero. Four-channel comparisons at
  morph 0, .25, .33, .5, .9 and 1 match flat automation exactly for the tap,
  downstream seeded BucketBrigadeDevice and master.
* **Native teardown** — A dead weak proxy raised ReferenceError during
  matrix retention on Python 3.13. Eleven playback tests hit this before
  the fix. Inspecting actual object types retains the matrix owners without
  dereferencing proxies.
* **Cache** — Same-size file replacement with preserved mtime reused a key.
  Overlapping scopes could leak a previous cache directory. Corrupt entries
  survived runs, failed replacements left temporary files, and InterruptedError
  from a waiter was treated as an I/O fallback. The cache now checks file
  identity and timestamps, isolates overlapping scopes, checks CRC32 over
  bounded reads, repairs bad entries under lock and propagates interruption.
  CRC32 detects accidental corruption. The extra verification read can cost
  time on large banks. Worker lock files stay in the run directory until
  manager cleanup to avoid splitting a lock across different inodes.
* **Resource limits** — Concurrent render specs reserved one preparation
  worker but cache leaders could start four. Both pad variants also checked
  machine CPU count directly. They now use the admitted preparation limit.
* **I/O and publication** — An undersized view was accepted as a native
  double buffer. The reader now checks shape, dtype, capacity, alignment,
  contiguity and writability. Branch stems-only export overwrote a prior master.
  A failed second replacement could remove the completed master, and the
  coordinator could report success after normalization failed. Overwrites and
  sets are staged, normalized before publication and rolled back on errors.
  A partial worker write must now leave exactly the previous completed file.
  A global −6 dB target previously used the job default of −0.1 dB, while an
  explicit job target of 0 dB fell back to the global value. Both targets
  are now checked on decoded master and stem samples.

## Follow-up findings

* **Shared OSC ports and wx callbacks.** Two live modules each constructed
  an OscReceive for the same UDP port. The second bind crashed pyo 1.0.6.
  Cecilia now owns one receiver per port in the playback graph. Bindings
  look up their addresses independently. The first binding sets the
  initial value for a shared address. A UDP bind check reports an occupied
  port before native setup. Another process could still take the port in
  the gap between the check and the native bind.
* **Saved control values.** Sampler OSC callbacks touched wx widgets on
  the polling thread. They now run on the GUI thread. Moving both range
  handles over OSC changed the edited session from [.125, .875] to
  [.25, .75]. The display and DSP now receive the gesture while the saved
  values stay [.125, .875] until a user edit.
* **Export validation.** Time Chunks failed to create a new batch output
  directory. A shortened chunk could replace a good bounce with a silent
  tail. A missing branch was treated as muted, a missing channel was
  duplicated and mismatched sample rates were accepted. The worker now
  checks every required frame, rate and channel count and distinguishes
  explicitly muted cables from missing recordings. A float WAV with a
  NaN in channel three failed validation at 1025 frames but published
  at 1024 frames because it needed no trim. The direct path now scans in
  bounded blocks. Both cases retain the previous completed master.
* **Batch integrity.** With two source sounds of 0.5 and 0.25 seconds,
  the single-bounce duration button picked the first source and the preset
  batch kept the 0.2-second timeline despite the sound duration preference.
  Both now use the selected 0.25-second source without altering the live
  timeline. Studio checks the final master, module and branch filenames
  against batch inputs and other outputs, including two input formats
  with the same basename. It rejects batches with no enabled output.
  The coordinator also rejects aliases between a master's path and a
  module stem, including hard links.
* **Blocking renders.** Each call retained the preceding completion
  wrapper and its result queue. A callback exception left the caller
  waiting indefinitely. A per-run future now returns the summary or
  raises the exception, preserving the original callback across reuse.
* **Desktop checks.** Earlier tests assumed a retired synchronous bounce
  API, per-channel FM oscillators, one Bucket Brigade cutoff and equal
  power Flanger scaling. The updated checks drive Studio, inspect each
  source and duration, verify actual channel replication and sideband
  ordering, and exercise both cutoff controls with shared jitter. Flanger
  has averaged enabled voices and applied 0.7 output gain since its
  introduction in `34ec605`. Its help and tests now describe that baseline.
  Its DSP and gain are unchanged.

### Queue, cancellation and stems-only regressions

* In Single-Pass, Time Chunks and branch mixing, cancelling one manager
  deleted a different manager's completed bounce and temporary encode.
  A filename prefix and the absence of an original file were insufficient
  to establish ownership. Workers now stage even new masters in private
  directories. Only the coordinator publishes them. This protects concurrent
  writers from cancellation cleanup. Independent successful renders targeting
  the same path can still replace one another.
* Retrying a job could normalize a previous branch stem. The coordinator
  resets the result lists, peak, timing and error fields before each run.
  It also reports invalid durations that fail before dispatch and rejects
  jobs with no outputs, which previously returned success in all three modes.
* When a progress callback raised, a persistent worker could pass job A's
  completion to job B. An idle notification failure left 256 MiB reserved
  in a one-slot pool. The pool now retires interrupted commands, preserves
  the slot for restart and releases reservations even on callback errors.
  Workers that exit before reporting ready are reaped with their diagnostic.
* The wx Studio rejected branch-only Single Bounce requests and missed
  branch files in its monitor and playback selection. The real dialog
  exported two nonzero 8820-frame stems at 44100 Hz, preserved an existing
  master and selected the first new stem. A first rerun reported a branch
  conflict before the master in a duplicate-basename batch. Restoring
  master-first validation preserved the original diagnostic.

### Native pyo 1.0.6 dependency

On this Linux host the stock single-precision Debian package and an
unmodified source build both returned NaN from pyo Harmonizer. A manual
pyo-only probe failed at 44100, 48000 and 96000 Hz. The two-source Studio
fixture had a finite input and a finite StochGrains stem. All 132300
samples of both the stereo Harmonizer tap and master were nonfinite at
44100 Hz. The problem also reproduced on the pre-change baseline.

The [pyo 1.0.6 source](https://github.com/belangeo/pyo/blob/1.0.6/src/objects/harmonizermodule.c)
starts the pointer at 1.0. Interpolation then reads beyond the last
envelope entry at index 8192. The [separate dependency patch](../patches/pyo-1.0.6-harmonizer.patch)
uses that endpoint directly in all four parameter combinations and both
overlapping windows. It leaves interior interpolation and pitch unchanged.
Merging Cecilia does **not** rebuild or modify the installed pyo library.

To reproduce the isolated comparison with a clean pyo 1.0.6 source tree
and its development headers, run the following in a disposable Python
environment. Set the two paths to the Cecilia and pyo source directories.
The compiler also needs the Python, libsndfile, PortAudio, PortMidi and
liblo headers and libraries.

```bash
cd "$PYO_SOURCE"
git apply --check "$CECILIA_SOURCE/patches/pyo-1.0.6-harmonizer.patch"
git apply "$CECILIA_SOURCE/patches/pyo-1.0.6-harmonizer.patch"
python setup.py build_ext --inplace
export PYTHONPATH="$PYO_SOURCE:$CECILIA_SOURCE:$CECILIA_SOURCE/tests:$PYTHONPATH"
cd "$CECILIA_SOURCE"
python -B tests/check_pitch_window_stability.py --repeats 2 --report-prefix pitch_endpoint
```

The comparison build removed the invalid samples in the Studio fixture.
Twelve additional 48 kHz, eight-channel renders of ChordMaker, Harmonizer
and MultiBandHarmonizer passed, including repeated float masters and
PCM32 exports. Maximum absolute comparison error was 2.32830644e-10.
The separate pyo64 corpus cache checks used the original double-precision
binary. Check the actual Mac build before drawing conclusions about its
native renderer.

## Native comparisons

Debian 13 x86-64, Python 3.13.5, pyo 1.0.6, NumPy 2.2.4, wxPython 4.2.3,
two CPU equivalents and an 8 GiB cgroup. Dependencies were extracted into a
private directory. Playback used pyo manual processing and offline workers
used its offline backend. No physical input or output device was used.

The wide test uses a 233 Hz source with strictly increasing channel gains,
13 ms delay, 0.6 feedback, start offset .0317 s, 256-frame buffers, .081 s
crossfade and .005 s global fade. It checks every decoded float WAV sample
by streaming hashes, including seams, verifies increasing peaks and rejects
nonfinite data. Each row compares Single-Pass combined export with Auto
combined export and separate explicit Time Chunks master-only and stems-only
exports. Auto retains two windows from a single DSP pass.

| Channels | Rate (Hz) | Exact frames per file | Differences |
|---:|---:|---:|---:|
| 2 | 44100 | 176437 | 0 |
| 8 | 48000 | 192037 | 0 |
| 16 | 48000 | 192037 | 0 |
| 50 | 96000 | 384037 | 0 |
| 64 | 96000 | 384037 | 0 |
| 50 | 192000 | 768037 | 0 |

SpectralWarper at 48 kHz uses 192071 frames, a .0237 s offset and a .077 s
normalized equal-power overlap. Both outputs match exactly between all three
modes. The master also matches the tap multiplied by pyo's float32 startup
ramp (240 accumulated increments). Comparing a pre-server tap directly to
the master would mistake that intentional gain ramp for misalignment.
No additional failure in window selection, warmup discard or stitching was
reproduced. Crossfade arithmetic is retained. Integer rounding and float64
low bits can differ between a single unwindowed pass and a stitched pass.

For a separate baseline comparison, render a stereo, 48 kHz, .413 s
`check_spectral_audio.module_snapshot` with the same one-second WAV for
both inputs. Generate channel-first Gaussian samples with
`np.random.default_rng(442).normal(0, .05, (2, 48000))` and use
`_write_wav_float32`. Compare the decoded module tap against the same
fixture from a clean archive of `03405e1`.

| Fixture | Max absolute error at 12656e8 | After |
|---|---:|---:|
| Convolve, fully wet, morph 0 / .25 / .5 | 7.45e-9 | 0 |
| Convolve, fully wet, morph 1 | 1.12e-7 | 0 |
| ConvolutionReverb dry, SpectralDelay dry | 0 | 0 |
| StringResonator, MaterialResonator, ScannedBody defaults | 0 | 0 |
| Binaural default | 2.98e-8 | 2.98e-8 |
| SpectralPad zero rotation | 1.49e-8 | 1.49e-8 |

Retained Binaural and pad optimizations within the existing absolute 2e-6
DSP threshold (zero relative tolerance). These two baseline comparisons
are numerically close, not bit-exact. The suite additionally checks fixed
and moving spatial controls, Mosaïque variants and all 20 corpus modules.
The spectral delay and pad rotation bypass tests retain bit-level checks.
No claim of equivalence for every preset or third-party module is implied.

Corpus searches matched direct scans in order and object identity at 1023,
1024, 1025, 50000 and 250000 slices. Cases include all eight warp combinations,
ties, a constant axis, subsets, full groups and the first indexed query after
16 eligible direct searches. No tree change was needed. Cache tests compare
bytes for analysis, wavetable, grain and pad results. The precision test
uses real native DataTables in separate pyo and pyo64 processes with the
cache width selector set to the observed native width. The full render
matrix used single-precision pyo.

A separate codec check used 1031 frames, 256-frame writes, 67-frame reads,
one impulse per channel at frame `13 * channel + 5`, amplitude
`(channel + 1) / 128`, and a final frame of −.25. All 82 round trips were
exact. WAV used PCM16/24/32 and float32/64, AIFF and CAF used PCM16/24/32
and float32, and FLAC used PCM16/24 at 2 and 8 channels. A separate
subprocess probe terminated a waiter while another process held its cache
lock. A subsequent writer acquired the lock without leftover temporary data.

## Performance observations

One additional combined master and stem bounce per mode with the wide
fixture gave these **wall seconds / child CPU seconds**. The outputs of
all three modes were sample-identical for each layout. Other tests shared
the two CPUs, so wall time is sensitive to contention. Auto used less
worker CPU than replay in these cases but did not consistently finish first.

| Layout | Single-Pass | Auto | Time Chunks |
|---|---:|---:|---:|
| 50 at 96 kHz | 1.873 / 1.160 | 1.745 / 1.089 | 1.872 / 1.475 |
| 64 at 96 kHz | 1.448 / 1.037 | 1.950 / 1.240 | 1.589 / 1.823 |
| 50 at 192 kHz | 2.117 / 1.691 | 2.770 / 1.829 | 2.328 / 2.500 |


Median child CPU seconds over three measured jobs after one warmup. Each job
includes worker startup, a master and a tap, eight channels, 48 kHz and
2.013 seconds, with a deterministic stereo noise source (seed 7).

| Fixture | 03405e1 | 12656e8 | After |
|---|---:|---:|---:|
| Convolve, morph .33, wet 1 | .579 | .586 | .596 |
| SpectralDelay, fixed dry | .218 | .248 | .242 |

On the same shared host, median wall time for a warm sinusoidal analysis
cache hit was .65 ms before and .50 ms after, against 121 and 104 ms uncached
(2 s stereo, 48 kHz, FFT 2048, 16 tracks). Eight indexed queries at 250000
slices took .54 and .61 ms. Cache hits and searches used five measured runs,
uncached analysis three. Treat these short, shared-host measurements as
cost estimates. They do not establish a speedup or a Mac performance bound.

For the follow-up, a 64-channel 96 kHz float WAV with 96037 frames
and a 7680-frame crossfade produced the same decoded sample hash before
and after the stitch checks. Median process CPU time was 44.16 ms on
`12656e8` and 41.96 ms on the PR branch over five warm runs. Validation
of an already exact-length recording increased from 0.08 ms to 12.28 ms
because the new path reads all samples. This extra pass only applies when
re-encoding and trimming would both be skipped.

A three-job queue compared `82119bb` with the per-job cleanup change
`1ec65f9`. Each job used the feedback fixture above, eight channels at
48 kHz, 192037 frames, one worker, explicit Time Chunks, a master and a tap.
At each Done callback, the total WAV sizes in manager scratch directories
were 18678304, 37356608 and 56034912 bytes before the change. Afterward
each callback saw 18678304 bytes. The shared cache survived between jobs
and all scratch directories were gone after shutdown. The six decoded
outputs had identical combined hashes across versions. Child CPU time
was 1.04 s before and .74 s after in this single run under load. The disk
space comparison is reproducible without making a speed claim.

## Verification

Run from the repository root with Bash and an isolated Python containing
NumPy, pyo, wxPython and libsndfile. The UDP test needs loopback access.

```bash
export CECILIA_DSP_TESTS=1 CECILIA_OSC_TESTS=1 PYTHONFAULTHANDLER=1
export OPENBLAS_NUM_THREADS=1
PYTHONPATH="$PWD:$PWD/tests:$PYTHONPATH" python -B -m unittest -v \
  test_offline_pcm_exports test_offline_correctness test_offline_replay_regressions \
  test_offline_worker_activity test_mosaique test_mosaique_source_and_memory \
  test_prep_cache test_core_dsp_utilities test_physical_and_spatial_audio \
  test_new_synthesis_audio test_spectral_audio test_ultimate_wavetable \
  test_session_gui_updates test_render_memory test_offline_engine test_audio_file_io
PYTHONPATH="$PWD:$PWD/tests:$PYTHONPATH" python -B -m unittest -v test_offline_multichannel_input
python -B tests/check_osc_editors.py
python -B tests/check_osc_editors.py --raw
python -B tests/check_osc_editors.py --shared-port
python -B tests/check_osc_editors.py --shared-port --raw
python -B -m unittest discover -s tests -v
# With a display, run the wx applications in separate Python processes.
export CECILIA_GUI_TESTS=1
PYTHONPATH="$PWD:$PWD/tests:$PYTHONPATH" python -B -m unittest -v test_chain_integration test_popup_menu
PYTHONPATH="$PWD:$PWD/tests:$PYTHONPATH" python -B -m unittest -v test_offline_ui
```

The initial run loaded 205 tests before the new coverage. Eleven failures
were dead proxies, and one UDP test was blocked by the network sandbox.
A permitted loopback rerun passed. In a later combined run the manual test
installed headless callbacks in the test process. The manual probe now
runs in its own process so subsequent GUI callbacks remain active.

## Test matrix

The initial targeted run passed 228 tests in 275.065 s and the additional
multichannel input run passed eight in 3.919 s. The table includes the
subsequent tests from full discovery.

| Suite | Passed | Failed | Skipped | Blocked |
|---|---:|---:|---:|---:|
| `test_offline_pcm_exports` | 12 | 0 | 0 | 0 |
| `test_offline_correctness` | 17 | 0 | 0 | 0 |
| `test_offline_replay_regressions` | 16 | 0 | 0 | 0 |
| `test_offline_worker_activity` | 30 | 0 | 0 | 0 |
| `test_mosaique` | 28 | 0 | 0 | 0 |
| `test_mosaique_source_and_memory` | 29 | 0 | 0 | 0 |
| `test_prep_cache` | 15 | 0 | 0 | 0 |
| `test_core_dsp_utilities` | 16 | 0 | 0 | 0 |
| `test_physical_and_spatial_audio` | 8 | 0 | 0 | 0 |
| `test_new_synthesis_audio` | 6 | 0 | 0 | 0 |
| `test_spectral_audio` | 12 | 0 | 0 | 0 |
| `test_ultimate_wavetable` | 4 | 0 | 0 | 0 |
| `test_session_gui_updates` | 11 | 0 | 0 | 0 |
| `test_render_memory` | 31 | 0 | 0 | 0 |
| `test_offline_engine` | 7 | 0 | 0 | 0 |
| `test_audio_file_io` | 4 | 0 | 0 | 0 |
| `test_offline_multichannel_input` | 8 | 0 | 0 | 0 |
| **Total** | **254** | **0** | **0** | **0** |

The 15 requested suites account for 242 tests. The I/O and multichannel
input suites add 12. The four native OSC probe runs and the codec and
timing experiments are separate. Across shared and independent ports with
smoothing on and off, all 24 DSP readings matched the receiver. Raw
reception also matched the exact packet values. A real wxPython test
switched editors before queued updates ran, confirmed the DSP and saved
values independently, then rebound the port after shutdown.

### Discovery and desktop verification

These runs overlap. The stock headless run preceded the last range and
desktop test additions. The final test count uses the clean discovery
run and the separate desktop runs, counting each test method once.

| Run | Passed | Failed | Skipped | Blocked |
|---|---:|---:|---:|---:|
| Stock Debian pyo, initial headless discovery | 353 | 2 methods, 3 subtests | 69 | 0 |
| Stock Debian pyo, Studio before the dependency patch | 0 | 1 | 0 | 0 |
| Isolated pyo endpoint fix, final headless discovery | 364 | 0 | 72 | 0 |
| Stock Debian pyo, wx chain and popup | 75 | 0 | 1 | 0 |
| Isolated pyo endpoint fix, wx Studio | 1 | 0 | 0 | 0 |

The stock failures are the three pitch-module subtests and the Studio
export containing Harmonizer. Repeating the two affected test methods
on the updated Python code reproduced all three stock failures and
passed with the dependency patch. An intermediate discovery run loaded
the previous render engine before the Studio helper was added and reported
four import errors. All 31 persistence and worker tests passed together
in a fresh process. A separate set of 92 session, worker, render memory,
preparation cache and mute routing tests passed in three consecutive runs.

The desktop runs used wxPython 4.2.3 under Xvfb at 1440 × 950. Four
platform-independent popup tests also run in headless discovery.
Headless discovery took 388.006 seconds and preceded the addition of the
new desktop-only branch selection case. The final chain and popup run took
65.044 seconds and Studio took 14.351 seconds. Including those separate wx
runs, 436 unique tests passed across the two builds and one skipped.
The remaining skip exercises the native Windows popup event loop.
No physical audio device, Mac or Max/MSP test is included in these counts.

## Changed files and review guide

| Commits | Implementation | Tests under `tests/` |
|---|---|---|
| `471fd67`, `565f35e`, `7307915` | `Resources/audio.py` | `test_session_gui_updates.py`, `check_osc_editors.py` |
| `1f72f41`, `c5c14f4` | `Resources/audio.py`, `Resources/OfflineRender.py` | `test_core_dsp_utilities.py`, `test_offline_replay_regressions.py` |
| `49cd586` | `Resources/AudioFileIO.py` | `test_audio_file_io.py` |
| `f7f5057` | `Resources/PrepCache.py`, `Resources/OfflineRender.py`, `Resources/modules/Synthesis/SpectralPad.c5`, `Resources/modules/Mosaique/MosaiqueSpectralPad.c5` | `test_prep_cache.py`, `test_offline_worker_activity.py` |
| `60c1d61` | Existing Mosaïque matcher | `test_mosaique.py` |
| `5d8e5a7`, `ab28ede` | `Resources/OfflineRender.py` | `test_offline_pcm_exports.py`, `test_offline_worker_activity.py`, `test_render_memory.py` |
| `d737f69` | `Resources/modules/Resonators&Verbs/Convolve.c5` | `test_physical_and_spatial_audio.py`, `test_spectral_audio.py` |
| `d39c6e4`, `432452e` | Cache keys and harness isolation | `test_prep_cache.py`, `test_core_dsp_utilities.py`, `test_offline_replay_regressions.py` |
| `bded486`, `3b9449b`, `c75c2f5` | `Resources/audio.py`, `Resources/CeciliaLib.py` | `check_osc_editors.py`, `test_session_gui_updates.py`, `test_chain_integration.py` |
| `577a22e`, `a6f9638` | `Resources/OfflineRender.py` | `test_offline_engine.py`, `test_offline_pcm_exports.py`, `test_offline_worker_activity.py` |
| `e3b7a0a`, `3ccfb8f` | `Resources/OfflineRenderDialog.py`, `Resources/OfflineRender.py` | `test_chain_integration.py`, `test_offline_ui.py` |
| `36957b5`, `2b0b5d7` | `Resources/modules/Filters/Flanger.c5` help | `test_routing_mute.py`, `test_chain_integration.py` |
| `a6dcbd3` | `patches/pyo-1.0.6-harmonizer.patch` | Existing pitch stability probe and Studio |
| `0a90063` | `Resources/OfflineRender.py` staging, retries and validation | `test_offline_pcm_exports.py`, `test_offline_worker_activity.py`, `test_render_memory.py` |
| `9b5632f`, `1ec65f9` | `Resources/OfflineRender.py` worker lifecycle and scratch | `test_offline_worker_activity.py` |
| `afb09b8` | `Resources/OfflineRenderDialog.py` branch-only exports | `test_chain_integration.py` |

Documentation changes cover this file, `tests/README.md` and `OFFLINE_RENDER.md`.

## Desktop and hardware checks still required

* On the M1 Max, repeat the suite with the installed pyo build, then run
  sustained 50/64-channel 96 kHz and 50-channel 192 kHz sessions. Watch
  macOS resident memory, swap, cancellation, thermal scaling and dropouts.
* On CoreAudio hardware, route numbered impulses through each physical or
  aggregate output. Check device order, clock drift, round-trip latency and
  buffer changes against the offline reference.
* In macOS wxPython, switch and retire editors with automation and OSC events
  queued. Check slider, range and sampler gestures, undo and saved values.
* In Max/MSP, drive simultaneous module addresses and corpus replies under
  burst load. Check shared-port routing, dropped packets, recovery after
  disconnect and gesture timing against recorded output.

The cloud exercises short bounded jobs. It does not establish real-time
latency, long-session stability, full native double-precision application
behavior or the performance of external drives. Publication is atomic per
file. A process crash or loss of the drive during replacement can interrupt
the set. A failed rollback reports the backup path for manual recovery.
