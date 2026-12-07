"""Catalog validation for all shipped .c5 modules plus headless DSP tests for modules not covered elsewhere."""

import ast
import gc
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np

from Resources.OfflineRender import (
    OfflineRenderManager,
    RenderJob,
    RenderSettings,
    _read_wav_float64,
    _write_wav_float32,
    list_module_presets,
    load_preset_dict,
)
from check_all_modules import snapshot

MODULES_ROOT = ROOT / "Resources/modules"
KNOWN_WIDGET_TYPES = {
    "cfilein", "csampler", "cgraph", "cslider", "crange",
    "ctoggle", "cpopup", "cbutton", "cgen", "cpoly", "csplitter",
}

# The 35 shipped modules not covered by dedicated headless DSP tests in other test_*.py files.
UNCOVERED_BY_CATEGORY = {
    "Dynamics": [
        "Dynamics/Degrade.c5",
        "Dynamics/DynamicsProcessor.c5",
        "Dynamics/UpDistoRes.c5",
        "Dynamics/WaveShaper.c5",
    ],
    "Filters": [
        "Filters/AMFMFilter.c5",
        "Filters/AutoModFilter.c5",
        "Filters/Binaural.c5",
        "Filters/Flanger.c5",
        "Filters/MaskFilter.c5",
        "Filters/ParamEQ.c5",
        "Filters/Phaser.c5",
        "Filters/Vocoder.c5",
    ],
    "Multiband": [
        "Multiband/MultiBandBeatMaker.c5",
        "Multiband/MultiBandDisto.c5",
        "Multiband/MultiBandFreqShift.c5",
        "Multiband/MultiBandGate.c5",
        "Multiband/MultiBandHarmonizer.c5",
    ],
    "Pitch": [
        "Pitch/ChordMaker.c5",
        "Pitch/Chorus.c5",
        "Pitch/FreqShift.c5",
        "Pitch/Harmonizer.c5",
        "Pitch/LooperMod.c5",
        "Pitch/RandomAccumulator.c5",
    ],
    "Resonators&Verbs": [
        "Resonators&Verbs/MatrixReverb.c5",
    ],
    "Synthesis": [
        "Synthesis/AdditiveSynth.c5",
        "Synthesis/BucketBrigadeDevice.c5",
        "Synthesis/CrossFreqMod.c5",
        "Synthesis/FrequencyModulation.c5",
        "Synthesis/Pulsar.c5",
        "Synthesis/SpitSideBandSynth.c5",
        "Synthesis/StochGrains2.c5",
        "Synthesis/WaveScanSynth.c5",
    ],
    "Time": [
        "Time/BeatMaker.c5",
        "Time/DelayMod.c5",
        "Time/Granulator.c5",
    ],
}


def _dsp_available():
    if os.environ.get("CECILIA_DSP_TESTS") != "1":
        return False
    try:
        import pyo  # noqa: F401
        return True
    except Exception:
        return False


DSP_AVAILABLE = _dsp_available()


class ShippedModuleCatalogTests(unittest.TestCase):
    """Always-on headless structural, compile, widget, routing-metadata, and preset checks across all shipped modules."""

    @classmethod
    def setUpClass(cls):
        profile = cls.enterClassContext(tempfile.TemporaryDirectory(prefix="cecilia-catalog-tests-"))
        expanduser = os.path.expanduser
        with patch("os.path.expanduser", side_effect=lambda path: profile if path == "~" else expanduser(path)):
            from Resources import CeciliaLib, audio

        cls.modules = sorted(MODULES_ROOT.rglob("*.c5"))
        _, _, cls.file_tree = CeciliaLib.buildFileTree()
        shell = audio.AudioServer.__new__(audio.AudioServer)
        shell.server = audio.Server(audio="manual", duplex=0).boot()
        cls.compiled = {}
        cls.addClassCleanup(shell.server.shutdown)
        cls.addClassCleanup(gc.collect)
        cls.addClassCleanup(cls.compiled.clear)
        for path in cls.modules:
            rel = str(path.relative_to(MODULES_ROOT))
            cls.compiled[rel] = shell.compileModule(str(path), builtin=True)

    def test_all_shipped_modules_match_file_tree_and_compile(self):
        self.assertGreaterEqual(len(self.modules), 91)
        tree_rels = sorted(f"{cat}/{name}" for cat, names in self.file_tree.items() for name in names)
        disk_rels = sorted(str(p.relative_to(MODULES_ROOT)) for p in self.modules)
        self.assertEqual(disk_rels, tree_rels)

        for path in self.modules:
            rel = str(path.relative_to(MODULES_ROOT))
            with self.subTest(module=rel):
                ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                inst = self.compiled[rel]
                self.assertIsNotNone(inst, f"compileModule returned None for {rel}")
                self.assertIsNotNone(inst.module_class)
                self.assertTrue(inst.state.get("interfaceWidgets"))

    def test_corpus_variants_have_separate_stock_modules(self):
        from Resources.MosaiqueSource import SPECTRAL_PAIR, SPECTRAL_SINGLE

        synthesis = ('WaveScanSynth', 'WavetableMorph', 'UltimateWavetable', 'SpectralPad',
                     'SinusoidalNoiseResynth')
        optional_manifest = {'WavetableMorph', 'UltimateWavetable'}
        pure_corpus = set(SPECTRAL_SINGLE) | {'WaveScanSynth', 'SinusoidalNoiseResynth'}
        for category, names in (('Spectral', SPECTRAL_SINGLE + SPECTRAL_PAIR), ('Synthesis', synthesis)):
            for name in names:
                with self.subTest(module=name):
                    stock = self.compiled[f'{category}/{name}.c5']
                    variant = self.compiled[f'Mosaique/Mosaique{name}.c5']
                    self.assertNotIn('manifest', {widget['name'] for widget in stock.interface})
                    manifest = next(widget for widget in variant.interface if widget['name'] == 'manifest')
                    self.assertEqual(manifest['file_type'], 'json')
                    self.assertTrue(manifest['corpus'])
                    self.assertEqual(bool(manifest.get('optional')), name in optional_manifest)
                    input_names = [w['name'] for w in variant.interface if w.get('type') in ('csampler', 'cfilein')]
                    if name in pure_corpus:
                        self.assertEqual(input_names, ['manifest'])
                        self.assertIsNone(variant.metadata)
                    elif name in SPECTRAL_PAIR:
                        popup = next(w for w in variant.interface if w.get('name') == 'corpusinput')
                        self.assertEqual(popup['init'], 'Both')
                    elif name == 'SpectralPad':
                        for slot in ('timbre_a', 'timbre_b'):
                            popup = next(w for w in variant.interface if w.get('name') == slot)
                            self.assertEqual(popup['init'], 'Corpus Slice')

    def test_all_module_interface_widgets_follow_contract(self):
        for rel, inst in self.compiled.items():
            with self.subTest(module=rel):
                widgets = inst.state["interfaceWidgets"]
                seen_names = set()
                for item in widgets:
                    self.assertIsInstance(item, dict)
                    wtype = item.get("type")
                    self.assertIn(wtype, KNOWN_WIDGET_TYPES, f"Unknown widget type {wtype!r} in {rel}")
                    if wtype != "cpoly":
                        name = item.get("name")
                        self.assertTrue(isinstance(name, str) and name, f"Missing widget name in {rel}")
                        self.assertNotIn(name, seen_names, f"Duplicate widget name {name!r} in {rel}")
                        seen_names.add(name)
                    if wtype == "cslider":
                        lo, hi, init = item["min"], item["max"], item["init"]
                        self.assertLess(lo, hi, f"{rel}:{name} min >= max")
                        self.assertTrue(math.isfinite(init))
                        self.assertGreaterEqual(init, lo, f"{rel}:{name} init < min")
                        self.assertLessEqual(init, hi, f"{rel}:{name} init > max")
                    elif wtype == "crange":
                        lo, hi, init = item["min"], item["max"], item["init"]
                        self.assertLess(lo, hi, f"{rel}:{name} min >= max")
                        self.assertEqual(len(init), 2)
                        self.assertLessEqual(lo, init[0])
                        self.assertLessEqual(init[0], init[1])
                        self.assertLessEqual(init[1], hi)
                    elif wtype == "cpopup":
                        vals, init = item["value"], item["init"]
                        self.assertTrue(vals, f"{rel}:{name} empty popup values")
                        valid = init in vals or (isinstance(init, int) and 0 <= init < len(vals))
                        self.assertTrue(valid, f"{rel}:{name} init={init!r} not in {vals!r}")
                    elif wtype == "csplitter":
                        lo, hi, init = item["min"], item["max"], item["init"]
                        self.assertLess(lo, hi)
                        self.assertEqual(list(init), sorted(init))
                        self.assertTrue(all(lo <= v <= hi for v in init))
                    elif wtype == "cfilein":
                        ftype = item.get("file_type", "audio")
                        self.assertIn(ftype, ("audio", "json"))

    def test_all_chain_metadata_declares_valid_inputs(self):
        compatible = 0
        for rel, inst in self.compiled.items():
            if inst.metadata is None:
                continue
            compatible += 1
            with self.subTest(module=rel):
                input_names = {
                    w["name"] for w in inst.state["interfaceWidgets"]
                    if w.get("type") in ("csampler", "cfilein")
                }
                self.assertIn(inst.primary_input, input_names)
                for aux in inst.auxiliary_inputs:
                    self.assertIn(aux, input_names)
                    self.assertNotEqual(aux, inst.primary_input)
        self.assertGreaterEqual(compatible, 35)

    def test_all_shipped_presets_load_cleanly(self):
        from Resources import constants

        total = 0
        with patch.object(constants, "PRESETS_PATH", ROOT / "presets"):
            for path in self.modules:
                mod_name = path.stem
                for preset in list_module_presets(mod_name, include_init=False):
                    total += 1
                    with self.subTest(module=mod_name, preset=preset):
                        data = load_preset_dict(mod_name, preset)
                        self.assertIsInstance(data, dict)
                        self.assertTrue(data, f"Empty preset {mod_name}/{preset}")
        self.assertGreater(total, 50)

    def test_ux_clarity_contracts_across_all_modules(self):
        from types import SimpleNamespace
        from Resources import CeciliaLib, CeciliaPlot, Control

        # 1. Tooltip formatter preserves widget label header, help text, and init-only/optional cues
        tip = CeciliaLib.formatWidgetToolTip(
            "Texture Morph", "0 is mallet, 1 is brush.", "SLIDER\nClick to select.", init_only=True,
        )
        self.assertTrue(tip.startswith("Texture Morph\n"))
        self.assertIn("Init-only", tip)
        self.assertIn("0 is mallet, 1 is brush.", tip)
        self.assertIn("Click to select.", tip)
        self.assertNotIn("\nSLIDER\n", tip)

        opt_tip = CeciliaLib.formatWidgetToolTip("Wavetable A", "", "FILE\nChoose audio.", optional=True)
        self.assertIn("Optional input.", opt_tip)

        # 2. Table X-axis tick scaling helper maps [0, totalTime] to normalized [0, 1] ticks
        canvas = CeciliaPlot.PlotCanvas.__new__(CeciliaPlot.PlotCanvas)
        canvas._logscale = (False, False)
        canvas._xTickScale = 1.0 / 30.0
        canvas._multiples = [(2.0, math.log10(2.0)), (5.0, math.log10(5.0))]
        canvas._useScientificNotation = False
        ticks = canvas._xticks(0.0, 30.0)
        self.assertTrue(ticks)
        self.assertAlmostEqual(ticks[0][0], 0.0, places=5)
        self.assertAlmostEqual(ticks[-1][0], 30.0, places=5)
        self.assertEqual(ticks[-1][1].strip(), "1.0")

        # 3. Hybrid Mosaïque pair inputs update corpus-replaced indicators from corpusinput
        states = {}
        class _FakeInput:
            def __init__(self, name):
                self.name = name
            def setCorpusReplaced(self, flag):
                states[self.name] = flag
        fake_mod = SimpleNamespace(
            path="Resources/modules/Mosaique/MosaiqueCrossSynth.c5",
            inputs=SimpleNamespace(cfileinList=[_FakeInput("snd1"), _FakeInput("snd2"), _FakeInput("manifest")]),
            state={"userTogglePopups": [SimpleNamespace(getName=lambda: "corpusinput", getValue=lambda: 2)]},
        )
        Control.refreshCorpusReplacedInputs(fake_mod)
        self.assertEqual(states, {"snd1": True, "snd2": True})
        fake_mod.state["userTogglePopups"] = [SimpleNamespace(getName=lambda: "corpusinput", getValue=lambda: 1)]
        Control.refreshCorpusReplacedInputs(fake_mod)
        self.assertEqual(states, {"snd1": False, "snd2": True})

        # 4. Module-level clarity invariants across all 109 shipped modules
        deprecated_units = {"db", "secs", "s", "cnts", "cts", "st"}
        for rel, inst in self.compiled.items():
            with self.subTest(module=rel):
                doc = inst.module_class.__doc__ or ""
                self.assertNotIn("Polyphony Spread", doc, f"Stale Polyphony Spread doc in {rel}")
                widgets = inst.state["interfaceWidgets"]
                inputs = [w for w in widgets if w["type"] in ("csampler", "cfilein")]
                if len(inputs) > 1:
                    for inp in inputs:
                        self.assertNotEqual(inp.get("label"), "Audio", f"Generic Audio label in multi-input {rel}")
                half_count = 0
                for w in widgets:
                    wt = w["type"]
                    lbl = w.get("label", "")
                    self.assertNotIn("discreet", lbl.lower(), f"Misspelled label {lbl!r} in {rel}")
                    if wt in ("cslider", "crange", "csplitter"):
                        unit = w.get("unit", "")
                        self.assertNotIn(unit, deprecated_units, f"Non-standard unit {unit!r} in {rel}:{w['name']}")
                        if unit == "%":
                            self.assertGreater(w["max"], 1.0, f"0..1 slider using % unit in {rel}:{w['name']}")
                        if w.get("half"):
                            half_count += 1
                    elif wt == "cgen":
                        self.assertTrue(w.get("help", "").strip(), f"Missing cgen help hint in {rel}:{w['name']}")
                self.assertEqual(half_count % 2, 0, f"Odd half=True slider count ({half_count}) in {rel}")


@unittest.skipUnless(DSP_AVAILABLE, "Requires CECILIA_DSP_TESTS=1 and pyo")
class UncoveredShippedModulesAudioTests(unittest.TestCase):
    """Headless DSP single-pass, chunked-parity, and control-response tests for all 35 previously untested modules."""

    SR = 44100
    CHANNELS = 2
    # Chunks require at least two one-second segments in this configuration.
    FRAMES = int(2.25 * SR) + 17
    TOLERANCE = 2e-6

    @classmethod
    def setUpClass(cls):
        cls.work = cls.enterClassContext(tempfile.TemporaryDirectory(prefix="cec_shipped_dsp_"))
        t = np.arange(cls.FRAMES, dtype=np.float64) / cls.SR
        # Rich two-channel harmonic signal with an early transient burst for delay/reverb/gate modules
        sig = np.array([
            0.22 * np.sin(2 * np.pi * 220.0 * t) + 0.12 * np.sin(2 * np.pi * 660.0 * t) + 0.08 * np.sin(2 * np.pi * 1760.0 * t),
            0.22 * np.sin(2 * np.pi * 330.0 * t) + 0.12 * np.sin(2 * np.pi * 990.0 * t) + 0.08 * np.sin(2 * np.pi * 2200.0 * t),
        ])
        sig[:, cls.FRAMES // 2 - 11] += 0.35
        sig[:, cls.FRAMES // 2 + 5] -= 0.35
        cls.source_wav = os.path.join(cls.work, "source.wav")
        _write_wav_float32(sig, cls.source_wav, cls.SR)

        # Short impulse followed by silence for reverb-tail / delay-echo tests
        imp = np.zeros_like(sig)
        imp_t = np.arange(int(0.05 * cls.SR)) / cls.SR
        burst = 0.5 * np.sin(2 * np.pi * 440.0 * imp_t) * np.hanning(len(imp_t))
        imp[0, :len(burst)] = burst
        imp[1, :len(burst)] = burst
        cls.impulse_wav = os.path.join(cls.work, "impulse.wav")
        _write_wav_float32(imp, cls.impulse_wav, cls.SR)

        # Clean 440 Hz sine for exact frequency-shift peak verification
        tone = np.tile(0.35 * np.sin(2 * np.pi * 440.0 * t), (2, 1))
        cls.sine_wav = os.path.join(cls.work, "sine440.wav")
        _write_wav_float32(tone, cls.sine_wav, cls.SR)

    def _snapshot(self, rel, sound=None, sliders=None, popups=None, frames=None):
        nframes = frames or self.FRAMES
        snap = snapshot(MODULES_ROOT / rel, sound or self.source_wav)
        snap["output"].update(totalTime=nframes / self.SR, nchnls=self.CHANNELS, gainSlider=-3.0)
        controls = snap["modules"][0]["settings"]
        controls["userSliders"].update(sliders or {})
        controls["userTogglePopups"].update(popups or {})
        return snap

    def _render(self, snap, label, mode="single", frames=None):
        nframes = frames or self.FRAMES
        out = os.path.join(self.work, f"{label}_{mode}.wav")
        settings = RenderSettings(
            sr=self.SR, nchnls=self.CHANNELS, buffersize=256, num_threads=2,
            accel_mode=mode, global_fade=0.005, samp_size=3, crossfade=0.05,
        )
        job = RenderJob(label, label, out, snap)
        statuses = []
        manager = OfflineRenderManager(settings, on_job_update=lambda _, updated: statuses.append(updated.status))
        summary = manager.run_blocking([job])
        self.assertEqual((summary.completed, summary.failed), (1, 0), f"{label} ({mode}): {job.error or job.status}")
        expected_status = "Stitching chunks" if mode == "chunks" else "Rendering"
        self.assertIn(expected_status, statuses, f"{label} ({mode}) render stages: {statuses}")
        data = _read_wav_float64(out)
        self.assertIsNotNone(data)
        self.assertEqual(data.shape, (self.CHANNELS, nframes))
        self.assertTrue(np.isfinite(data).all(), f"Non-finite audio in {label} ({mode})")
        return data

    def _assert_single_and_chunked(self, rel, sliders=None):
        slug = Path(rel).stem
        snap = self._snapshot(rel, sliders=sliders)
        single = self._render(snap, slug, mode="single")
        chunked = self._render(snap, slug, mode="chunks")
        self.assertGreater(float(np.max(np.abs(single))), 1e-5, f"{rel} produced silent output")
        diff = float(np.max(np.abs(single - chunked)))
        self.assertLessEqual(diff, self.TOLERANCE, f"{rel} single/chunk mismatch {diff}")
        return single

    def test_dynamics_modules(self):
        for rel in UNCOVERED_BY_CATEGORY["Dynamics"]:
            with self.subTest(module=rel):
                self._assert_single_and_chunked(rel)

        # DynamicsProcessor should reduce output RMS when compressed harder (8:1 ratio = index 6, lower threshold)
        loud = self._render(self._snapshot("Dynamics/DynamicsProcessor.c5", sliders={
            "compthresh": [-0.5, 0, None, 1], "inputgain": [6.0, 0, None, 1],
        }, popups={"compratio": 6}), "dyn_uncomp")
        squashed = self._render(self._snapshot("Dynamics/DynamicsProcessor.c5", sliders={
            "compthresh": [-45.0, 0, None, 1], "inputgain": [6.0, 0, None, 1],
        }, popups={"compratio": 6}), "dyn_comp")
        self.assertLess(float(np.sqrt(np.mean(squashed ** 2))), float(np.sqrt(np.mean(loud ** 2))))

    def test_filter_modules(self):
        for rel in UNCOVERED_BY_CATEGORY["Filters"]:
            with self.subTest(module=rel):
                self._assert_single_and_chunked(rel)

        # ParamEQ boost vs cut at 660 Hz should noticeably change signal energy
        eq_cut = self._render(self._snapshot("Filters/ParamEQ.c5", sliders={
            "freq1": [660.0, 0, None, 1], "freq1gain": [-24.0, 0, None, 1], "freq1q": [2.0, 0, None, 1],
        }), "eq_cut")
        eq_boost = self._render(self._snapshot("Filters/ParamEQ.c5", sliders={
            "freq1": [660.0, 0, None, 1], "freq1gain": [18.0, 0, None, 1], "freq1q": [2.0, 0, None, 1],
        }), "eq_boost")
        self.assertGreater(float(np.sqrt(np.mean(eq_boost ** 2))), float(np.sqrt(np.mean(eq_cut ** 2))) * 1.3)

        # Binaural hard-left vs hard-right azimuth should flip interaural channel dominance
        left = self._render(self._snapshot("Filters/Binaural.c5", sliders={
            "azimuth": [-90.0, 0, None, 1], "elevation": [0.0, 0, None, 1],
        }), "bin_left")
        right = self._render(self._snapshot("Filters/Binaural.c5", sliders={
            "azimuth": [90.0, 0, None, 1], "elevation": [0.0, 0, None, 1],
        }), "bin_right")
        self.assertGreater(float(np.linalg.norm(left - right)), 0.1 * float(np.linalg.norm(left)))

    def test_multiband_modules(self):
        for rel in UNCOVERED_BY_CATEGORY["Multiband"]:
            with self.subTest(module=rel):
                sliders = None
                if Path(rel).stem == "MultiBandGate":
                    sliders = {f"thresh{i}": [-80.0, 0, None, 1] for i in range(1, 5)}
                self._assert_single_and_chunked(rel, sliders=sliders)

    def test_pitch_modules(self):
        for rel in UNCOVERED_BY_CATEGORY["Pitch"]:
            with self.subTest(module=rel):
                self._assert_single_and_chunked(rel)

        # FreqShift positive vs negative shift on a 440 Hz sine should move the spectral peak
        up = self._render(self._snapshot("Pitch/FreqShift.c5", sound=self.sine_wav, sliders={
            "shift1": [400.0, 0, None, 1], "shift2": [400.0, 0, None, 1], "drywet": [1.0, 0, None, 1],
        }), "fshift_up")
        down = self._render(self._snapshot("Pitch/FreqShift.c5", sound=self.sine_wav, sliders={
            "shift1": [-200.0, 0, None, 1], "shift2": [-200.0, 0, None, 1], "drywet": [1.0, 0, None, 1],
        }), "fshift_down")
        freqs = np.fft.rfftfreq(up.shape[1], 1 / self.SR)
        peak_up = float(freqs[int(np.argmax(np.abs(np.fft.rfft(up[0]))))])
        peak_down = float(freqs[int(np.argmax(np.abs(np.fft.rfft(down[0]))))])
        self.assertAlmostEqual(peak_up, 840.0, delta=15.0)
        self.assertAlmostEqual(peak_down, 240.0, delta=15.0)

    def test_resonator_and_reverb_modules(self):
        for rel in UNCOVERED_BY_CATEGORY["Resonators&Verbs"]:
            with self.subTest(module=rel):
                self._assert_single_and_chunked(rel)

        # MatrixReverb should sustain an audible tail well after a 50 ms impulse ends
        tail_frames = int(0.8 * self.SR)
        reverb = self._render(self._snapshot(
            "Resonators&Verbs/MatrixReverb.c5",
            sound=self.impulse_wav,
            sliders={"liveness": [0.9, 0, None, 1], "balance": [1.0, 0, None, 1]},
            frames=tail_frames,
        ), "mreverb_tail", frames=tail_frames)
        tail_rms = float(np.sqrt(np.mean(reverb[:, int(0.35 * self.SR):int(0.70 * self.SR)] ** 2)))
        self.assertGreater(tail_rms, 1e-4)

    def test_synthesis_modules(self):
        for rel in UNCOVERED_BY_CATEGORY["Synthesis"]:
            with self.subTest(module=rel):
                self._assert_single_and_chunked(rel)

        # FrequencyModulation: higher modulation index spreads energy to higher frequencies
        low_idx = self._render(self._snapshot("Synthesis/FrequencyModulation.c5", sliders={
            "carrier": [220.0, 0, None, 1], "ratio": [2.0, 0, None, 1], "index": [0.0, 0, None, 1],
        }), "fm_low_idx")
        high_idx = self._render(self._snapshot("Synthesis/FrequencyModulation.c5", sliders={
            "carrier": [220.0, 0, None, 1], "ratio": [2.0, 0, None, 1], "index": [12.0, 0, None, 1],
        }), "fm_high_idx")
        freqs = np.fft.rfftfreq(low_idx.shape[1], 1 / self.SR)
        s_lo = np.abs(np.fft.rfft(low_idx[0]))
        s_hi = np.abs(np.fft.rfft(high_idx[0]))
        c_lo = float(np.sum(freqs * s_lo) / np.sum(s_lo))
        c_hi = float(np.sum(freqs * s_hi) / np.sum(s_hi))
        self.assertGreater(c_hi, c_lo + 400.0)

    def test_time_modules(self):
        for rel in UNCOVERED_BY_CATEGORY["Time"]:
            with self.subTest(module=rel):
                self._assert_single_and_chunked(rel)

        # DelayMod should produce delayed energy after a 50 ms impulse
        delay_frames = int(0.6 * self.SR)
        delayed = self._render(self._snapshot(
            "Time/DelayMod.c5",
            sound=self.impulse_wav,
            sliders={"dell": [0.2, 0, None, 1], "delr": [0.25, 0, None, 1], "depthl": [0.001, 0, None, 1], "depthr": [0.001, 0, None, 1]},
            frames=delay_frames,
        ), "delaymod_echo", frames=delay_frames)
        echo_peak = float(np.max(np.abs(delayed[:, int(0.18 * self.SR):int(0.35 * self.SR)])))
        self.assertGreater(echo_peak, 1e-3)


if __name__ == "__main__":
    unittest.main()
