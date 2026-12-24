# Phase 5 — Physical CoreAudio Validation Procedure

> **Status: REQUIRES MANUAL VALIDATION ON PHYSICAL MAC HARDWARE.**
> All checks in this document depend on macOS CoreAudio, Apple Silicon (arm64) native binaries, physical I/O interfaces, and/or listening verification. None of these hardware checks were executed on the remote Linux x86_64 environment.

## Safety & Pre-Flight Protocol

Before activating any physical outputs or changing CoreAudio device settings:

1. **Coordinate with the operator** before switching the default output device, creating/editing an Aggregate Device, or enabling duplex/loopback routing.
2. **Use conservative signal levels**:
   - Reference tones and channel markers: **`-24 dBFS` (`mul=0.063`)**.
   - Impulse markers for latency/clocking: **`-18 dBFS` (`0.125` peak)**, never full-scale `0 dBFS`.
   - Harmonizer feedback sweeps: cap input at **`-24 dBFS`** and insert a protective output limiter or reduce monitor gain by at least 20 dB before arming playback.
3. **Verify the native arm64 Pyo build first.** Use [Pyo `f5a88f7a`](https://github.com/kaseypocius/pyo/commit/f5a88f7a) or a descendant containing the merged bounds fixes. Record the source revision and run each precision in its own process using Cecilia5's Python environment.
   ```bash
   python -c "import platform, pyo, pyo._pyo as ext; print(platform.machine(), pyo.getVersion(), pyo.getPrecision(), ext.__file__)"
   python -c "import platform, pyo64, pyo._pyo64 as ext; print(platform.machine(), pyo64.getVersion(), pyo64.getPrecision(), ext.__file__)"
   ```
   Confirm both processes report `arm64`, the expected precisions (32 and 64 respectively) and extension paths in the intended environment.

---

## Validation Checklist

### 1. Physical Output Channel Mapping *(Manual / Hardware)*
- **Goal**: Confirm logical Cecilia/pyo channels `0 .. N-1` map 1:1 to physical interface outputs without swaps, drops, or silent channels.
- **Fixture**: Deterministic multi-channel generator outputting sequential 200 ms bursts at `-24 dBFS` with distinct frequencies (`220 + 40*k` Hz) or numbered pulse trains on channel `k` alone (`k = 0 .. N-1`).
- **Checks**:
  - Verify hardware interface meters (and/or loopback capture) light strictly one channel at a time in ascending order `1 .. N`.
  - Test `defaultFirstOutput = 0` and a nonzero offset (e.g., `defaultFirstOutput = 2`) in Cecilia Preferences.
  - Repeat at `44.1`, `48`, `96`, and `192 kHz` (for supported widths: 2, 8, 16, and highest hardware channel count up to 50/64 channels).

### 2. Aggregate Device Channel Ordering *(Manual / Hardware)*
- **Goal**: Confirm macOS Audio MIDI Setup Aggregate Devices preserve sub-device ordering and do not silently drop or permute channels when opened via PortAudio/CoreAudio.
- **Procedure**:
  - Record the exact sub-device list and channel ranges in **Audio MIDI Setup**.
  - Launch Cecilia with the Aggregate Device selected and run the channel-stepping fixture from Check 1 across the boundary between Sub-Device A's last channel and Sub-Device B's first channel.
  - Verify Cecilia's `nchnls` cap and `Server` initialization match the reported aggregate output count without PortAudio channel-count mismatches.

### 3. Device Clocking & Sample-Rate Drift *(Manual / Hardware)*
- **Goal**: Detect clock slips, SRC artifacts, or drift between aggregate sub-devices or external word clock / ADAT / MADI links.
- **Procedure**:
  - Confirm **Clock Source** is locked to the primary interface and **Drift Correction** is enabled only on secondary sub-devices (or disabled if externally word-clock synced).
  - Run a 10-minute loopback recording of a `-24 dBFS` deterministic impulse train (1 pulse per second) through the physical output back into a physical input.
  - Measure inter-pulse interval in samples across the full 10-minute capture; confirm zero missing/duplicated samples and drift within expected hardware clock tolerance.

### 4. Round-Trip Latency Measurement *(Manual / Hardware)*
- **Goal**: Measure deterministic hardware + CoreAudio + pyo round-trip latency and compare against reported buffer sizes.
- **Procedure**:
  - Connect a known-good physical loopback cable (or internal hardware mixer loopback with zero-latency monitoring disabled).
  - Emit a `-18 dBFS` single-sample impulse at `t = 0.25 s` while recording input synchronously.
  - Measure sample offset `delta_frames` between emitted and captured impulses at `44.1`, `48`, `96`, and `192 kHz` across buffer sizes `64`, `128`, `256`, `512`, `1024`.
  - Confirm `delta_frames` is repeatable across 3 restarts at each `(sr, buffersize)` pair.

### 5. Buffer-Size Dependent Behavior *(Manual / Hardware)*
- **Goal**: Verify DSP stability, OSC/MIDI gesture smoothness, and absence of clicks when changing buffer sizes (`64`, `128`, `256`, `512`, `1024`, `2048`).
- **Checks**:
  - Verify `BaseModule` automation curves, `Fader` startup/shutdown ramps, and shared-port OSC bursts (e.g., from Max/MSP) remain click-free and responsive across buffer sizes.
  - Confirm no audible timing regressions or skipped callbacks at `64` and `128` samples.

### 6. Sustained Playback & Dropouts *(Manual / Hardware + Listening)*
- **Goal**: Confirm glitch-free real-time playback and bounded memory/swap during sustained high-channel sessions.
- **Procedure**:
  - Run a sustained 15–30 minute real-time session (start at 8ch/48kHz, scale to 16ch/48kHz and max physical width at 96kHz) using stateful modules (`DelayMod`, `Harmonizer`, `MultiBandHarmonizer`, `SpectralDelay`, `Convolve`).
  - Monitor CoreAudio xruns/dropouts (Console/audio logs + loopback diff against offline reference), unified memory RSS, `memory_pressure`, and swap usage.
  - Verify zero audible clicks/dropouts and flat resident memory after initial warmup.

### 7. Real-Time CPU Load & Apple Silicon Thermal Throttling *(Manual / Hardware)*
- **Goal**: Measure sustained CoreAudio callback headroom and detect P-core/E-core scheduling or thermal throttling under load.
- **Procedure**:
  - Record CPU utilization, CoreAudio I/O proc utilization, and thermal state (`pmset -g thermlog` / Activity Monitor) during Check 6 and during repeated 50/64-channel 96/192 kHz offline bounces (comparing Single-Pass, Auto, and Time Chunks).
  - Also test offline bounce throughput and atomic publication rollback behavior when targeting an **external USB-C/Thunderbolt drive** (including exFAT/APFS where hard links may or may not be supported).

### 8. Harmonizer Pitch & Feedback Sweeps Across Window Boundaries *(Manual / Hardware + Listening)*
- **Goal**: Validate live and loopback-captured `Harmonizer`, `ChordMaker`, and `MultiBandHarmonizer` stability across window boundaries on native arm64.
- **Procedure**:
  - Feed a `-24 dBFS` stereo/multichannel sine & transient fixture into `Harmonizer`, `ChordMaker`, and `MultiBandHarmonizer`.
  - Sweep `winsize` through all menu steps (`0.025`, `0.05`, `0.1`, `0.15`, `0.2`, `0.25`, `0.5`, `0.75`, `1.0` s) at `44.1`, `48`, `96`, and `192 kHz`.
  - Sweep `transpo` continuously across `0` (unison), `-7`, `+12`, `-24`, and `+24` semitones with `feedback` at `0.0`, `0.5`, and `0.85`.
  - **Checks**:
    - Zero NaNs, infinities, DC blowups, or mute dropouts.
    - No zipper clicks or boundary glitches at window wraps (listening check + loopback waveform derivative inspection).
    - Compare latency-aligned loopback capture against an offline reference render of the same automation curve.
