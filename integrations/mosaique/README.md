# Mosaïque with Cecilia

**MosaiqueConcat** plays slices from a Mosaïque v0.2 corpus. In Mosaïque, use
**Export** and keep the JSON and copied audio together. Choose **File → Modules
→ Synthesis → MosaiqueConcat** in Cecilia, select the JSON in **Corpus JSON**,
and press Play. The X, Y and Z sliders move through the exported 3D space from
−1 to 1. **Neighbors** cycles through up to 16 matches. **Slices per Second**,
**Slice Length**, **Transpose**, and **Edge Fade** shape playback. The module
loads the corpus audio into memory at startup and overlaps up to 12 slices.
[Mosaïque v0.2 release](https://github.com/LFO-lab/Mosaique/releases/tag/v0.2b)
[Mosaïque export patch](https://github.com/LFO-lab/Mosaique/blob/v0.2b/___MosaiqueServer_standalone_v0.2.1.maxpat#L12969-L13191)

## Live Max queries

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

Cecilia consumes a completed reply at a subsequent slice event. The local
export supplies matches while a reply is pending and during offline renders.
Keep the Max corpus and Cecilia export in sync so both use the same slice IDs.
OSC carries coordinates and slice IDs. Cecilia plays the referenced audio with
its own envelopes and output routing.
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
[Mosaïque slice lookup](https://github.com/LFO-lab/Mosaique/blob/v0.2b/_mosaique.sliceInfos.maxpat#L259-L412)
[Mosaïque file import](https://github.com/LFO-lab/Mosaique/blob/v0.2b/_mosaique.corpus.maxpat#L6169-L6385)
