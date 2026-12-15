# Mosaïque with Cecilia

## Build a corpus in Cecilia

1. Open a module under **File → Modules → Mosaique**. Click **Build…** beside
   **Corpus JSON** or select an existing corpus.
2. Choose one or more audio files or a folder. Cecilia scans an audio folder
   and its subfolders for supported recordings. Choose **Whole files** for one
   slice per recording, **Fixed length** for regular cuts, or **Onsets** for cuts
   around transients. In **Onsets** mode, **Max slice length** subdivides long
   gaps and higher **Onset sensitivity** responds to smaller changes.
3. Click **Build and Load…** and save the corpus JSON. Use **X**, **Y**, and **Z**
   to browse the analyzed space from −1 to 1. The table below shows which
   modules take a match on Play and which continue matching during playback.

Cecilia runs the analysis in the background and saves the source paths, sample
rates, and slice boundaries. Every module in **Mosaique** can use the resulting JSON.
Recordings beneath the JSON's folder use relative paths. Keep those recordings
in the same layout if you move the corpus. Recordings outside that folder use
absolute paths. Cecilia-built corpora always use local matching, including
when opened with a preset set to **Live Max**.

The builder detects onsets with positive spectral flux. It summarizes each
slice with 13 averaged mel-frequency cepstral coefficients starting at
coefficient 1, then standardizes the features and maps their first three
principal components into the XYZ range. Mosaïque uses MFCCs among its
descriptors and offers PCA and UMAP for dimensionality reduction.
[Mosaïque analysis patch](https://github.com/LFO-lab/Mosaique/blob/v0.2b/_mosaique.corpus.maxpat)
[Mosaïque server patch](https://github.com/LFO-lab/Mosaique/blob/v0.2b/___MosaiqueServer_standalone_v0.2.1.maxpat)
[FluCoMa OnsetSlice](https://learn.flucoma.org/reference/onsetslice/#metric-2-spectral-flux)
[FluCoMa MFCC](https://learn.flucoma.org/reference/mfcc/)
[FluCoMa PCA](https://learn.flucoma.org/reference/pca/)

## Playback modules

**MosaiqueConcat** plays whole slices or excerpts. **Neighbors** cycles through
up to 16 matches. **Slices per Second**, **Slice Length**, **Transpose**, and
**Edge Fade** shape playback. The module loads the corpus audio into memory and
overlaps up to 12 slices.
[MosaiqueConcat](../../Resources/modules/Mosaique/MosaiqueConcat.c5)

**MosaiqueUltimateGrainer** uses each match as the source for Ultimate Grainer's
granular engine. **Match Rate** controls slice selection. **Density per Sec**
controls the number of grain starts independently. **Neighbor Mode** picks the
closest match, cycles through the requested **Neighbors**, or chooses among
them in a repeatable random sequence. **Hold Slice** keeps the current match
and pauses queries while the granulator continues.

Shape the cloud with **Grain Envelope**, **Grain Position**, **Grain Duration**,
**Transpose**, per-grain filtering and randomization, and **Polyphony**.
**Grain Position** scans the available starts within the slice. The module
shortens grains to keep them in the slice when the requested duration and pitch
would carry them past its end. Grains already playing keep their slice when the
selection changes. Cecilia averages the source channels into a mono grain
source at startup. **Pan Center** and **Panning Random** place the grains across
the session's output channels.
[MosaiqueUltimateGrainer](../../Resources/modules/Mosaique/MosaiqueUltimateGrainer.c5)
[Ultimate Grainer](../../Resources/modules/Time/UltimateGrainer.c5)
[pyo Particle2](https://belangeo.github.io/pyo/api/classes/tableprocess.html#pyo.Particle2)

## Use slices as waveforms and spectral input

**Mosaique** contains 20 modules. The two original Mosaïque players and 18
dedicated variants share the same Corpus JSON format. Choose the `Mosaique…`
variant for corpus controls. The stock versions are in **Synthesis** and
**Spectral**. Earlier sessions saved from the **Mosaique** category open the
corresponding `Mosaique…` variant. [Module directory](../../Resources/modules/Mosaique) · [Session path resolution](../../Resources/Session.py)

| Modules | What the selected slices supply | When Cecilia selects |
| --- | --- | --- |
| MosaiqueConcat, MosaiqueUltimateGrainer | Slice playback or the source of each grain | During playback |
| MosaiqueWaveScanSynth | The audio region that **Position**, **Window Size**, and the LFO scan | During playback |
| MosaiqueWavetableMorph, MosaiqueUltimateWavetable | One band-limited cycle per slice. **A Frame Size** sets the cycle length from the start of each slice. **Position** or **Wave Position** blends the current match with the next nearest one. | During playback |
| MosaiqueAddResynth, MosaiqueBinModulator, MosaiqueShifter, MosaiqueSpectralDelay, MosaiqueSpectralFilter, MosaiqueSpectralGate, MosaiqueTranspose, MosaiqueVectral | Looped slice audio entering the FFT. **FFT Size**, **FFT Envelope**, and overlaps set the analysis. | During playback |
| MosaiqueCrossSynth, MosaiqueCrossSynth2, MosaiqueMorphing | Looped slice audio routed to the first input, the second, or both. **Both** uses the current match and the next neighbor when available. | During playback |
| MosaiqueBinWarper, MosaiqueSpectralWarper | One slice analyzed into the phase-vocoder history | On Play |
| MosaiqueSinusoidalNoiseResynth | One slice analyzed into independent sinusoidal and noise tracks. **Analysis Length** caps analysis within the slice. | On Play |
| MosaiqueSpectralPad | A matching slice for each timbre set to **Corpus Slice**. With both timbres set, A uses the closest match and B uses the next. The strongest frequency in each slice sets that profile's pitch reference. | On Play |

For live matching, **Match Rate** controls how often Cecilia updates the match.
**Neighbor Choice** picks the closest one, cycles through **Neighbors**, or
selects among them in a repeatable random order. **Hold Match** keeps the
current selection. The new live readers crossfade as matches change. In
MosaiqueUltimateWavetable, the **Wavetable** shape for either pitch or amplitude
modulation reads the same matched pair at **Mod Wave Position**.
[Slice readers and matching](../../Resources/MosaiqueSource.py) · [Wavetable banks](../../Resources/Wavetable.py)

For modules that select on Play, set the coordinates and axis warps before
starting playback. MosaiqueSpectralPad's **Morph** slider and the resynthesis
and spectral history controls are available during playback. [Pad timbres](../../Resources/modules/Mosaique/MosaiqueSpectralPad.c5) · [Sinusoidal analysis](../../Resources/SinusoidalAnalysis.py)

Use **Clear** beside an optional **Corpus JSON** input to return to the
module's usual file, factory-bank, or routed source. A connected primary
input feeds the single-input spectral processors from the routing graph.
[Render and input behavior](../../OFFLINE_RENDER.md#mosaique-corpus-inputs)

## Warp the timbre space

Turn on **Warp X**, **Warp Y**, or **Warp Z** to spread slices along the chosen
axis. Each toggle preserves the order of that axis and maps its ranks onto
−1 to 1. Tied coordinates share their average rank. An axis with no variation
sits at 0. The controls work with Cecilia-built corpora and Mosaïque exports,
and their settings travel with the session and its offline renders.
[Quantile transformation](https://scikit-learn.org/stable/modules/generated/sklearn.preprocessing.QuantileTransformer.html)
[Average ranks for ties](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.rankdata.html)

Live-matching modules prepare axis ranks before playback. At 1,024 slices
and above, one search tree covers all eight warp settings. Changing an axis
takes effect at the next match without rebuilding the tree. Smaller corpora
and searches restricted to a subset of groups use a direct scan. Offline
searches start with bounded scans and build the tree on the 17th eligible
lookup, so selecting one slice on Play skips that setup.
[Corpus matching](../../Resources/MosaiqueCorpus.py)

MosaiqueConcat reuses the local match
list while the position, neighbor count, and warp axes stay fixed. Modules
that select on Play use the saved warp settings when choosing their slices. In
MosaiqueUltimateGrainer, **Hold Slice** keeps the current match until released.
Warped matching runs in Cecilia and pauses Live Max queries. Turn off all three
warps to resume queries in a session connected to Max.

## Preparing corpus wavetables

MosaiqueWavetableMorph and MosaiqueUltimateWavetable process neighboring
cycles of the same length together within each 16-row page. Contiguous
cycles can share a file read. FFT batches use at most 65,536 input samples
per helper. Individual cycles still use the single-cycle reader, including
its bounded reduction for long inputs. The selected slice, gain per page
and harmonic bands stay the same.
[Wavetable preparation](../../Resources/Wavetable.py) ·
[Measurements](../../tests/README.md#adaptive-rendering-and-mosaique-preparation)

## Import Mosaïque exports and query Max

In Mosaïque v0.2, use **Export** and keep the JSON and copied audio together.
Select that file in Cecilia's **Corpus JSON** to browse the exported coordinates
with **Local Corpus**. To query the same corpus live in Max, follow these steps.
[Mosaïque v0.2 release](https://github.com/LFO-lab/Mosaique/releases/tag/v0.2b)
[Mosaïque export patch](https://github.com/LFO-lab/Mosaique/blob/v0.2b/___MosaiqueServer_standalone_v0.2.1.maxpat#L12969-L13191)

1. Open `__MosaiqueStandalone_v0.2.1.maxpat` from the Mosaïque source in desktop
   Max with FluCoMa installed. Load the corpus you exported to Cecilia.
2. Open [MosaiqueBridge.maxpat](MosaiqueBridge.maxpat) in the same Max instance.
   Keep [mosaique_bridge.js](mosaique_bridge.js) beside it. Click **server 0**
   for the standalone server, or edit the message to select another server ID.
   Click **refresh** after changing or reanalyzing the corpus. The patch reports
   how many points it loaded from the server's `Corpus3D` dataset.
3. Set Cecilia's **Match Source** to **Live Max** and press Play. The default
   **Bridge Ports** are `23779, 23780`. To use a different pair, change the Max
   `udpreceive` and `udpsend` ports and match them in Cecilia. Each live Cecilia
   module instance needs its own reply port.

Modules with **Match Source** set to **Live Max** consume completed replies
while playing. MosaiqueUltimateGrainer also checks for replies between matches.
Cecilia falls back to locally ranked matches when the bridge stops replying.
Offline workers and the modules that select on Play use local matching. Keep the
Max corpus and Cecilia export in sync so the slice IDs agree. OSC carries the
coordinates and IDs. Cecilia reads the referenced audio from the corpus files.
[Mosaïque query patch](https://github.com/LFO-lab/Mosaique/blob/v0.2b/_mosaique.queries.maxpat#L2326-L2439)
[FluCoMa DataSet](https://learn.flucoma.org/reference/dataset/)
[Max UDP receive](https://docs.cycling74.com/reference/udpreceive/)

## OSC messages

| Address | Fields |
| --- | --- |
| `/cecilia/mosaique/query` | Request ID, X, Y, Z, neighbor count |
| `/cecilia/mosaique/match` | Request ID, zero-based rank, slice ID string such as `1 10`, distance |
| `/cecilia/mosaique/done` | Request ID, match count |

The reply ID correlates each result with its query. Requests and replies use
IPv4 loopback. Query IDs and counts are OSC integers. XYZ and distance are
floating-point values. The client also accepts equivalent numeric types in Max's
replies. A `done` count of zero means the bridge has no matches.

## Corpus audio and renders

The importer uses `Corpus3D`, `CorpusInfos`, and `CorpusPath`. Ordinary Mosaïque
exports map each slice ID to its own file, including slices written to disk by
the long-file chopper. Cecilia validates the source audio headers before
loading them. If you have matching packed corpus audio, add an optional
`CeciliaAudioBanks` map to the JSON, such as `{"1":"bank.wav"}`. Cecilia will
use the original inclusive Max buffer bounds for that corpus. Existing source
audio files must be accessible when a project is reopened or rendered.
MosaiqueUltimateGrainer packs the referenced ranges into a temporary audio file
at startup, loads it into one memory table, and removes the temporary file.
Each slice keeps its source sample rate for correct playback pitch.
[Mosaïque slice lookup](https://github.com/LFO-lab/Mosaique/blob/v0.2b/_mosaique.sliceInfos.maxpat#L259-L412)
[Mosaïque file import](https://github.com/LFO-lab/Mosaique/blob/v0.2b/_mosaique.corpus.maxpat#L6169-L6385)

Packing limits temporary buffers by the number of output channels. Corpus
wavetable modules build their band-limited matrices a page at a time and
retain the pages so XYZ sweeps can switch between them during playback.
Large corpora still need RAM for the packed audio or all unique wavetables.
[Corpus bank packing](../../Resources/MosaiqueGranular.py) · [Wavetable preparation](../../Resources/Wavetable.py) · [Offline RAM budget](../../OFFLINE_RENDER.md#mosaique-corpus-inputs)
