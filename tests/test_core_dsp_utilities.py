"""Unit tests for core non-GUI DSP and utility modules under Resources/."""

import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np

from Resources import API_interface, Drunk, Grapher_parser, SinusoidalAnalysis, Spatial
from Resources.AudioFileIO import AudioWriter


def setUpModule():
    global PhysicalModeling
    profile = tempfile.TemporaryDirectory(prefix="cecilia-core-tests-")
    unittest.addModuleCleanup(profile.cleanup)
    expanduser = os.path.expanduser
    with patch("os.path.expanduser", side_effect=lambda path: profile.name if path == "~" else expanduser(path)):
        from Resources import PhysicalModeling


def _dsp_available():
    if os.environ.get("CECILIA_DSP_TESTS") != "1":
        return False
    try:
        import pyo  # noqa: F401
        return True
    except Exception:
        return False


DSP_AVAILABLE = _dsp_available()


class APIInterfaceTests(unittest.TestCase):
    def test_cfilein_audio_json_corpus_and_validation(self):
        audio_slot = API_interface.cfilein(name="snd", label="Sound", help="Input")
        self.assertEqual(audio_slot, {"type": "cfilein", "name": "snd", "label": "Sound", "help": "Input"})

        optional_slot = API_interface.cfilein(name="opt", optional=True, file_only=True)
        self.assertTrue(optional_slot["optional"])
        self.assertTrue(optional_slot["file_only"])
        self.assertNotIn("file_type", optional_slot)

        json_slot = API_interface.cfilein(name="manifest", file_type="json", corpus=True)
        self.assertEqual(json_slot["file_type"], "json")
        self.assertTrue(json_slot["file_only"])
        self.assertTrue(json_slot["corpus"])

        with self.assertRaises(ValueError):
            API_interface.cfilein(name="bad", file_type="xml")
        with self.assertRaises(ValueError):
            API_interface.cfilein(name="bad_corpus", file_type="audio", corpus=True)

    def test_widget_builders_return_expected_schemas(self):
        sampler = API_interface.csampler(name="snd", label="Source")
        self.assertEqual(sampler["type"], "csampler")
        self.assertEqual(sampler["name"], "snd")

        slider = API_interface.cslider(name="freq", label="Freq", min=20, max=2000, init=440, rel="log", unit="Hz")
        self.assertEqual(slider["type"], "cslider")
        self.assertEqual((slider["min"], slider["max"], slider["init"], slider["rel"]), (20, 2000, 440, "log"))

        rng = API_interface.crange(name="span", min=10, max=100, init=[20, 80])
        self.assertEqual(rng["type"], "crange")
        self.assertEqual(rng["init"], [20, 80])

        splitter = API_interface.csplitter(name="xover", min=20, max=16000, init=[200, 1000, 4000])
        self.assertEqual(splitter["type"], "csplitter")
        self.assertEqual(splitter["init"], [200, 1000, 4000])

        popup = API_interface.cpopup(name="mode", value=["A", "B"], init="B", rate="i")
        self.assertEqual(popup["type"], "cpopup")
        self.assertEqual((popup["value"], popup["init"], popup["rate"]), (["A", "B"], "B", "i"))

        toggle = API_interface.ctoggle(name="hold", init=False)
        self.assertEqual((toggle["type"], toggle["init"]), ("ctoggle", False))

        button = API_interface.cbutton(name="trig", label="Go")
        self.assertEqual((button["type"], button["name"]), ("cbutton", "trig"))

        graph = API_interface.cgraph(name="env", func=[(0, 0), (1, 1)], col="blue")
        self.assertEqual((graph["type"], graph["name"]), ("cgraph", "env"))

        gen = API_interface.cgen(name="harm", init=[1.0, 0.5])
        self.assertEqual((gen["type"], gen["init"]), ("cgen", [1.0, 0.5]))

        poly = API_interface.cpoly(min=1, max=8, init=2)
        self.assertEqual((poly["type"], poly["min"], poly["max"], poly["init"]), ("cpoly", 1, 8, 2))


class PhysicalModelingTests(unittest.TestCase):
    def test_materials_have_consistent_positive_modes(self):
        self.assertGreaterEqual(len(PhysicalModeling.MATERIALS), 4)
        mode_counts = set()
        for name, modes in PhysicalModeling.MATERIALS.items():
            mode_counts.add(len(modes))
            for ratio, level, decay in modes:
                self.assertGreater(ratio, 0, f"{name} ratio must be positive")
                self.assertGreater(level, 0, f"{name} level must be positive")
                self.assertGreater(decay, 0, f"{name} decay must be positive")
        self.assertEqual(len(mode_counts), 1, "All materials must share the same mode count for morphing")

    def test_ring_modes_physics_invariants(self):
        for s_name, stiffness in PhysicalModeling.RING_STIFFNESS.items():
            for d_name, damping in PhysicalModeling.RING_DAMPING.items():
                for exc in PhysicalModeling.RING_EXCITATION:
                    omega, shape = PhysicalModeling.ring_modes(stiffness, damping, exc)
                    self.assertEqual(len(omega), PhysicalModeling.RING_NODES // 2 + 1)
                    self.assertEqual(len(shape), len(omega))
                    self.assertTrue(np.isfinite(omega).all(), f"Non-finite omega for {s_name}/{d_name}/{exc}")
                    self.assertTrue(np.all(omega > 0), f"Non-positive omega for {s_name}/{d_name}/{exc}")
                    self.assertEqual(shape[0], 0, "DC mode must be zeroed")
                    self.assertGreater(float(np.max(np.abs(shape[1:]))), 0)

        omega_flex, _ = PhysicalModeling.ring_modes(
            PhysicalModeling.RING_STIFFNESS["Flexible"], PhysicalModeling.RING_DAMPING["Medium"], "Point"
        )
        omega_rigid, _ = PhysicalModeling.ring_modes(
            PhysicalModeling.RING_STIFFNESS["Rigid"], PhysicalModeling.RING_DAMPING["Medium"], "Point"
        )
        self.assertGreater(float(omega_rigid[-1]), float(omega_flex[-1]))

        omega_light, _ = PhysicalModeling.ring_modes(
            PhysicalModeling.RING_STIFFNESS["Balanced"], PhysicalModeling.RING_DAMPING["Light"], "Point"
        )
        omega_heavy, _ = PhysicalModeling.ring_modes(
            PhysicalModeling.RING_STIFFNESS["Balanced"], PhysicalModeling.RING_DAMPING["Heavy"], "Point"
        )
        self.assertGreater(float(omega_light[0]), float(omega_heavy[0]))

        _, shape_point = PhysicalModeling.ring_modes(8, 1.6, "Point")
        _, shape_double = PhysicalModeling.ring_modes(8, 1.6, "Double Strike")
        self.assertGreater(float(np.linalg.norm(shape_point - shape_double)), 1e-3)

    def test_control_builders_have_valid_bounds(self):
        controls = [
            PhysicalModeling.frequency_control(220),
            PhysicalModeling.mix_control(),
            *PhysicalModeling.band_controls(),
            *PhysicalModeling.string_controls(),
            *PhysicalModeling.material_controls(),
            *PhysicalModeling.ring_controls(),
        ]
        for ctrl in controls:
            if ctrl["type"] == "cslider":
                self.assertLess(ctrl["min"], ctrl["max"])
                self.assertLessEqual(ctrl["min"], ctrl["init"])
                self.assertLessEqual(ctrl["init"], ctrl["max"])
            elif ctrl["type"] == "cpopup":
                self.assertIn(ctrl["init"], ctrl["value"])


class SinusoidalAnalysisTests(unittest.TestCase):
    def test_spectral_peaks_and_partial_subtraction_on_fractional_sine(self):
        size = 2048
        bin_pos = 37.35
        amplitude = 0.6
        t = np.arange(size)
        window = 0.5 - 0.5 * np.cos(2 * np.pi * t / size)
        signal = amplitude * np.cos(2 * np.pi * bin_pos * t / size + 0.4)
        spectrum = np.fft.rfft(signal * window)

        peaks, fractional = SinusoidalAnalysis._spectral_peaks(spectrum, maximum=4)
        self.assertEqual(len(peaks), 1)
        self.assertAlmostEqual(float(fractional[0]), bin_pos, delta=0.05)

        strength, residual = SinusoidalAnalysis._subtract_partials(spectrum, peaks, fractional, size)
        self.assertAlmostEqual(float(strength[0]), amplitude, delta=0.02)
        orig_power = float(np.sum(np.abs(spectrum) ** 2))
        res_power = float(np.sum(np.abs(residual) ** 2))
        self.assertLess(res_power / orig_power, 1e-3)

    def test_match_tracks_continues_close_peaks_and_assigns_new_ones(self):
        previous = np.array([10.0, 50.0, 1.0, 1.0])
        active = np.array([True, True, False, False])
        available = np.array([False, False, True, True])
        peaks = np.array([50.4, 10.2, 95.0])

        assigned = SinusoidalAnalysis._match_tracks(peaks, previous, active, available)
        self.assertEqual(int(assigned[0]), 1)
        self.assertEqual(int(assigned[1]), 0)
        self.assertEqual(int(assigned[2]), 2)
        self.assertEqual(int(assigned[3]), -1)

    def test_analyze_recording_separates_tones_from_noise_and_validates_offset(self):
        sr = 44100
        frames = sr // 2
        t = np.arange(frames) / sr
        with tempfile.TemporaryDirectory(prefix="cec_sinusoidal_") as tmp:
            tone_path = Path(tmp) / "tone.wav"
            tone = (0.5 * np.sin(2 * np.pi * 440.0 * t) + 0.25 * np.sin(2 * np.pi * 1320.0 * t))[:, None]
            with AudioWriter(tone_path, sr, 1, frames) as writer:
                writer.write(tone)

            analysis = SinusoidalAnalysis.analyze_recording(
                str(tone_path), offset=0.0, seconds=0.5, size=2048, tracks=8, output_rate=sr
            )
            self.assertEqual(analysis.frequencies.shape[0], 8)
            self.assertEqual(analysis.amplitudes.shape, analysis.frequencies.shape)
            self.assertEqual(analysis.noise_rms.shape[1], analysis.frequencies.shape[1])
            self.assertTrue(np.all(np.diff(analysis.band_edges) > 0))
            self.assertAlmostEqual(analysis.duration, 0.5, places=3)

            # Mid-file frame should recover both 440 Hz and 1320 Hz with tiny noise residual
            mid = analysis.frequencies.shape[1] // 2
            active_freqs = analysis.frequencies[:, mid][analysis.amplitudes[:, mid] > 0.1]
            self.assertTrue(any(abs(f - 440.0) < 5.0 for f in active_freqs), f"440 Hz missing: {active_freqs}")
            self.assertTrue(any(abs(f - 1320.0) < 8.0 for f in active_freqs), f"1320 Hz missing: {active_freqs}")
            self.assertLess(float(np.max(analysis.noise_rms[:, mid])), 0.05)

            # Pure noise recording should populate broadband noise_rms
            noise_path = Path(tmp) / "noise.wav"
            rng = np.random.default_rng(42)
            noise = rng.uniform(-0.35, 0.35, (frames, 1))
            with AudioWriter(noise_path, sr, 1, frames) as writer:
                writer.write(noise)

            noise_analysis = SinusoidalAnalysis.analyze_recording(
                str(noise_path), offset=0.0, seconds=0.5, size=2048, tracks=8, output_rate=sr
            )
            self.assertGreater(float(np.mean(noise_analysis.noise_rms)), 0.02)

            # Offset past end of file raises ValueError
            with self.assertRaises(ValueError):
                SinusoidalAnalysis.analyze_recording(
                    str(tone_path), offset=1.0, seconds=0.2, size=2048, tracks=4, output_rate=sr
                )

    def test_parallel_analysis_is_bit_exact_with_single_threaded(self):
        from unittest.mock import patch
        from Resources.AudioFileIO import AudioWriter

        sr = 44100
        frames = sr * 2
        t = np.arange(frames) / sr
        rng = np.random.default_rng(19)
        sig = (0.35 * np.sin(2 * np.pi * 330.0 * t)
               + 0.20 * np.sin(2 * np.pi * 990.0 * t)
               + 0.05 * rng.standard_normal(frames))[:, None]
        with tempfile.TemporaryDirectory(prefix="cec_sin_par_") as tmp:
            path = Path(tmp) / "mix.wav"
            with AudioWriter(path, sr, 1, frames) as writer:
                writer.write(sig)
            with patch.object(os, "cpu_count", return_value=1):
                seq = SinusoidalAnalysis.analyze_recording(str(path), 0.0, 2.0, 2048, 12, sr)
            with patch.object(os, "cpu_count", return_value=2):
                par = SinusoidalAnalysis.analyze_recording(str(path), 0.0, 2.0, 2048, 12, sr)
            self.assertEqual(par.frequencies.tobytes(), seq.frequencies.tobytes())
            self.assertEqual(par.amplitudes.tobytes(), seq.amplitudes.tobytes())
            self.assertEqual(par.noise_rms.tobytes(), seq.noise_rms.tobytes())
            self.assertEqual(par.duration, seq.duration)

    def test_audio_file_io_zero_alloc_pcm_and_peak_are_byte_exact(self):
        from Resources.AudioFileIO import AudioReader, AudioWriter, audio_peak

        sr = 44100
        rng = np.random.default_rng(55)
        data = np.clip(rng.standard_normal((sr // 2, 2)) * 0.45, -1.2, 1.2)
        with tempfile.TemporaryDirectory(prefix="cec_audio_io_") as tmp:
            for stype, bits in ((0, 16), (1, 24), (2, 32)):
                out = Path(tmp) / f"pcm_{bits}.wav"
                with AudioWriter(out, sr, 2, len(data), 0, stype) as writer:
                    for pos in range(0, len(data), 4096):
                        writer.write(data[pos:pos + 4096])
                scale = 2 ** (bits - 1)
                ref = np.clip(np.rint(data * scale), -scale, scale - 1).astype("<i4")
                if bits == 16:
                    expected = ref.astype("<i2").tobytes()
                elif bits == 24:
                    expected = ref.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
                else:
                    expected = ref.tobytes()
                self.assertEqual(out.read_bytes()[44:], expected)
            f32 = Path(tmp) / "f32.wav"
            with AudioWriter(f32, sr, 2, len(data), 0, 3) as writer:
                writer.write(data)
            self.assertAlmostEqual(audio_peak(f32), float(np.max(np.abs(data.astype(np.float32)))), places=6)
            with AudioReader(f32) as reader:
                chunks = [blk.copy() for blk in reader.blocks(reuse_buffer=True)]
            self.assertEqual(float(np.max(np.abs(np.vstack(chunks) - data.astype(np.float32)))), 0.0)


class DrunkGeneratorTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(random.setstate, random.getstate())

    def test_drunk_bounds_step_limit_and_no_repeat_when_negative(self):
        random.seed(12345)
        gen = Drunk.Drunk(10, 20)
        gen.setLastValue(15)
        prev = 15
        for _ in range(200):
            val = gen.next(maxStepSize=-3)
            self.assertGreaterEqual(val, 10)
            self.assertLessEqual(val, 20)
            self.assertNotEqual(val, prev, "Negative maxStepSize must forbid consecutive repeats")
            self.assertLessEqual(abs(val - prev), 3)
            prev = val

        # Out-of-bounds recovery returns within [minValue, maxValue]
        gen.setLastValue(99)
        recovered = gen.next(maxStepSize=2)
        self.assertGreaterEqual(recovered, 10)
        self.assertLessEqual(recovered, 20)

    def test_drone_repeater_and_loopseg_stay_within_bounds(self):
        random.seed(67890)
        for cls in (Drunk.DroneAndJump, Drunk.Repeater, Drunk.Loopseg):
            with self.subTest(generator=cls.__name__):
                gen = cls(0, 12)
                gen.setLastValue(6)
                values = [gen.next(maxStepSize=-2) for _ in range(150)]
                self.assertTrue(all(0 <= v <= 12 for v in values))
                self.assertGreater(len(set(values)), 1)


class GrapherParserTests(unittest.TestCase):
    def test_rejects_non_after_effects_text(self):
        self.assertIsNone(Grapher_parser.import_after_effects_automation("Not an AE export\n0\t1\n"))

    def test_imports_percent_degrees_and_custom_units(self):
        ae_percent = (
            "Adobe After Effects 8.0 Keyframe Data\n"
            "\n"
            "\tUnits Per Second\t30\n"
            "\tFrame\tpercent\n"
            "\t15\t25\n"
            "\t30\t75\n"
            "\t60\t100\n"
            "End of Keyframe Data\n"
        )
        parsed = Grapher_parser.import_after_effects_automation(ae_percent)
        self.assertIsNotNone(parsed)
        self.assertFalse(parsed["curved"])
        # Non-zero starting frame should prepend a t=0.0 point with the initial value
        self.assertEqual(parsed["data"][0], [0.0, 0.25])
        self.assertAlmostEqual(parsed["data"][1][0], 0.25)
        self.assertAlmostEqual(parsed["data"][2][0], 0.5)
        self.assertAlmostEqual(parsed["data"][2][1], 0.75)
        self.assertEqual(parsed["data"][-1], [1.0, 1.0])

        ae_degrees = (
            "Adobe After Effects 8.0 Keyframe Data\n"
            "\tUnits Per Second\t24\n"
            "\tFrame\tdegrees\n"
            "\t0\t-360\n"
            "\t24\t0\n"
            "\t48\t360\n"
            "End of Keyframe Data\n"
        )
        deg = Grapher_parser.import_after_effects_automation(ae_degrees)
        self.assertEqual(deg["data"], [[0.0, 0.0], [0.5, 0.5], [1.0, 1.0]])

        ae_custom = (
            "Adobe After Effects 8.0 Keyframe Data\n"
            "\tUnits Per Second\t25\n"
            "\tFrame\tpixels\n"
            "\t0\t10\n"
            "\t25\t20\n"
            "\t50\t30\n"
            "End of Keyframe Data\n"
        )
        custom = Grapher_parser.import_after_effects_automation(ae_custom)
        self.assertEqual(custom["data"], [[0.0, 0.0], [0.5, 0.5], [1.0, 1.0]])


@unittest.skipUnless(DSP_AVAILABLE, "Requires CECILIA_DSP_TESTS=1 and pyo")
class SpatialNativeTests(unittest.TestCase):
    def test_rotate_channels_mono_passthrough_and_cyclic_shift(self):
        from Resources.audio import Server, Sig, DataTable, TableRec

        sr = 44100
        srv = Server(sr=sr, nchnls=4, buffersize=256, duplex=0, audio="offline").boot()
        try:
            mono = Sig(0.5)
            self.assertIs(Spatial.rotate_channels(mono, position=0.25, rate=0), mono)

            # Distinct constant value per channel: [0.1, 0.2, 0.3, 0.4]
            source = Sig([0.1, 0.2, 0.3, 0.4])
            # position=0.25 shifts channel k -> (k + 1) % 4 (output ch i reads input (i - 1) % 4)
            rotated = Spatial.rotate_channels(source, position=Sig(0.25), rate=Sig(0))
            table = DataTable(size=256, chnls=4)
            rec = TableRec(rotated, table=table).play()
            with tempfile.TemporaryDirectory(prefix="cec_spatial_") as tmp:
                srv.recordOptions(dur=256 / sr, filename=str(Path(tmp) / "out.wav"), fileformat=0, sampletype=3)
                srv.start()
            all_ch = table.getTable(all=True)
            samples = np.array([all_ch[ch][-1] for ch in range(4)])
            # Offset = -1 -> indices = [3, 0, 1, 2] -> outputs [0.4, 0.1, 0.2, 0.3]
            np.testing.assert_allclose(samples, [0.4, 0.1, 0.2, 0.3], atol=1e-5)
            rec = None
            table = None
            rotated = None
            source = None
            mono = None
        finally:
            if srv.getIsStarted():
                srv.stop()
            if srv.getIsBooted():
                srv.shutdown()


@unittest.skipUnless(DSP_AVAILABLE, 'Requires pyo')
class TeardownTests(unittest.TestCase):
    def test_dead_proxy_does_not_interrupt_matrix_retention(self):
        import weakref
        from types import SimpleNamespace
        from Resources import audio

        target = type('Target', (), {})()
        proxy = weakref.proxy(target)
        del target
        shell = SimpleNamespace(spectrum=None, output=None, pluginObjs=[None]*audio.NUM_OF_PLUGINS)
        with patch.object(audio.gc, 'get_objects', return_value=[proxy]), \
             patch.object(audio.CeciliaLib, 'session', SimpleNamespace(modules=[])):
            audio.AudioServer.cleanup_module(shell)


if __name__ == "__main__":
    unittest.main()
