"""Regression tests for offline export preflight validation and headless Variables import."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
from Resources.AudioFileIO import AudioWriter
from Resources.OfflineRender import OfflineRenderManager, RenderJob, RenderSettings


def _minimal_snapshot(duration=0.2, nchnls=16):
    mod_path = os.path.join(ROOT, "Resources", "modules", "Dynamics", "Distortion.c5")
    return {
        "source_id": "m1",
        "source_ids": ["m1"],
        "connections": [],
        "output_connections": ["m1"],
        "positions": {"m1": [40, 40]},
        "muted_ids": [],
        "selected_id": "m1",
        "view": "graph",
        "modules": [
            {
                "id": "m1",
                "module_path": mod_path,
                "builtin": True,
                "preset": "init",
                "settings": {
                    "userInputs": {"snd": {"path": "", "offsnd": 0, "nchnlssnd": nchnls}},
                    "userSliders": {},
                    "userTogglePopups": {},
                    "userGraph": {},
                },
            }
        ],
        "output": {
            "totalTime": duration,
            "nchnls": nchnls,
            "gainSlider": 0.0,
            "audioFileType": "wav",
            "sampSize": 3,
            "output_path": "",
            "startOffset": 0.0,
            "plugins": {},
            "userGraph": {},
        },
    }


class PreflightAndHeadlessTests(unittest.TestCase):
    def test_riff_boundary_includes_float_peak_chunk_and_padding(self):
        from Resources.AudioFileIO import validate_audio_export

        for channels in (1, 2, 16, 64):
            for subtype, width in enumerate((2, 3, 4, 4, 8)):
                with self.subTest(channels=channels, subtype=subtype):
                    overhead = 36 if subtype < 3 else 64 + 8 * channels
                    last = (0xfffffffe - overhead) // (channels * width)
                    validate_audio_export(0, subtype, channels, last)
                    with self.assertRaisesRegex(ValueError, "RIFF"):
                        validate_audio_export(0, subtype, channels, last + 1)

    def test_normalized_pcm_preflights_larger_float_stage(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = RenderSettings(sr=192000, nchnls=64, audio_file_type="wav",
                                      samp_size=0, normalize=True, num_threads=1, accel_mode="single")
            job = RenderJob("stage", "Stage", os.path.join(folder, "out.wav"),
                            _minimal_snapshot(duration=100, nchnls=64))
            with patch("Resources.OfflineRender._WorkerPool.submit_task") as submit:
                OfflineRenderManager(settings).run_blocking([job])
                submit.assert_not_called()
            self.assertIn("staging WAV", job.error)

    def test_variables_import_tolerates_none_default_audio_devices(self):
        script = (
            "import pyo, sys\n"
            "pyo.pa_get_default_devices_from_host = lambda host: (None, None)\n"
            "import Resources.Variables as V\n"
            "assert V.CeciliaVar['audioInput'] == 0, V.CeciliaVar['audioInput']\n"
            "assert V.CeciliaVar['audioOutput'] == 0, V.CeciliaVar['audioOutput']\n"
            "print('OK')\n"
        )
        env = dict(os.environ)
        env.pop("CECILIA_OFFLINE_WORKER", None)
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("OK", proc.stdout)

    def test_audiowriter_rejects_gt8ch_flac_and_gt4gb_float_wav(self):
        with tempfile.TemporaryDirectory() as folder:
            flac9 = os.path.join(folder, "too_wide.flac")
            with self.assertRaises(ValueError) as ctx:
                AudioWriter(flac9, 48000, 9, 128, fileformat=5, sampletype=1)
            self.assertIn("FLAC", str(ctx.exception))
            self.assertIn("8 channels", str(ctx.exception))

            wav_big = os.path.join(folder, "too_big.wav")
            # 16 ch * 4 bytes/sample * 70,000,000 frames = 4.48 GB (> 4 GiB RIFF limit)
            with self.assertRaises(ValueError) as ctx:
                AudioWriter(wav_big, 48000, 16, 70_000_000, fileformat=0, sampletype=3)
            self.assertIn("4 GiB", str(ctx.exception))
            self.assertIn("CAF", str(ctx.exception))

            # 8-channel FLAC remains supported
            flac8 = os.path.join(folder, "ok8.flac")
            with AudioWriter(flac8, 48000, 8, 64, fileformat=5, sampletype=1) as writer:
                writer.write(np.zeros((64, 8), dtype=np.float64))
            self.assertTrue(os.path.isfile(flac8))

    def test_preflight_rejects_16ch_flac_without_spawning_workers(self):
        with tempfile.TemporaryDirectory() as folder:
            out_p = os.path.join(folder, "out16.flac")
            snap = _minimal_snapshot(duration=0.25, nchnls=16)
            settings = RenderSettings(
                sr=48000, nchnls=16, audio_file_type="flac", samp_size=1, num_threads=1, accel_mode="single"
            )
            mgr = OfflineRenderManager(settings)
            job = RenderJob("j_flac16", "FLAC 16ch", out_p, snap)
            t0 = time.perf_counter()
            with patch("Resources.OfflineRender._WorkerPool.submit_task", side_effect=AssertionError("worker spawned")):
                summary = mgr.run_blocking([job])
            elapsed = time.perf_counter() - t0
            self.assertEqual(summary.failed, 1)
            self.assertEqual(job.status, "Error")
            self.assertIn("FLAC", job.error)
            self.assertIn("8 channels", job.error)
            self.assertLess(elapsed, 2.0)

    def test_preflight_rejects_gt4gb_wav_without_spawning_workers(self):
        for stype, label in ((0, "PCM16"), (3, "float32")):
            with self.subTest(sampletype=label):
                with tempfile.TemporaryDirectory() as folder:
                    out_p = os.path.join(folder, f"huge_{label}.wav")
                    # 64 ch * 192000 Hz * 200 s * 2 bytes = 4.915 GB (> 4 GiB)
                    snap = _minimal_snapshot(duration=200.0, nchnls=64)
                    settings = RenderSettings(
                        sr=192000, nchnls=64, audio_file_type="wav", samp_size=stype, num_threads=1, accel_mode="single"
                    )
                    mgr = OfflineRenderManager(settings)
                    job = RenderJob(f"j_wav_{label}", f"WAV {label}", out_p, snap)
                    with patch("Resources.OfflineRender._WorkerPool.submit_task", side_effect=AssertionError("worker spawned")):
                        summary = mgr.run_blocking([job])
                    self.assertEqual(summary.failed, 1)
                    self.assertEqual(job.status, "Error")
                    self.assertIn("4 GiB", job.error)
                    self.assertIn("CAF", job.error)


if __name__ == "__main__":
    unittest.main()
