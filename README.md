# Cecilia 5 — The Audio Processing Toolbox

<p align="center">
  <img src="doc-en/source/images/Cecilia_splash.png" alt="Cecilia 5 Splash" />
</p>

Cecilia is an advanced audio signal processing environment built on Python, wxPython, and the [pyo](https://github.com/belangeo/pyo) DSP engine. It offers an intuitive graphical interface (automation grapher, logarithmic sliders, toggles, popup menus) for synthesis, spectral processing, and audio manipulation.

Cecilia comes with a rich library of original built-in modules for pitch shifting, filtering, time stretching, dynamics processing, resonators, and sound synthesis.

---

## What's New in This Local Build

This build includes upstream 5.5.1 session-path fixes and desktop registration,
along with new synthesis, polyphony, spectral processing and offline-render features.

- **File → Modules → Mosaique** groups 20 corpus-compatible modules. Load or
  build a corpus to scan waveforms, morph wavetables, resynthesize partials
  and noise, or feed matched slices into spectral processors. The category
  contains 18 dedicated `Mosaique…` variants alongside MosaiqueConcat and
  MosaiqueUltimateGrainer. Modules with **Match Source** support live Max
  queries and local XYZ matching with independent axis warps.
  [Corpus module guide and sources](integrations/mosaique/README.md#use-slices-as-waveforms-and-spectral-input)

- The library has 109 built-in modules. **StringResonator**, **MaterialResonator**
  and **ScannedBody** are under **File → Modules → Resonators & Verbs**. Their
  four-band counterparts are under **Multiband**.
  [Physical-modeling effects and sources](whatsnew.md#physical-modeling-effects-and-multichannel-synthesis--december-3-2026)

- Open **File → Modules → Synthesis**
  for **PluckedString**, **PartialMorph**, **ChaosSynth**, **ScannedSynth**,
  **SpectralPad**, and **SinusoidalNoiseResynth**.
  SpectralPad reads user wavetables at both morph endpoints. SpectralPad and
  ChaosSynth can distribute and rotate their output across channels.
  SinusoidalNoiseResynth has separate **Sine Level** and **Noise Level** faders
  and a live **Sine Tones** count.
  [Synthesis controls and sources](whatsnew.md#updated-synthesis-controls)
  [December 1 changes](whatsnew.md#synthesis-polyphony-and-fft-windows--december-1-2026)

- **WavetableMorph** and **UltimateWavetable** read custom carrier files from
  **Wavetable A** and **Wavetable B**. Set the frame size to the samples per
  cycle or select **Single Cycle**. In UltimateWavetable, load **Pitch Mod
  Table** or **Amp Mod Table** and choose **Wavetable File** in the corresponding
  wave menu to modulate the carrier. Each modulator has its own position control.
  [UltimateWavetable module](Resources/modules/Synthesis/UltimateWavetable.c5)

- Choose **18 - Hasegawa** in **Polyphony Chords** to tune voices to a shared
  virtual fundamental. **Low Harmonic**, **High Harmonic**, **Series Anchor**
  and **Variation** define a repeatable voicing for playback and rendering.
  [Polyphony controls](doc-en/source/src/api/Interface/cpoly.rst)

- **16,384**, **32,768** and **65,536** samples are available in all 13 spectral
  modules, the Spectrum display, Convolution Reverb, wavetable frame-size
  menus and HardSync's **Waveform Size** menu.

- **Spectral audio fixes**: BinWarper and SpectralWarper now complete analysis
  before the performance clock, automation and fades start. All 13 spectral
  modules have recorded-input live/offline checks. See the
  [audio findings](tests/reports/spectral_audio_findings.md); test WAVs are
  deleted automatically after each run.

- **Worker RAM scheduling**: Shared pool-wide RSS monitoring, memory reservations
  for each queue entry, precision-aware table estimates and compact fixed-delay
  buffers in MultiBandDelay. See the [memory findings](tests/reports/worker_memory_optimization.md)
  for the high-channel/high-rate checks and limits that remain.

- **Offline Render Studio**: A dedicated non-modal render studio (`Ctrl+Shift+R` / `Cmd+Shift+R` or via the Control Panel `[Offline Render]` button) featuring:
  - **Single Bounce**: Offline timeline bouncing with input sound duration matching.
  - **Batch Presets**: Batch-render all or selected module presets.
  - **Batch Sound Folder**: Process whole folders of audio files through your current processing chain.
  - **Render Queue**: Capture parameter snapshots and render variations sequentially or in parallel.
- **Multithreading Acceleration Engine**:
  - Headless multiprocessing pool for offline rendering; throughput depends on the module, strategy and hardware.
  - 4 acceleration strategies: **Auto**, **Single-Pass**, **Parallel Branches**, and **Time Chunks** (with full-history replay and overlap crossfade curves).
  - [Adaptive Auto rendering](OFFLINE_RENDER.md#how-auto-handles-long-bounces) can reuse one recording for all crossfades on large multichannel bounces and sessions with expensive setup.
  - Worker lanes show setup, rendering and export operations as they happen, with estimated time remaining and live meters during the render.
    [Render monitor](OFFLINE_RENDER.md#render-monitor)
  - Block-based export/normalization and RAM-aware worker limits, with an explicit UI note when memory reduces concurrency.
- **Per-Module Output Soundfiles ("Stems")**:
  - Export individual audio tracks for every module in your signal chain during offline bounces.
  - Visual **`[STEM]`** badges in the routing graph and context menu toggles (`Output to disk (offline stem)`).
  - Master Mix toggle to output full mixes, stems only, or both.
- **VU Meter & Stability Improvements**:
  - Hardened VU meter routines against logarithmic math domain errors on zero/negative amplitude values.
  - Enhanced peak hold and clipping badge rendering.

For complete release details, see [whatsnew.md](whatsnew.md) and the [Offline Render Guide](OFFLINE_RENDER.md).

---

## Audio Routing & Chain Sessions

Combine multiple modules in one session:
- Connect modules in series or parallel, split signals between effects, and mix independent branches at the Output node.
- Multiple independent sound-file, microphone, and synthesis sources share the same transport and timeline.
- Save and reload sessions as `.c5chain` files with full session-wide undo/redo history.

---

## Installation

### Requirements
- **Python**: 3.11 or higher
- **Dependencies**: `pyo`, `wxPython`, `numpy`

### Install with pip
```sh
pip install cecilia
cecilia
```

After installation, run `cecilia-register-desktop` from the same Python
environment to add an application-menu entry, Windows Start menu shortcut, or
macOS launcher in `~/Applications/Cecilia5.app`. The environment must remain
installed for the launcher to work.

### Run from Source
1. Clone or download the repository:
   ```sh
   git clone https://github.com/belangeo/cecilia5.git
   cd cecilia5
   ```
2. Install dependencies:
   ```sh
   python3 -m pip install --user pyo wxPython numpy
   ```
3. Launch the application:
   ```sh
   python3 Cecilia5.py
   ```

To use desktop registration with this customized source build, install it in
your active Python environment with `python3 -m pip install -e . --no-deps`,
then run `cecilia-register-desktop` from that environment.

---

## Testing

```sh
# Run session model & unit tests
python3 -m unittest discover -s tests -v

# Run full discovery with synthesis and spectral DSP checks
CECILIA_DSP_TESTS=1 python3 -m unittest discover -s tests -v

# Test the six new modules through offline rendering and the live graph
CECILIA_DSP_TESTS=1 python3 -m unittest discover -s tests -p test_new_synthesis_audio.py -v

# Test physical processors, wavetable import, and multichannel synthesis
CECILIA_DSP_TESTS=1 python3 -m unittest discover -s tests -p test_physical_and_spatial_audio.py -v

# Run offline multithread engine test suite
python3 tests/test_offline_engine.py

# Run sample-level correctness tests
CECILIA_DSP_TESTS=1 python3 -m unittest discover -s tests -p test_offline_correctness.py -v

# Audit all shipped modules (includes audible spectral diagnostics)
cecillia/bin/python tests/check_all_modules.py

# Run focused replay regressions
CECILIA_DSP_TESTS=1 python3 -m unittest discover -s tests -p test_offline_replay_regressions.py -v

# Test the all-module layout/codec matrix
cecillia/bin/python tests/check_multichannel_formats.py --report-prefix multichannel_formats_final

# Run full studio GUI & stem export integration test suite
CECILIA_GUI_TESTS=1 python3 tests/test_offline_ui.py
```

The December 4 native DSP suite finished with **209 passed and 69 skipped**.
[Mosaïque verification](tests/README.md#mosaïque-corpus-and-bridge-tests)

The physical processors passed single-pass rendering, chunk replay, timed
edits, and serial routing tests. SpectralPad and ChaosSynth passed mono and
64-channel render comparisons on pyo's manual backend.
[Physical and multichannel test results](tests/README.md#physical-modeling-and-multichannel-tests--december-3-2026)

The recorded 69-module format audit passed **552/552 cases**, with **10 audible
diagnostics** for silent init cases and **300 repeated pitch-module renders**.
Integer exports saturate safely, float scratch paths avoid FLAC container conflicts,
and harmonizer windows avoid the reproduced unison boundary instability.
See the [format findings](tests/reports/multichannel_findings.md),
[final matrix](tests/reports/multichannel_formats_final.md), and
[earlier routing results](tests/reports/offline_modules.md).

The recorded 69-module large-file audit used 1 MiB, 64 MiB, 1 GiB and 1.125 GiB fixtures.
The [memory audit](tests/reports/offline_memory_findings.md) distinguishes completed file checks, silent output, time limits and memory limits; it measures native worker RSS directly.

For commands and scope, see [tests/README.md](tests/README.md). Exact chunks replay
signal history; branch workers reconstruct full graph context and apply master
processing once. Both cost additional CPU and temporary storage, so a single-job
speedup is not guaranteed. Offline seed zero resolves to the replay job seed;
live playback and explicit nonzero module seeds retain their existing behavior.

---

## Documentation

- **Offline Render & Stems Guide**: [OFFLINE_RENDER.md](OFFLINE_RENDER.md)
- **Changelog & Release Notes**: [whatsnew.md](whatsnew.md)
- **Online User Documentation**: [https://belangeo.github.io/cecilia5/](https://belangeo.github.io/cecilia5/)

