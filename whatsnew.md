# Changes #

## Adaptive rendering and Mosaïque preparation — December 14, 2026

Offline Render Studio can now reuse a single recording for all time windows
in Auto mode. This avoids repeated processing of long prefixes while keeping
the crossfades and the mix order of independent branches. The strategy hint
explains how the selected mode handles the timeline.
[Auto rendering](OFFLINE_RENDER.md#how-auto-handles-long-bounces)

Mosaïque wavetable banks prepare equal-length cycles together. Live matching
uses one index for all eight XYZ warp settings, and occasional offline
lookups skip the index build.
[Mosaïque controls](integrations/mosaique/README.md#warp-the-timbre-space) ·
[Measurements and checks](tests/README.md#adaptive-rendering-and-mosaique-preparation)

## Parallel preparation and export — December 10, 2026

Mosaïque runs independent corpus analysis and XYZ rank sorts in parallel.
Rank conversion uses scratch space for one axis at a time. Wavetable and corpus
decoders can prepare independent files or pages concurrently, and Resynthesis
can run FFT and residual calculations alongside ordered track assignment.

Offline Render Studio uses the configured worker and RAM budgets for input
preparation, file encoding, peak scans, and normalization. The master and
independent module stems can stitch concurrently after a chunked render.
Cancelling before staged outputs are published preserves the previous files.
[Render behavior](OFFLINE_RENDER.md#parallel-preparation-and-export) ·
[Measurements and sample comparisons](tests/README.md#bit-exact-parallel-processing)

## Bit-exact CPU optimizations — December 9, 2026

Fully dry SpectralDelay bounces use the original alignment delay and envelope.
The two SpectralPad modules bypass rotation for fixed zero settings in offline
renders. Mosaïque prepares axis ranks before live matching and reuses Concat
matches at unchanged XYZ settings. Offline workers schedule only the routing
signals used by their outputs and downstream modules.
[Measurements and verification](tests/README.md#bit-exact-cpu-regressions)

## Wide audio inputs and batch render memory — December 8, 2026

Shipped read-only file-table modules share mono samples across output channels.
Convolve loads its two source excerpts, and ConvolutionReverb loads impulse
responses directly through its convolution engine. Folder renders share
automation across jobs, and session capture normalizes widget state in one
traversal. [Memory measurements and verification](tests/README.md#wide-audio-and-session-memory)

## Mosaïque and offline render memory — December 8, 2026

Mosaïque limits conversion buffers when packing wide audio banks and builds
corpus wavetables in pages. Corpus analysis stores descriptors in a single
numeric buffer, and XYZ matching searches in blocks. The offline coordinator
shares settings and automation snapshots among chunks or branches of the same
job. [Measurements and test coverage](tests/README.md#corpus-memory-regressions)

## Mosaïque corpus inputs for synthesis and spectral processing — December 7, 2026

The **Mosaique** category contains MosaiqueConcat, MosaiqueUltimateGrainer,
and 18 separate `Mosaique…` variants. MosaiqueWaveScanSynth scans within matched
slices. MosaiqueWavetableMorph and MosaiqueUltimateWavetable morph between
slice-derived cycles. Spectral variants accept selected slices as FFT input.
MosaiqueSpectralPad and MosaiqueSinusoidalNoiseResynth build timbres or tracks
from a matched slice. The stock modules are in **Synthesis** and **Spectral**.
Sessions saved with the earlier **Mosaique** paths open the corresponding variants.
[Corpus module guide and sources](integrations/mosaique/README.md#use-slices-as-waveforms-and-spectral-input) · [Offline rendering](OFFLINE_RENDER.md#mosaique-corpus-inputs)

## Offline render visibility across modules — December 7, 2026

Worker lanes identify sample loading, FFT setup and analysis, wavetable
construction, corpus loading, and filter and effect setup. Later chunks show
when they replay earlier audio. The monitor also shows progress through
stitching, branch mixing, file encoding, and normalization.
[Render monitor](OFFLINE_RENDER.md#render-monitor)

## Offline render preparation — December 7, 2026

The Render Monitor shows input checks and worker preparation before audio
rendering. **MosaiqueUltimateGrainer** reports corpus indexing, packing
progress, and grain table loading for each worker. The elapsed clock keeps
running during setup.
[Render monitor](OFFLINE_RENDER.md#render-monitor)

## Mosaïque axis warping — December 7, 2026

**Warp X**, **Warp Y**, and **Warp Z** independently space slices along the
corresponding axis in **MosaiqueConcat** and **MosaiqueUltimateGrainer**. The
toggles apply at the next match during playback and are saved for offline
renders. Cecilia pauses Live Max queries while any axis is warped.
[Warp controls and sources](integrations/mosaique/README.md#warp-the-timbre-space)

## Native Mosaïque corpus builder — December 4, 2026

**Build…** beside **Corpus JSON** now creates a corpus in **MosaiqueConcat**
and **MosaiqueUltimateGrainer**. Choose audio files or a folder, then use whole
files, fixed-length slices, or onset slicing. Cecilia analyzes the slices and
loads the saved XYZ map. The same corpus works in both modules for live
playback and offline renders. The JSON refers back to the original recordings.
[Corpus builder workflow and analysis sources](integrations/mosaique/README.md#build-a-corpus-in-cecilia)

## Mosaïque Ultimate Grainer — December 4, 2026

**MosaiqueUltimateGrainer** turns the slices selected by Mosaïque into granular
clouds. **Match Rate** sets how often to choose a slice. **Density per Sec**
controls the grains independently. Cycle through nearby matches, choose them
randomly, or freeze the current match with **Hold Slice**. The native
`Particle2` engine applies Ultimate Grainer's grain envelope, pitch, filter,
randomization, and polyphony controls. Each grain finishes within its own
slice as the corpus selection moves. The existing bridge supplies live Max
matches, and offline renders use the saved export.
[Module](Resources/modules/Mosaique/MosaiqueUltimateGrainer.c5)
[Ultimate Grainer](Resources/modules/Time/UltimateGrainer.c5)
[pyo Particle2](https://belangeo.github.io/pyo/api/classes/tableprocess.html#pyo.Particle2)
[Mosaïque setup and sources](integrations/mosaique/README.md)

## Mosaïque concatenative synthesis — December 4, 2026

**MosaiqueConcat** plays slices from an exported Mosaïque corpus. Automate XYZ
position, neighbor count, slice rate, duration, transposition, and edge fades.
A companion Max patch can look up live matches using the Server's shared
`Corpus3D` dataset. Cecilia plays the source audio, and offline renders match
against the saved export using the same controls.
[Module](Resources/modules/Mosaique/MosaiqueConcat.c5)
[Bridge setup and sources](integrations/mosaique/README.md)

## Physical-modeling effects and multichannel synthesis — December 3, 2026

### Updated synthesis controls

- **SinusoidalNoiseResynth** has independent **Sine Level** and **Noise Level**
  faders. **Sine Tones** selects the strongest 0–32 tracks per polyphonic
  voice during playback. **Analysis Tracks** prepares up to 8, 16, or 32
  trajectories at startup. The noise layer keeps its own scan and level settings.
  [Module](Resources/modules/Synthesis/SinusoidalNoiseResynth.c5)
  [Serra and Smith, Spectral Modeling Synthesis, 1990](https://doi.org/10.2307/3680788)
- **SpectralPad** accepts a custom **Wavetable A** and **Wavetable B**. Set
  the corresponding **Timbre** to **Wavetable File**. Choose **Single Cycle**
  to analyze the whole selection, or set **Frame Size** to the samples per
  cycle and use the file offset to pick its starting point. The module reads
  the first channel, uses the harmonic magnitudes to build new PADsynth
  tables at startup, and applies the endpoint's **Bandwidth**. **Morph**
  blends the two generated sounds during playback.
  [Module](Resources/modules/Synthesis/SpectralPad.c5)
  [Nașca, “PADsynth” Sound Synthesis Algorithm, 2011](https://www.cs.ubbcluj.ro/~studia-i/contents/2011-1/04-Nasca.pdf)
- **SpectralPad** and **ChaosSynth** share **Channel Layout**, **Channel Width**,
  **Rotation**, and **Orbit Rate** controls. **Distributed** gives each extra pad
  output a phase offset and gives each chaos output pair its own attractor.
  **Channel Variation** sets how far the attractor speeds separate. **Stereo
  Pairs** repeats the stereo image. Width at 0 shares the same signal across
  all outputs. Positive rotation moves toward higher channel numbers and wraps
  to channel 1. A rate of 0 holds the rotation.
  [ChaosSynth](Resources/modules/Synthesis/ChaosSynth.c5)
  [pyo attractor generators](https://belangeo.github.io/pyo/api/classes/generators.html#lorenz)
  [pyo Selector](https://belangeo.github.io/pyo/api/classes/pan.html#selector)

### Physical-modeling effects

Open the full-band effects under **File → Modules → Resonators & Verbs**, or
open their four-band counterparts under **Multiband**. Each effect accepts a
recording in its sampler or an upstream connection in the routing graph. Each
channel excites its own model. The additions bring the library to 89 modules.

- **StringResonator** drives the PluckedString waveguides with incoming audio.
  **Frequency**, **Pick Position**, **Brightness**, **Damping Time**,
  **Stiffness**, and **Sympathetic** tune the string and its octave response.
  [StringResonator](Resources/modules/Resonators%26Verbs/StringResonator.c5)
  [MultiBandStringResonator](Resources/modules/Multiband/MultiBandStringResonator.c5)
  [Jaffe and Smith, Extensions of the Karplus–Strong Plucked-String Algorithm, 1983](https://doi.org/10.2307/3680063)
- **MaterialResonator** drives the five modes of the ModalMorph materials.
  **Material Morph** changes frequencies, levels, and decay times as the
  modes ring. **Input Texture** blends direct, brushed high-pass, and soft
  low-pass excitation.
  [MaterialResonator](Resources/modules/Resonators%26Verbs/MaterialResonator.c5)
  [MultiBandMaterialResonator](Resources/modules/Multiband/MultiBandMaterialResonator.c5)
  [Smith, State Space to Modal Synthesis](https://orbitalfortress.net/ccrma.stanford.edu/~jos/pasp/State_Space_Modal_Synthesis.html)
- **ScannedBody** drives the 12 lowest nonuniform modes of the 64-mass
  ScannedSynth ring. **Frequency** tunes the lowest mode. **Pickup Position**
  and **Pickup Rate** determine where the ring is heard. **Stiffness**,
  **Damping**, and **Excitation** set the physical response.
  [ScannedBody](Resources/modules/Resonators%26Verbs/ScannedBody.c5)
  [MultiBandScannedBody](Resources/modules/Multiband/MultiBandScannedBody.c5)
  [Boulanger, Smaragdis and ffitch, Scanned Synthesis, 2000](https://www.mit.edu/~paris/pubs/smaragdis-icmc00.pdf)

Each four-band effect uses three fourth-order Linkwitz–Riley crossovers.
The low, low-mid, high-mid, and high bands have independent **Frequency**
and **Mix** faders. The main **Dry / Wet** blends the original input and the
combined bands. The physical controls apply across all four models.
[Linkwitz, Active Crossover Networks, 1976](https://aes.org/publications/elibrary/elibrary-page/?id=2649)
[pyo FourBand](https://belangeo.github.io/pyo/api/classes/filters.html#fourband)

The native DSP suite finished with **203 passed and 68 skipped**. The new
tests exercise each effect in single-pass, chunked, and live processing.
[Offline and real-time verification](tests/README.md#physical-modeling-and-multichannel-tests--december-3-2026)

## Six synthesis modules — December 3, 2026

Open the modules under **File → Modules → Synthesis** or the routing graph's
**Add Module** menu. These additions brought the library to 83 built-in modules.

- **PluckedString** excites a tuned delay line with a shaped noise burst.
  Move **Pick Position** toward the middle of the string to suppress even
  harmonics. **Damping Time** controls the ring, **Stiffness** blends in an
  all-pass waveguide, and **Sympathetic** adds an octave string excited by
  the main string. [Module](Resources/modules/Synthesis/PluckedString.c5)
  [Karplus and Strong, 1983](https://doi.org/10.2307/3680062)
  [pyo Waveguide and AllpassWG](https://belangeo.github.io/pyo/api/classes/effects.html#waveguide)
- **SpectralPad** builds two stereo PADsynth tables using Gaussian bands
  around the partials and seeded random phase per bin. Choose **Warm Strings**,
  **Hollow Choir**, **Glass** or **Air** and a bandwidth in cents for each
  endpoint. **Morph** and **Stereo Width** are live controls. The table size
  runs from 4,096 to 65,536 samples in powers of two.
  [Module](Resources/modules/Synthesis/SpectralPad.c5)
  [Nașca, “PADsynth” Sound Synthesis Algorithm, 2011](https://www.cs.ubbcluj.ro/~studia-i/contents/2011-1/04-Nasca.pdf)
- **PartialMorph** morphs frequency ratios, levels and decay times in a
  phase-continuous additive oscillator bank. **Partials A** and **Partials B**
  each take up to 16 triplets of ratio, level from 0 to 1, and decay in seconds.
  For example, `1, 0.9, 0.3, 2.71, 0.5, 1.2` defines two partials. **Sustain**
  blends the decaying envelopes with a steady tone. Choose **18 - Hasegawa**
  to tune the voices to a shared virtual fundamental.
  [Module](Resources/modules/Synthesis/PartialMorph.c5)
  [Csound GEN09 partial ratios and strengths](https://csound.com/manual/scoregens/gen09/)
  [Hasegawa tuning sources](#tuning-sources)
- **ChaosSynth** uses the X and Y trajectories of Lorenz, Rössler or Chen–Lee
  as audio and crossfades between attractors during playback. **Speed** and
  **Chaos** shape the trajectory. **Drive**, **Cutoff** and **Stereo Width**
  shape its output. [Module](Resources/modules/Synthesis/ChaosSynth.c5)
  [pyo Lorenz](https://belangeo.github.io/pyo/api/classes/generators.html#lorenz)
  [pyo Rössler](https://belangeo.github.io/pyo/api/classes/generators.html#rossler)
  [pyo Chen–Lee](https://belangeo.github.io/pyo/api/classes/generators.html#chenlee)
- **ScannedSynth** prepares the motion of 64 masses joined by springs. The
  **Stiffness**, **Damping** and **Excitation** menus select the model on Play.
  **Scan Frequency** sets the pitch. **Motion Rate** sets how fast the waveform
  evolves, and a rate of zero holds the shape for scrubbing with **Motion
  Position**. [Module](Resources/modules/Synthesis/ScannedSynth.c5)
  [Boulanger, Smaragdis and ffitch, 2000](https://www.mit.edu/~paris/pubs/smaragdis-icmc00.pdf)
- **SinusoidalNoiseResynth** analyzes a recording into tracked sinusoidal
  peaks and 13 bands of residual noise. Load **Recording**, set its file
  offset, and choose an **Analysis Length** from 2 to 60 seconds. At startup
  Cecilia analyzes a mono mixdown at the source sample rate across up to
  2,048 frames. **FFT Size** runs from 16 to 65,536 samples in powers of two.
  **Partial Rate** and **Noise Rate** can loop in either direction or hold at
  zero. Each layer has an independent position and level, and **Partial Pitch**
  transposes the sine bank. [Module](Resources/modules/Synthesis/SinusoidalNoiseResynth.c5)
  [Serra and Smith, Spectral Modeling Synthesis, 1990](https://doi.org/10.2307/3680788)

Resynthesis uses a required file input. Module authors can specify
`cfilein(file_only=True)` for modules that prepare sound from a recording on
disk. [File input API](Resources/API_interface.py#L231)

Every module was tested with single-pass rendering, chunk replay and live
processing. The tests also check scheduled slider edits and the live attractor
menu. Headless discovery finished with **197 passed and 68 skipped**.
[December 3 verification](tests/README.md#december-3-2026-test-results)

## Synthesis, polyphony and FFT windows — December 1, 2026

### Synthesis modules

Open these eight modules under **File → Modules → Synthesis** or the routing
graph's **Add Module** menu.

- **SubtractiveSynth** blends a band-limited saw with a variable-width pulse
  and adds an octave-down sine. A resonant low-pass filter shapes the mix.
  [SubtractiveSynth](Resources/modules/Synthesis/SubtractiveSynth.c5)
- **FormantSynth** uses four phase-aligned formants. **Vowel Morph** sweeps
  through A, E, I, O and U, with independent formant shift and bandwidth controls.
  [FormantSynth](Resources/modules/Synthesis/FormantSynth.c5)
- **HardSync** resets a slave oscillator from a master oscillator at four-times
  oversampling. Its ten waveforms are sine, triangle, saw, reverse saw, square,
  25% pulse, 12.5% pulse, half-wave sine, folded sine and staircase.
  [HardSync](Resources/modules/Synthesis/HardSync.c5)
- **WaveTerrain** follows a two-dimensional oscillator orbit across a Ridges,
  Crosshatch or Ripples surface. Set **Orbit Ratio** and the two radii to shape
  the path. [WaveTerrain](Resources/modules/Synthesis/WaveTerrain.c5)
- **ModalPercussion** strikes a bank of five resonators per voice using Wood,
  Metal or Bell profiles. **Strike Hardness**, **Decay** and **Inharmonicity**
  shape the response. [ModalPercussion](Resources/modules/Synthesis/ModalPercussion.c5)
- **ModalMorph** interpolates resonator frequencies, levels and decay times
  continuously between Wood, Metal, Bell, Ceramic, Glass and Membrane. Choose
  **Material A** and **Material B**, then automate **Material Morph** from 0 to 1.
  **Texture Morph** independently blends mallet (0), brush (1) and rub (2)
  excitation. [ModalMorph](Resources/modules/Synthesis/ModalMorph.c5)
- **WavetableMorph** scans a factory bank of sine, triangle, square and saw
  waveforms or interpolates between frames from up to two audio files.
  [WavetableMorph](Resources/modules/Synthesis/WavetableMorph.c5)
- **UltimateWavetable** uses Ultimate Grainer-style envelopes, per-voice
  jitter, pitch and filter ratio lists, a resonant filter with LFO and
  wet/dry mix, level balancing and spatial panning. The oversampled carrier
  can combine FM, Cross FM, phase modulation, hard sync or phase feedback
  with AM, ring modulation or either sideband. **Cycle Mode** adds pulse-width
  shaping or a graph-defined pulsar window. The feedback and Cross FM return
  paths use a one-block delay. [UltimateWavetable](Resources/modules/Synthesis/UltimateWavetable.c5)

### Custom wavetables

Both wavetable modules have **Wavetable A** and **Wavetable B** carrier slots.
**Auto** scans the loaded banks from A to B and uses the factory bank when
the slots are empty. **Built-in**, **A Only** and **B Only** select the bank
explicitly. Set each **Frame Size** to the samples per cycle or choose
**Single Cycle** to use the file as one waveform. Import reads the first
channel and samples large banks across their length at up to 512 frames per
file.

In UltimateWavetable, set **Pitch Wave** or **Amplitude Wave** to
**Wavetable File** to read **Pitch Mod Table** or **Amp Mod Table**. The
pitch file works with FM, Cross FM and Phase Mod. The amplitude file works
with AM, Ring Mod, Upper Sideband and Lower Sideband. Set each modulator's
frame size and automate **Pitch Mod Position** and **Amp Mod Position**
independently. An empty modulator slot uses the carrier bank. Choose
**Wavetable** to read that bank at **Mod Wave Position**, or **Drawn** to
read the **Modulator Wave** graph. **Amp Rate Source** selects a rate in Hz or
a ratio of the carrier pitch. The **Modulation Depth** graph scales both
modulation stages across the timeline. File and oscillator choices apply on
**Play** or at the start of a render.

Module authors can declare `cfilein(optional=True)` for assets that can be
left empty and use `getFileinSource(name)` to retrieve a path and starting
offset in seconds. [Module interface API](Resources/API_interface.py)

### Hasegawa polyphony

Choose **18 - Hasegawa** under **Polyphony Chords** and set **Polyphony Voices**
above one. The base voice keeps its pitch as the **Series Anchor**. The
other voices use the ratio of their harmonic rank to the anchor rank. Rank
17 over anchor 13 gives a ratio of 17/13 over the base voice. **Low Harmonic**
and **High Harmonic** set the draw range within ranks 1 through 34 and
default to 13 and 34. **Series Anchor** can be a fixed rank or **Random**
from the draw range. Cecilia uses **Variation** as a seed from 1 through 32
to reproduce its rank selection when playback or rendering starts.
[Cecilia implementation](Resources/Polyphony.py#L16)
[Polyphony API](doc-en/source/src/api/Interface/cpoly.rst)

#### Tuning sources

- Robert Hasegawa describes just intervals as ratios between partials of an
  overtone series, including 13:17. See pp. 264 and 267–268 of “Tone
  Representation and Just Intervals in Contemporary Music,” *Contemporary
  Music Review* 25(3), 263–281 (2006).
  [Author's PDF](https://hasegawa.research.mcgill.ca/pdf/Hasegawa-Tone_Representation_2006.pdf#page=5)
  [DOI 10.1080/07494460600726529](https://doi.org/10.1080/07494460600726529)
- Hasegawa explains how just ratios imply a fundamental and describes an
  integer cutoff of 33 in his analytical search. See pp. 356–357 of “Gérard
  Grisey and the ‘Nature’ of Harmony,” *Music Analysis* 28(2–3), 349–371
  (2009). [Author's PDF](https://hasegawa.research.mcgill.ca/pdf/Hasegawa-Grisey_and_the_Nature_of_Harmony_2009.pdf#page=9)
  [DOI 10.1111/j.1468-2249.2011.00294.x](https://doi.org/10.1111/j.1468-2249.2011.00294.x)
- Edu Meneses's *Hasegawa* harmonizer is the source for the fixed or random
  anchor, the voice ratio `rank / anchor`, and the 1–34 menu range with
  defaults of 13–34. [Rank selection and ratio](https://github.com/edumeneses/Hasegawa/blob/main/Hasegawa/Hasegawa.cpp#L178-L221)
  [Rank limit](https://github.com/edumeneses/Hasegawa/blob/main/Hasegawa/Hasegawa.hpp#L28)
  [Range defaults and anchor controls](https://github.com/edumeneses/Hasegawa/blob/main/Hasegawa/Hasegawa.hpp#L158-L179)

### FFT sizes and rendering

- Added 16,384, 32,768 and 65,536 samples to the **FFT Size** menus of all
  13 spectral modules and the Spectrum display. Spectral dry-delay buffers
  accommodate the larger windows. BinModulator scales per-bin spread above
  8,192 samples. The Spectrum display retains the strongest bin per screen
  column so narrow peaks remain visible.
- Added an **FFT Size** control to ConvolutionReverb. It applies when
  processing starts and uses a window of at least twice the audio buffer
  size. [ConvolutionReverb](Resources/modules/Resonators%26Verbs/ConvolutionReverb.c5)
- Wavetable carrier and modulator frame sizes extend to 65,536 samples in
  powers of two. HardSync's **Waveform Size** controls generated waveform
  resolution up to 65,536 samples.
- BinWarper and SpectralWarper reserve at least one analysis frame for short
  inputs. SpectralDelay reserves at least one delay frame at the largest
  window and lowest overlap. [Offline render guide](OFFLINE_RENDER.md#spectral-analysis-and-silence)

### Verification

- The native DSP run covered the new synthesis controls, Hasegawa tuning and
  65,536-sample offline and manual real-time renders for all 13 spectral
  modules and ConvolutionReverb. Headless discovery finished with **191
  passed and 68 skipped**. The desktop FFT check passed with linear and
  logarithmic spectrum zoom. [Test results](tests/README.md#december-1-2026-test-results)
- The desktop tests now load the active checkout. The macOS GUI failures
  were also present on the pre-FFT baseline. A Windows-hosted popup
  regression workflow records native test results and source hashes in
  a JSON artifact and the Actions run summary. [Windows popup workflow](.github/workflows/windows-popup.yml)

## Spectral analysis and audible audio-file verification — November 10, 2026

- Fix silent BinWarper/SpectralWarper output when input analysis outlasts a
  shorter performance. Hold controls during preparation, then start the live
  timer, automation and fades on the performance timeline.
- Restart file samplers after analysis, sequence chained buffers, align fades
  across capture paths, and keep exported taps free of the analysis prefix.
- Verify all 13 spectral modules with recorded primary/secondary inputs in
  live and offline DSP paths, chunks, WAV24 exports and high-rate/multichannel
  layouts. Preserve the unchanged default gate behavior. Generate all test audio
  in temporary folders and remove it after success or failure; retain JSON
  measurements and hashes. Functional checks generate their own references.
- See [spectral audio findings](tests/reports/spectral_audio_findings.md) and
  [test audio cleanup](tests/reports/spectral_audio/README.md).

## Offline worker memory optimization — November 10, 2026

- Share the render RAM budget across native workers instead of applying a rigid
  equal-size RSS limit to each process. Retain aggregate resident-memory checks
  and cancellation/output cleanup.
- Reserve memory for each independent queue entry, allowing small jobs to run
  together even when the queue also contains a large job.
- Estimate normal pyo tables at float32 precision, retain pyo64 and conservative
  spectral/IR allowances, and include rate-dependent native delay banks.
- Use compact MultiBandDelay buffers for fixed offline controls; retain full
  capacity for automation and live playback. DSP settings and defaults remain
  unchanged.
- Show the shared GiB allowance in render progress. Validation and remaining
  limits are recorded in [the worker-memory findings](tests/reports/worker_memory_optimization.md).

## Version 5.5.1 ##

- Added the `cecilia-register-desktop` command to create an application-menu
  entry on Linux, a Start menu shortcut on Windows, and an app launcher on macOS.

- Fixed paths in `.c5chain` session files. Built-in modules now load from the
  current Cecilia installation, and sound-file paths are saved as absolute paths.
  Existing sessions with legacy paths still load.

## Offline renderer memory fixes and gigabyte audit

- Stream normalization, re-encoding, peak scans, chunk stitching and branch mixing in bounded blocks; stream mixed branches through the native master graph.
- Budget workers from decoded inputs, mono replication, spectral histories and convolution IR buffers. Monitor actual worker RSS on macOS/Linux, report memory errors, and clean incomplete outputs/atomic encoder files.
- Conservative estimates above the RAM budget now trigger a single monitored attempt on supported systems; the actual RSS cap remains enforced. Without RAM telemetry, preflight rejection remains. Auto mode avoids chunk replay with only one worker.
- Show the RAM worker allowance in render progress when it limits concurrency. A lone single-pass job retains the whole render budget.
- Guard reproduced native circular-read NaNs in MultiBandDelay and DetunedResonators. Fix DetunedResonators voice activation for non-stereo outputs.
- Measure native worker RSS for every shipped module at 1 MiB, 64 MiB, 1 GiB and 1.125 GiB, with separate large auxiliary-input and longer-budget probes. Earlier sub-140-MB figures measured only the coordinator and did not establish worker memory use.
- The [current findings](tests/reports/offline_memory_findings.md) and [size matrix](tests/reports/offline_memory.md) expose silent cases, timeouts and memory stops. Spectral short-output probes are not claimed as audible DSP passes.

The reported MultiBandDelay workload was reproduced with synthetic audio: a 6:42, 48 kHz, 50-channel source to a 60-second, 96 kHz, 50-channel output. It passed in 101.42 seconds with 5.41 GiB peak worker RSS, correct channel frequencies and finite samples. [Reproduction details](tests/reports/multiband_delay_50ch_48k_96k.md).

## Recorded 69-module offline-render verification

The retest passed all 69 cases, including 65 with the original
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

The follow-up fixed the previously reproduced 65 failures and retained the
four silent init cases with separate audible diagnostics. The failing baseline
is preserved alongside the [final findings](tests/reports/offline_findings.md)
and [per-module results](tests/reports/offline_modules.md).

- Branch workers preserve full graph construction order and record raw output
  before the server gain ramp. The mixed master uses the same pyo gain, fade and
  plugin path as the serial graph, applied once.
- Offline replay seeds Python and numpy randomness. Module requests for pyo seed
  zero use the job seed (currently 1); explicit nonzero seeds and live playback
  behavior are retained.
- Each job creates fresh DSP server state inside the persistent worker process,
  preventing retained startup gain-ramp state from shifting the first samples.
- Raw branch intermediates retain the buffer-rounded warmup prefix for master
  replay. Exported module/branch stems discard that prefix. Intermediates are
  float WAV regardless of the public stem format, avoiding premature quantization.
- Scratch recordings live in manager-owned temporary directories so cancellation
  removes raw intermediates and dummy recordings as well as public partial files.
- Worker activity lifecycle hooks (`on_worker_start` / `on_worker_end`) ensure worker lanes
  (`T1..Tn`) immediately reflect active state upon task dispatch (single, chunks,
  branches, mix, and stitch phases) before the first pyo DSP buffer callback arrives.
- An asynchronous coordinator heartbeat (80 ms) continuously drives the `Elapsed` timer
  and progress events, eliminating frozen `00:00.0` indicators during heavy graph
  and granular buffer initialization.
- Worker pool shutdown waits for running tasks upon coordinator exit and suppresses
  post-completion progress events, ensuring clean cancellation and status reporting.
- Channel parallelism semantics documented: pyo Server processes all audio channels
  ($1 \le C \le 64$) within a single process graph; multithreaded acceleration
  saturates CPU worker threads via parallel batch jobs, disjoint graph branches,
  overlapping time chunks, and stem stitching.

## Multichannel Formats & Codec Verification Matrix

The multichannel and codec matrix passes **552 / 552 cases across all 69 modules** (0 failures).
Every scenario tests file metadata (frames, rate, channels, container, bit depth) and sample-accurate comparison between reference float-WAV and target codec/layout outputs:
- **`mono_stereo_wav`**: 1ch WAV 16-bit int $\to$ 2ch WAV 24-bit int (44.1 kHz, single-pass).
- **`stereo_mono_flac`**: 2ch AIFF 24-bit int $\to$ 1ch FLAC 24-bit int (48 kHz, single-pass).
- **`quad_stereo_aiff_chunks`**: 4ch FLAC 24-bit int $\to$ 2ch AIFF 24-bit int (44.1 kHz, time-chunked 2.1s).
- **`surround_quad_caf`**: 6ch WAV 32-bit float $\to$ 4ch CAF 32-bit float (48 kHz, single-pass).
- **`eight_surround_wav_chunks`**: 8ch AIFF 24-bit int $\to$ 6ch WAV 32-bit float (44.1 kHz, time-chunked 2.1s).
- **`stereo_eight_pcm32`**: 2ch WAV 32-bit float $\to$ 8ch WAV 32-bit int (48 kHz, single-pass).
- **`surround_sixteen_wav`**: 6ch CAF 32-bit float $\to$ 16ch WAV 32-bit float (44.1 kHz, single-pass).
- **`eight_sixtyfour_wav`**: 8ch WAV 32-bit float $\to$ 64ch WAV 32-bit float (48 kHz, single-pass).

Ten silent init cases are retained and supplemented with **10 passing audible
diagnostics**. General discovery passes **135 tests / 66 skipped**, and the pitch
stress suite passes **300/300 renders**. The native-window workaround changes the
effective duration by at most one sample without changing pitch. These results
cover the listed channel-count/codec pairs, not all spatial designs or presets.
See [the detailed findings](tests/reports/multichannel_findings.md).

Key format fixes include:
- **Direct Saturated PCM Writer**: Saturated 16, 24, and 32-bit integer PCM writer (`_write_wav_pcm`) preventing libsndfile overload wrap-around, with RIFF chunk byte-padding on odd mono data chunks.
- **FLAC Container Intermediate Safety**: Renders to temporary `.wav` scratch paths before converting to requested non-WAV codecs, avoiding pyo extension-based format override collisions with floating-point intermediate audio.
- **Non-Finite Sample Protection**: Strict finite rejection (`np.isfinite`) protecting exported integer and compressed files from NaN / Inf contamination.
- **ConvolutionReverb Export Coverage**: Checked configured channel counts and corrected the three integer clipping/encoding failures reproduced in this audit.
- **Pitch Shift & Harmonizer Native Kernel Edge Protection**: Expressed harmonizer windows as half-integer sample lengths (`_harmonizer_window_seconds`) across `ChordMaker.c5`, `Harmonizer.c5`, `MultiBandHarmonizer.c5`, and master `CeciliaHarmonizerPlugin`, eliminating float32 circular-buffer wrap rounding at unison and passing 300/300 renders in the pitch stability runner (`tests/check_pitch_window_stability.py`).

Exact chunk and branch replay adds CPU and temporary-storage cost; acceleration
of a single job is not guaranteed. No bundled module defaults were changed to
make the audit pass.

## Large File Size Scaling & High-Channel Workload Verification

Earlier throughput and file-integrity checks covered all **69 shipped modules** and **4 smaller file-size tiers** (276 total cases) using [`tests/check_filesize_performance.py`](tests/check_filesize_performance.py):
- **Small (0.50 MB, 1.5s sound, 1.0s render @ 44.1 kHz, 2ch)**: Single-pass baseline.
- **Medium (5.05 MB, 15.0s sound, 5.0s render @ 44.1 kHz, 2ch)**: Medium single-pass file.
- **Large (21.97 MB, 60.0s sound, 10.0s render @ 48.0 kHz, 2ch)**: Extended single-pass file.
- **Chunked Large (21.97 MB, 60.0s sound, 15.0s render @ 48.0 kHz, 4ch)**: Multi-worker time-chunking with overlap crossfade.

High-channel stress benchmarks were also executed on dense topologies (`UltimateGrainer`, `Particle`, `Pelletizer`, `Harmonizer`, `StateVar2`, `ConvolutionReverb`) with **120-second (175.8 MB) audio at 96 kHz** on **8 channels** and **50 channels**.

- **Benchmark Pass Rate**: **276 / 276 cases passed (100% pass rate, 0 failures)**.
- **High-Channel Stress Pass Rate**: **12 / 12 cases passed (100%)**.
- **Average Throughput**: **14.2x realtime** (median 14.7x, ranging from 0.7x to 34.2x).
- Full reports: [`tests/reports/filesize_performance.md`](tests/reports/filesize_performance.md) and [`tests/reports/filesize_performance.json`](tests/reports/filesize_performance.json).

Key engine hardening fixes implemented:
- **Headless Worker GUI Callback Guard**: In [`Resources/audio.py`](Resources/audio.py), periodic metro timer callbacks (`_updateWidgets`) queried `CeciliaLib.session.active_modules()[0]`. In headless worker processes, GUI active modules are unpopulated, throwing an `IndexError`. In Python 3.13, unhandled exceptions from C audio thread callbacks leave `PyErr_Occurred()` set in the thread state, triggering SIGSEGV (`exit code 139`). Added safe exception handling and presence checks for `active_modules()`.
- **Phase Vocoder Position Boundary Clamping**: In [`Resources/modules/Spectral/SpectralWarper.c5`](Resources/modules/Spectral/SpectralWarper.c5), pyo's `PVBuffer` receives normalized timeline positions $pos \in [0.0, 1.0]$. When $pos = 1.0$ at the end of large audio files, native C frame indexing could read past the allocated analysis buffer. Clamped $pos$ to `[0.0, 0.9999]` via `Clip`.
- **Disk and swap headroom**: Large multichannel renders also create intermediate files. Free disk affects storage/swap availability, but no fixed 10–15 GB threshold guarantees or explains an out-of-memory failure. The current audit measures native worker RAM directly.
- **Historical 1.00 GB input benchmark**: The earlier 42 scenarios rendered short 5–30 second outputs from large inputs. Its RSS figures measured only the coordinator and exclude native workers; they do not establish bounded renderer RAM or gigabyte-output behavior. The [historical throughput report](tests/reports/large_file_1gb_performance.md) is retained with that correction.

## Local offline-render additions (based on 5.5.1) ##

- **Offline Render Studio**:
  - Added a dedicated, non-modal **Offline Render Studio** window (`OfflineRenderDialog`) for high-speed offline audio rendering without real-time playback limitations.
  - Accessible via the new `[Offline Render]` button on the main Control Panel, the menubar under `Action -> Offline Render...` (`Ctrl+Shift+R` / `Cmd+Shift+R`), or programmatically via `CeciliaLib.openOfflineRenderDialog()`.
  - Supports four specialized workflow tabs:
    - **Single Bounce**: Renders the active module or multi-module chain with precise timeline duration, optional input sound duration matching (`Use Input Sound Duration`), and configurable audio settings.
    - **Batch Presets**: Automatically renders all or selected presets for the active module into separate audio files with options to preserve current input sounds and restore saved preset duration and plugins.
    - **Batch Sound Folder**: Batch-processes an entire folder of source audio files through the current processing chain, with auto-detection or explicit input slot selection and duration matching.
    - **Render Queue**: Snapshot capture workflow allowing users to capture multiple session states, parameter variations, or durations (`+ Capture Current Session State`) and bounce them sequentially or in parallel.

- **High-Performance Multithreading Engine**:
  - Built a persistent headless worker pool with independent IPC pipe isolation, avoiding the Python GIL between workers. Throughput depends on the graph, strategy and hardware.
  - Implemented four acceleration strategies:
    - **Auto**: Automatically selects the optimal execution strategy based on job count, graph topology, and duration.
    - **Single**: Direct single-pass execution per job for maximum exactness.
    - **Parallel Branches**: Detects pairwise-disjoint signal branches feeding the Output node and renders them simultaneously across available CPU threads before mixing at the master stage.
    - **Time Chunks**: Splits long timelines into overlapping segments processed in parallel across worker threads, replaying full signal history before each retained segment, with configurable crossfade duration (10ms–2s) and unity-sum curves (`cosine`, normalized `equal_power`). Legacy preroll is unused; replay adds CPU and storage cost.
  - Added real-time worker lane status visualizations (`_WorkerLanesPanel`), dynamic progress bars with ETA, live VU meter updates, and peak level indicators.
  - Instant, non-blocking cancellation (`Cancel Render`) with automatic cleanup of partial files and temporary disk artifacts.
  - Added `Play Last Render` button to quickly audition the most recent bounce directly within the default system audio player.

- **Per-Module Output Soundfiles ("Stems") & Routing Toggles**:
  - Added the ability to output individual audio files ("stems") for any or all modules in the processing chain during offline bounces, alongside or instead of the master mix.
  - **Routing Graph Integration**:
    - Marked modules display a visual green `[STEM]` badge in the routing graph canvas.
    - Added a checkable `'Output to disk (offline stem)'` item to the right-click context menu of module nodes. Toggling immediately updates the session and synchronizes the studio dialog.
  - **Studio Dialog Controls**:
    - Added a master output toggle checkbox (`Master Mix (Final Chain Output + Master Plugins)`) to allow rendering master mix, stems only, or both.
    - Added an interactive module checklist showing index, module name, and signal role (`Source`, `Output`, `Module`).
    - Quick selection buttons: `[Select All]`, `[Select None]`, and `[Master Only]`.
    - Live dynamic preview label displaying the exact number and filenames of soundfiles to be generated (`{basename}_Master.{ext}`, `{basename}_{ModuleName}.{ext}`).
    - Clean naming convention embedding module names directly into output files (e.g. `Final_Master.wav`, `Final_Delay.wav`), with automatic instance counters for duplicate modules (e.g. `Final_Delay_1.wav`, `Final_Delay_2.wav`) and root normalization when `_Master` is provided.
    - Distinct rows in the job monitor tracking individual completion status, duration, and peak dB for each module stem.
    - Support for stems-only rendering with master output disabled.
  - **Single-Pass Audio Tapping & Chunked Stem Crossfading**:
    - Employs `pyo.Record` to tap each module's post-processed signal during the exact same offline pass with zero redundant reprocessing overhead.
    - Full support for multi-stem time-chunked multithreading, stitching both master and module stems with sample-accurate alignment.

- **Multi-Channel File Input & Granular Downmixing / Spatialization**:
  - Resolved channel mismatch and dropped-channel issues when soundfiles with more channels than the session output count ($C_{\text{in}} > C_{\text{out}}$, e.g. stereo in mono, quad/5.1 in stereo) were loaded into modules such as [`UltimateGrainer`](Resources/modules/Time/UltimateGrainer.c5), [`Particle`](Resources/modules/Time/Particle.c5), [`Pelletizer`](Resources/modules/Time/Pelletizer.c5), [`PitchLooper`](Resources/modules/Pitch/PitchLooper.c5), [`LooperBank`](Resources/modules/Pitch/LooperBank.c5), [`FeedbackLooper`](Resources/modules/Dynamics/FeedbackLooper.c5), and [`ConvolutionReverb`](Resources/modules/Resonators&Verbs/ConvolutionReverb.c5).
  - All input channels now actively generate grains, loop points, and IR reflections, folding seamlessly into the target session channel count ($1 \le C_{\text{out}} \le 64$) without losing right or surround channels.
  - Implemented engine-level stream conforming in both real-time playback ([`Resources/audio.py`](Resources/audio.py)) and offline rendering ([`Resources/OfflineRender.py`](Resources/OfflineRender.py)), ensuring that even single-module sessions guarantee exact output channel conformity.
  - Added dedicated unit tests ([`tests/test_offline_multichannel_input.py`](tests/test_offline_multichannel_input.py)) validating stereo-to-mono, quad-to-stereo, and stereo-to-64-channel conversions.

- **Offline Rendering Correctness & DSP Integrity Audits**:
  - Implemented an extensive offline correctness test suite ([`tests/test_offline_correctness.py`](tests/test_offline_correctness.py)) verifying sample-accurate DSP equivalence between offline single-pass and multithreaded acceleration modes.
  - **Deterministic Chunking Equivalence**: Verified bit-for-bit identity ($L_\infty = 0$) for memoryless/synthesis modules ([`SuperSaw`](Resources/modules/Synthesis/SuperSaw.c5), [`Distortion`](Resources/modules/Dynamics/Distortion.c5)) and float32 1-LSB tolerance ($L_\infty \le 3.05 \times 10^{-5}$) for recursive filters ([`BrickWall`](Resources/modules/Filters/BrickWall.c5), [`StateVar2`](Resources/modules/Filters/StateVar2.c5)) across chunk boundaries with both `cosine` and `equal_power` curves.
  - **Stateful DSP Across Chunk Seams**: Verified seamless continuation of long delay taps, recursive feedback loops, and reverberation/convolution tails across chunk seams without discontinuities or missing decay tails ([`4Delays`](Resources/modules/Time/4Delays.c5), [`MultiBandReverb`](Resources/modules/Multiband/MultiBandReverb.c5), [`FeedbackLooper`](Resources/modules/Dynamics/FeedbackLooper.c5), [`ConvolutionReverb`](Resources/modules/Resonators&Verbs/ConvolutionReverb.c5)).
  - **Multichannel Stem Alignment**: Confirmed exact sample frame counts ($N_{\text{stem}} \equiv N_{\text{master}}$) and active multichannel ordering across 1, 2, 6, and 64-channel stem exports.
  - **Parallel Branch Semantics**: Proved that parallel branch acceleration preserves identical 0.707 cable gain, summation, branch muting, and master plugin effects compared to full serial graphs.
  - **Instant Cancellation & Cleanup**: Validated that cancelling an in-progress render terminates worker subprocesses, deletes partial audio files and temporary slice directories from disk, and cleanly restores worker pools for immediate re-use.

- **Expanded Offline RAM Budget & Concurrency Scaling**:
  - Increased the coordinator's default memory budget from 35% of physical RAM / 50% of available RAM to **75% of physical RAM and 85% of available RAM**, preventing premature thread throttling on high-channel or dense rendering jobs.
  - Added environment variable overrides for custom memory budgeting: `CECILIA_RAM_BUDGET_BYTES`, `CECILIA_RAM_BUDGET_MB`, `CECILIA_RAM_BUDGET_GB`, and `CECILIA_RAM_BUDGET_FRACTION`.
  - Added preference variable support (`offlineRamBudgetMB` and `offlineRamBudgetFraction`) for configurable per-user memory budgeting.
  - Maintained dynamic RSS monitoring guards on macOS and Linux to catch and isolate any single worker exceeding its budget before system memory exhaustion occurs.

- **Audio Export Formats & Bit Depths**:
  - Full support for major uncompressed and lossless audio formats: WAV (`.wav`), AIFF (`.aif`), FLAC (`.flac`), OGG (`.ogg`), CAF (`.caf`), AU (`.au`), and SD2 (`.sd2`).
  - Bit depth options: 16-bit signed integer, 24-bit signed integer, 32-bit signed integer, and 32-bit floating point, with automatic format-safe clamping for FLAC and SD2.
  - Sampling rates from 22.05 kHz to 192 kHz and channel counts from 1 (mono) up to 64 multichannel audio channels.
  - The corrected 69-module audit passes with four output channels, including audible diagnostics for four originally silent init cases. The prior 65 failures are preserved in the before-debug report. This audit does not verify all modules at 64 channels; selected 6-channel and 64-channel exports are covered by the correctness suite.

- **Preferences & Cross-Session Settings Persistence**:
  - Offline render settings now persist across application sessions in `~/.cecilia5/ceciliaPrefs.txt`.
  - Stored variables include: sample rate (`offlineSr`), channel count (`offlineNchnls`), buffer size (`offlineBufferSize`), audio file format (`offlineAudioFileType`), bit depth (`offlineSampSize`), worker thread count (`offlineThreads`), acceleration strategy (`offlineAccelMode`), chunk preroll (`offlinePreroll`), chunk crossfade (`offlineCrossfade`), crossfade curve (`offlineCrossfadeShape`), stem export toggle (`offlineExportStems`), master mix enable toggle (`offlineMasterOutput`), normalization toggle (`offlineNormalize`), and target peak dB (`offlineNormalizeTargetDb`).
  - Completely decoupled offline export settings from real-time live DAC server settings, ensuring live speaker tests do not alter high-resolution offline bounce setups.
  - Extended `Preferences -> Export` with controls for offline sample rate, channels, buffer size, worker threads, acceleration mode, preroll, crossfade, and normalization.
  - Changes in either the Offline Render Studio or Preferences window are persisted immediately to disk.

- **Post-Render Peak Normalization to Target dB**:
  - Added option to automatically normalize all rendered audio files to a user-specified dBFS peak level after offline rendering completes.
  - Interactive UI controls in the Offline Render Studio: `Normalize audio files to:` checkbox toggle and a numeric text box for specifying the target peak level in decibels (e.g., `-0.1` dBFS, `-1.0` dBFS, `0.0` dBFS).
  - Normalizes every audio file produced by the render pass, including the Master mix and all individual module stems, across Single Bounce, Batch Presets, Batch Sound Folder, and Render Queue modes.
  - Non-destructive linear peak scaling with sample-accurate peak detection across all audio channels.
  - Live progress display reflects `Normalizing` status while files are processed, and final monitor rows update to display the exact post-normalization peak dB.
  - Preference persistence in `~/.cecilia5/ceciliaPrefs.txt` via `offlineNormalize` and `offlineNormalizeTargetDb`, with companion controls added to the main Preferences -> File Export dialog.

- **VU Meter & Stability Improvements**:
  - Fixed `ValueError: math domain error` in `Widgets.py` when calculating logarithmic decibels on zero or negative peak amplitude signals.
  - Hardened VU meter rendering, graphic refresh behavior, channel peak indicators, and clipping badges to prevent heap corruption and display artifacts.

## Version 5.5.0 ##

- Added new modules:

  - Filters/Flanger: four independently enabled parallel flangers.
  - Pitch/Chorus: eight modulated delay lines with depth, feedback, and dry/wet controls.
  - Synthesis/SuperSaw: seven detuned sawtooth oscillators based on the JP-8000 Supersaw.
  - Synthesis/FrequencyModulation: classic frequency modulation synthesis.
  - Synthesis/CrossFreqMod: two oscillators that modulate each other's frequency.
  - Synthesis/SpitSideBandSynth: two-stage split-sideband synthesis.
  - Synthesis/BucketBrigadeDevice: sampler-driven, cross-fed delays with ring
    modulation and lowpass filtering.

- Added an audio routing view for combining multiple modules in one session.
  Connect modules in series or parallel, split signals between effects, and mix
  several branches at the Output node. Multiple independent sound-file,
  microphone, and synthesis sources can share the same transport and timeline.

- Each module instance has its own editor, parameters, automation, and presets.
  Switch between editors and the routing view during playback without restarting
  audio. Shared post-processing effects and master gain apply to the final mix.

- Save and reopen complete sessions as `.c5chain` files, including module
  settings, source inputs, connections, and node positions. Recent sessions are
  listed separately from recent modules.

- Added session-wide undo and redo for routing, module controls, automation
  curves, sound files, effects, presets, and output settings. Each drag or
  automation recording take is a single action, and undo/redo brings the affected
  module and control into view. History retains up to 100 actions per session.

- Routing shortcuts: double-click a module to edit it, right-click empty
  space to add a module, and use Delete or Backspace to remove a selected module
  or cable. Incompatible connections and feedback loops are rejected.

- Extended batch processing to render the complete routing graph. Preset batches
  use the currently edited module's presets, while folder batches cycle through the
  selected reference source's sound files. The Use Sound Duration option now
  applies to both batch modes.

- Right-clicking a slider label a second time now cancels MIDI learning and
  stops the learning server without removing the existing MIDI binding.

- Restored missing bundled presets and included them in distribution packages.

- Added standard Python packaging and a `cecilia` command, with installation via
  `pip install -U cecilia`. Python 3.11 or newer is required.

- Improved numeric-entry mouse handling and fixed duration-slider behavior,
  graph-line drawing, and sound-file popup menus that previously worked only once.

- Fixed popup-menu handling and several interface layout issues on Windows,
  slider and range-slider drawing on macOS, and drawing compatibility with
  newer wxPython versions.

- Updated the user guide and module-author documentation for routing, sessions,
  batch processing, and undo/redo. Online documentation is now hosted on GitHub
  Pages.

## Version 5.4.1 ##

- Uses latest fixes to portmidi for 64-bit Windows.

- Upgraded WxPython to version 4.1.0.

- Upgraded pyo to version 1.0.3.

## Version 5.4.0 ##

- Last fixes.

- Official release.

## Version 5.3.9 ##

- Various bug fixes.

- Added filter per grain in StochGrains.c5 an StochGrains2.c5.

- Six new modules. Filters/AutoModFilter, Filters/Binaural, Filter/StateVar2
  ResonatorsVerbs/MatrixReverb, Synthesis/WaveScanSynth and Time/Stutterer.

## Version 5.3.8 ##

- Fixed crash when opening the application when .cecilia5 folder does not exist.

- Fixed recording audio output twice (or more) on linux and Windows.

## Version 5.3.7 ##

- Track down every single segmentation fault!

- Presets are no more saved in .c5 files. They are saved in a folder, named as the module,
  in ".cecilia5/presets/".

## Version 5.3.6 ##

- Upgraded to python version 3.7.4 (64-bit), wxPython-4.0.6 and pyo 1.0.1.

## Version 5.3.5 ##

- Upgraded to python version 3.6.4, wxPython-4.0.1 and pyo 0.9.0.

- Better error handling when loading or running a cecilia5 module.
 
## Version 5.3.4 ##

- Upgraded to python version 3.6.3, wxPython-4.0.0b2 and pyo 0.8.8.

- Fixed preferences path encoding on Windows.

- Fixed unicode paths on MacOS when running as an application.

## Version 5.3.3 ##

- Upgraded to python version 3.6.2, wxPython-4.0.0b1 and pyo 0.8.7.

## Version 5.3.2 ##

- Build against wxPython-4.0.0a2.

## Version 5.3.1 ##

- Better handling of non-ascii characters in preferences file.

- Fixed standalone packaging on OSX.

- Fixed curved line not showing on module initialization.

- UltimateGrainer now allows a grain duration up to 10 seconds.

## Version 5.3.0 ##

- Migration of the application code to python3 and wxpython 3.0.3 (phoenix) completed.

- Source code cleanup (refactoring, removed dead and/or duplicated code).

- Lot of fixed bugs.

- Automatic saving of the module after creating or deleting a preset.

- Warning to save on quit.

- The app now opens with the last used module (instead of the random chooser).

- Revisited tooltip and html documentation.

- On Windows, default preferences for input/output devices should be set to WASAPI devices.

- Added ChenLee attractor to the ChaosMod plugin.

- Added various modulation waveforms to BinModulator.c5

- All modules have been tested and cleaned.

New modules:

- UltimateGrainer - A state-of-the-art granulation processing module.

- RandomAccumulator - Variable speed recording accumulator module.

- UpDistoRes - Arctangent distortion module with upsampling and resonant lowpass filter.


## Version 5.0.8 ##

- Record button now records in realtime (offline rendering is now triggered with Menubar->Action->Bounce to Disk.

- User can set the starting point by moving the cursor above the grapher.

- Drag and Drop file or folder on the input sound popup to loads sounds.

- Right-click on sound popup opens a "Recent audio files" popup.

- Sliders can be controlled with MIDI or Open Sound Control messages.

- When moving a point on the graph, Alt key clipped the position on the horizontal axis while Shift-Alt keys clipped the position on the vertical axis.

- Added two batch processing modes. Either every presets applied on the selected sound, or the current preset applied to every sounds in the folder.

- Midi notes are automatically assigned to the sampler transposition and controller 7 to the master gain. Must be activated in the preferences.


## Version 5.0.7 ##

- Disabled duration slider while playing.

- Fixed segmentation fault on preset changes.

- Added a DropFileTarget on the Grapher (for .c5 or .py files).

- Fixed opening soundfile player/editor on Windows and OSX.

- Changed delay time before a popup close itself (when loosing focus) from 500 ms to 1000 ms.

## Version 5.0.6 ##

- Fixed memory leak occuring on each run play/stop (need pyo [revision 974](https://code.google.com/p/cecilia5/source/detail?r=974)).

- Allow fraction notation in cgen (list entry in the interface).

## Version 5.0.5 ##

- Disabled printing sound info for all sounds in the selected folder.

- Added new filter module, Vocoder. (need pyo to be up-to-date with sources).

- Fixed wrong executable path generated by py2app (OSX app).

- Removed Jack and Coreaudio from driver's list in bundled app on OSX (leaved them when running from sources).

- Fixed bug: The red button doesn't turn off at the end of recording.

- cgen ignores trailing coma in poup entry.

- Fixed bug: Do not quiery for the control panel if the interface doesn't exist yet.

- Fixed bug in ListEntry widget when loading from a preset.

## Version 5.0.3 ##

- List in cgen popup window can now be entered as 'comma' or 'space' separated values.

- Fixed number of channels used by the audio Server.

- Wait for the audio Server releasing soundcard's stream before allowing to play again.

- Fixed saving .c5 file on Windows.

- Added 2 filter modules: BrickWall.c5 and BandBrickWall.c5.

## Version 5.0.2 ##

- Automatically save a preset named "last save" when saving a module. On module loading, if "last save" preset exists, it is activated.

- Fixed display of the Channels menu.

- Fixed bugs in sliders automation recording.

## Version 5.0.1 ##

- Fixed audio input/output selection.

- Fixed BaseModule.addSampler "pitch" argument.

## Version 5.0.0 ##

First beta release.

#########################################################################################

Version 5.0.9:

- L'outil de polyphonie, dans la section des popup menus, offre maintenant une sélection d'accords, plutôt que seulement des vitesses de lecture au hasard.

- Ajout d'un spectrogramme temps-réel à l'application.

- Multiple modes pour le signal source d'un module (icône juste à droite du menu de sélection du son source).
 -- mode 0 (icône de fichier): mode standard, par la lecture d'un fichier son
 -- mode 1 (icône de micro): Entrée micro temps-réel, les paramètres du sampler sont ignorés.
 -- mode 2 (icône de micro avec un "1"): La mémoire du sampler est remplie par le signal provenant de l'entrée micro, une seule fois au début de la performance. Ensuite, le sampler boucle le signal selon les paramètres définis dans l'interface.
 -- mode 3 (icône de micro entouré de flèches): La mémoire du sampler est remplie, en continu, par le signal provenant de l'entrée micro. Une mémoire à double tampons est utilisée pour éviter les clics. Le sampler agit normalement sur un signal audio constamment renouvelé.
 ** Les mode 1 et 3 ne sont pas disponibles pour les modules nécéssitant un son en RAM comme origine du processus (exemple les modules de granulation).

- Ajout d'une adresse d'envoi OSC aux sliders, pour communiquer la valeurs d'initialisation à une interface externe au début de la performance.

- Ajout de l'option menu "Use Sound Duration on Folder Batch Processing". La durée de chacun des sons contrôle la durée de l'export du son traité.

- Optimization du rafraichissement graphique du Grapher.

- Possibilité de modifier en temps réel, à l'aide des flèches au dessus du menu de sélection, l'ordre des plugins dans l'onglet "Port-Processing".

- Sans changer le nombre de canaux audio du processus, l'utilisateur peut changer, via les préférences, les premières entrée/sortie physiques (sur la carte-son) utilisées.

- Ajout du contrôle MIDI sur les sliders de la fenêtre du sampler (Clic droit sur le nom du paramètre pour lancer l'assignation d'un potentiomètre. Shift+Clic droit pour annuler l'assignation courante).

- Ajout du contrôle OSC sur les sliders de la fenêtre du sampler (Double-clic sur le nom du paramètre pour ouvrir la fenêtre de configuration).

- Nouveaux formats audio supportés: FLAC, OGG, SD2, AU, CAF.


Nouveaux modules:

- ResonatorsVerbs/ConvolutionReverb : Réverbe par convolution.

- Time/Pelletizer : Module de granulation où la fréquence de génération des grains, la hauteur et la durée sont indépendantes.

- Pitch/LooperBank : Jusqu'à 500 lectures en boucle simultannées, avec chacune leur random propre sur la hauteur et l'amplitude.

- Catégorie "Spectral", 13 modules de manipulations spectrales basées sur le vocodeur de phase.

- Amélioration d'un grand nombre de modules déjà présents.


Nouveau Plugin:

- ChaosMod : Modulation en anneaux à l'aide d'attracteurs chaotique.

Version 5.1.0:
    
Version 5.2.0:

Version 5.2.1:
