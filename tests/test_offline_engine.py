import os
import shutil
import sys
import tempfile
import time
import threading
from pathlib import Path

os.environ["HOME"] = "/tmp"
ROOT = str(Path(__file__).resolve().parents[1])
sys.path.insert(0, ROOT)

import numpy as np
from pyo import Server, DataTable, SndTable, savefileFromTable, sndinfo

from Resources.OfflineRender import (
    OfflineRenderManager,
    RenderJob,
    RenderSettings,
    apply_preset_to_snapshot,
    apply_sound_to_snapshot,
    extract_disjoint_output_branches,
    list_module_presets,
    load_preset_dict,
)

STOCH = os.path.join(ROOT, "Resources/modules/Synthesis/StochGrains.c5")
SUPERSAW = os.path.join(ROOT, "Resources/modules/Synthesis/SuperSaw.c5")
BRICKWALL = os.path.join(ROOT, "Resources/modules/Filters/BrickWall.c5")
DISTO = os.path.join(ROOT, "Resources/modules/Dynamics/Distortion.c5")


def make_test_wav(path, dur=1.5, sr=44100):
    s = Server(sr=sr, nchnls=2, buffersize=256, duplex=0, audio="offline").boot()
    n = int(dur * sr)
    t = np.arange(n, dtype=np.float64) / sr
    ch0 = 0.4 * np.sin(2 * np.pi * 220.0 * t) + 0.2 * np.sin(2 * np.pi * 660.0 * t)
    ch1 = 0.4 * np.sin(2 * np.pi * 330.0 * t) + 0.2 * np.sin(2 * np.pi * 880.0 * t)
    dt = DataTable(size=n, chnls=2)
    np.asarray(dt.getBuffer(0))[:] = ch0
    np.asarray(dt.getBuffer(1))[:] = ch1
    savefileFromTable(table=dt, path=path, fileformat=0, sampletype=0)
    del dt
    s.shutdown()


def base_single_snapshot(mod_path, mod_id="m1", total_time=2.0):
    return {
        "source_id": mod_id,
        "source_ids": [mod_id],
        "connections": [],
        "output_connections": [mod_id],
        "positions": {mod_id: [40, 40]},
        "muted_ids": [],
        "selected_id": mod_id,
        "view": "graph",
        "modules": [
            {
                "id": mod_id,
                "module_path": mod_path,
                "builtin": True,
                "preset": "init",
                "settings": {
                    "userInputs": {},
                    "userSliders": {},
                    "userTogglePopups": {},
                    "userGraph": {},
                },
            }
        ],
        "output": {
            "totalTime": total_time,
            "nchnls": 2,
            "gainSlider": 0.0,
            "audioFileType": "wav",
            "sampSize": 0,
            "output_path": "",
            "startOffset": 0.0,
            "plugins": {
                "0": ["Reverb", [0.3, 1.5, 0.5, 1], [[0.3, 2, None, 1], [1.5, 0, None, 1], [0.5, 0, None, 1]]],
                "1": ["None", [0, 0, 0, 0], [[0, 0, None], [0, 0, None], [0, 0, None]]],
                "2": ["None", [0, 0, 0, 0], [[0, 0, None], [0, 0, None], [0, 0, None]]],
                "3": ["None", [0, 0, 0, 0], [[0, 0, None], [0, 0, None], [0, 0, None]]],
            },
            "userGraph": {
                "plugin_0_reverb_mix": {"data": [[0.0, 0.1], [0.5, 0.8], [1.0, 0.2]], "curved": True}
            },
        },
    }


def run_tests():
    work = tempfile.mkdtemp(prefix="cec_offline_test_")
    try:
        print("1) Testing single-pass render with Reverb plugin + curved automation...")
        out1 = os.path.join(work, "single_stoch.wav")
        snap1 = base_single_snapshot(STOCH, total_time=2.0)
        prog_events = []
        vu_events = []
        mgr1 = OfflineRenderManager(
            RenderSettings(sr=44100, nchnls=2, num_threads=2, accel_mode="single", audio_file_type="wav", samp_size=1),
            on_progress=lambda ev: prog_events.append(ev),
            on_vu=lambda rms, pdb: vu_events.append((rms, pdb)),
        )
        sum1 = mgr1.run_blocking([RenderJob("j1", "Stoch Single", out1, snap1)])
        assert sum1.completed == 1 and sum1.failed == 0, f"Single failed: {sum1.jobs[0].error}"
        info1 = sndinfo(out1)
        print("   info1:", info1, "peak_db:", sum1.max_peak_db, "prog_events:", len(prog_events), "vu_events:", len(vu_events))
        assert info1 is not None and info1[3] == 2 and info1[5] == "24 bit int"
        assert sum1.max_peak_db is not None and sum1.max_peak_db > -60.0

        print("2) Testing time-chunked overlap-crossfade render across 4 threads...")
        out2 = os.path.join(work, "chunked_supersaw.flac")
        snap2 = base_single_snapshot(SUPERSAW, total_time=8.0)
        snap2["modules"][0]["settings"]["userSliders"]["freq"] = [220.0, 1, None, 1]
        snap2["modules"][0]["settings"]["userGraph"]["freq"] = {
            "data": [[0.0, 0.2], [0.5, 0.6], [1.0, 0.3]],
            "curved": False,
        }
        mgr2 = OfflineRenderManager(
            RenderSettings(
                sr=44100, nchnls=2, num_threads=4, accel_mode="chunks",
                preroll=0.4, crossfade=0.1, crossfade_shape="cosine",
                audio_file_type="flac", samp_size=1,
            )
        )
        sum2 = mgr2.run_blocking([RenderJob("j2", "SuperSaw Chunked", out2, snap2)])
        assert sum2.completed == 1 and sum2.failed == 0, f"Chunked failed: {sum2.jobs[0].error}"
        info2 = sndinfo(out2)
        print(f"   info2: {info2}, speedup: {sum2.speedup:.1f}x, peak: {sum2.max_peak_db} dB")
        assert info2[0] == 44100 * 8, f"Expected exact 352800 frames, got {info2[0]}"

        print("3) Testing parallel chain branches + stem export + master Filter plugin...")
        in_wav = os.path.join(work, "source_tone.wav")
        make_test_wav(in_wav, dur=2.0)
        chain_snap = {
            "source_id": "src_a",
            "source_ids": ["src_a", "src_b"],
            "connections": [["src_b", "fx_b"]],
            "output_connections": ["src_a", "fx_b"],
            "positions": {"src_a": [20, 20], "src_b": [20, 120], "fx_b": [180, 120]},
            "muted_ids": [],
            "selected_id": "src_a",
            "view": "chain",
            "modules": [
                {
                    "id": "src_a",
                    "module_path": SUPERSAW,
                    "builtin": True,
                    "preset": "init",
                    "settings": {"userInputs": {}, "userSliders": {}, "userTogglePopups": {}, "userGraph": {}},
                },
                {
                    "id": "src_b",
                    "module_path": BRICKWALL,
                    "builtin": True,
                    "preset": "init",
                    "settings": {
                        "userInputs": {"snd": {"type": "csampler", "mode": 0}},
                        "userSliders": {},
                        "userTogglePopups": {},
                        "userGraph": {},
                    },
                },
                {
                    "id": "fx_b",
                    "module_path": DISTO,
                    "builtin": True,
                    "preset": "init",
                    "settings": {
                        "userInputs": {"snd": {"type": "csampler", "mode": 1}},
                        "userSliders": {},
                        "userTogglePopups": {},
                        "userGraph": {},
                    },
                },
            ],
            "output": {
                "totalTime": 2.5,
                "nchnls": 2,
                "gainSlider": -1.5,
                "audioFileType": "wav",
                "sampSize": 3,
                "output_path": "",
                "startOffset": 0.0,
                "plugins": {
                    "0": ["Filter", [1.0, 2500.0, 1.2, 1], [[1.0, 0, None, 1], [2500.0, 0, None, 1], [1.2, 0, None, 1]]],
                },
                "userGraph": {},
            },
        }
        chain_snap = apply_sound_to_snapshot(chain_snap, in_wav, input_name="snd", module_id="src_b")
        branches = extract_disjoint_output_branches(chain_snap)
        assert branches is not None and len(branches) == 2, f"Expected 2 disjoint branches, got {branches}"
        out3 = os.path.join(work, "chain_master.wav")
        mgr3 = OfflineRenderManager(
            RenderSettings(sr=48000, nchnls=2, num_threads=4, accel_mode="branches", audio_file_type="wav", samp_size=3, export_stems=True)
        )
        job3 = RenderJob("j3", "Parallel Chain", out3, chain_snap, export_stems=True)
        sum3 = mgr3.run_blocking([job3])
        assert sum3.completed == 1 and sum3.failed == 0, f"Branches failed: {job3.error}"
        info3 = sndinfo(out3)
        print("   info3:", info3, "stems:", job3.stem_paths)
        assert len(job3.stem_paths) == 2 and all(os.path.isfile(p) for p in job3.stem_paths)

        print("4) Testing parallel 6-job batch sound folder render across 4 persistent workers...")
        batch_jobs = []
        for idx in range(6):
            snd_i = os.path.join(work, f"in_{idx}.wav")
            make_test_wav(snd_i, dur=1.2 + 0.2 * idx)
            bsnap = base_single_snapshot(BRICKWALL, total_time=1.0)
            bsnap["modules"][0]["settings"]["userInputs"] = {"snd": {"type": "csampler", "mode": 0}}
            bsnap["output"]["plugins"] = {}
            bsnap = apply_sound_to_snapshot(bsnap, snd_i, input_name="snd", use_sound_dur=True)
            out_i = os.path.join(work, f"batch_out_{idx}.aif")
            batch_jobs.append(RenderJob(f"b{idx}", f"Batch {idx}", out_i, bsnap))

        mgr4 = OfflineRenderManager(
            RenderSettings(sr=44100, nchnls=2, num_threads=4, accel_mode="auto", audio_file_type="aif", samp_size=0)
        )
        sum4 = mgr4.run_blocking(batch_jobs)
        assert sum4.completed == 6 and sum4.failed == 0, f"Batch failed: {[j.error for j in sum4.jobs]}"
        print(f"   batch 6 files completed in {sum4.elapsed:.2f}s ({sum4.speedup:.1f}x realtime)")

        print("5) Testing mid-render cancellation...")
        cancel_out = os.path.join(work, "should_be_cancelled.wav")
        long_snap = base_single_snapshot(STOCH, total_time=120.0)
        mgr5 = OfflineRenderManager(
            RenderSettings(sr=96000, nchnls=2, num_threads=2, accel_mode="single", audio_file_type="wav", samp_size=0)
        )
        mgr5.start([RenderJob("jc", "Long Cancel Test", cancel_out, long_snap)])
        time.sleep(0.35)
        t_cancel = time.perf_counter()
        mgr5.cancel()
        mgr5._thread.join(timeout=3.0)
        cancel_dt = time.perf_counter() - t_cancel
        print(f"   cancelled cleanly in {cancel_dt*1000:.1f} ms; partial file exists: {os.path.exists(cancel_out)}")
        assert not mgr5.is_running
        assert not os.path.exists(cancel_out), "Partial output file should be cleaned up on cancel!"

        print("6) Testing offline render with audio normalization to -0.1 dB...")
        out6 = os.path.join(work, "norm_stoch.wav")
        snap6 = base_single_snapshot(STOCH, total_time=1.0)
        mgr6 = OfflineRenderManager(
            RenderSettings(
                sr=44100, nchnls=2, num_threads=2, accel_mode="single",
                audio_file_type="wav", samp_size=3,
                normalize=True, normalize_target_db=-0.1,
            )
        )
        sum6 = mgr6.run_blocking([RenderJob("j6", "Stoch Normalized", out6, snap6)])
        assert sum6.completed == 1 and sum6.failed == 0, f"Normalize failed: {sum6.jobs[0].error}"
        from Resources.OfflineRender import _read_wav_float64
        arr6 = _read_wav_float64(out6)
        peak6 = float(np.max(np.abs(arr6)))
        expected_amp = 10.0 ** (-0.1 / 20.0)
        print(f"   normalized peak: {peak6:.6f}, expected: {expected_amp:.6f}, job peak_db: {sum6.jobs[0].peak_db}")
        assert abs(peak6 - expected_amp) < 1e-4, f"Expected peak near {expected_amp}, got {peak6}"
        assert abs(sum6.jobs[0].peak_db - (-0.1)) < 0.05

        print("ALL 6 OFFLINE ENGINE TESTS PASSED!")
    finally:
        shutil.rmtree(work, ignore_errors=True)


import unittest

class OfflineEngineTests(unittest.TestCase):
    def test_offline_engine_scenarios(self):
        run_tests()

    def test_folder_jobs_share_automation_with_independent_sound_inputs(self):
        from Resources.AudioFileIO import AudioWriter

        with tempfile.TemporaryDirectory() as folder:
            sounds = [str(Path(folder) / f'{i}.wav') for i in (1, 2)]
            for path, frames in zip(sounds, (1000, 2000)):
                with AudioWriter(path, 1000, 1, frames) as writer:
                    writer.write(np.zeros((frames, 1)))
            snap = base_single_snapshot(BRICKWALL)
            settings = snap['modules'][0]['settings']
            settings['userInputs'] = {'snd': {'path': 'original.wav', 'type': 'csampler'}}
            graph = {'env': {'data': [[0, .3], [1, .9]]}}
            settings['userGraph'] = graph
            first, second = [apply_sound_to_snapshot(snap, sound, use_sound_dur=True, share_unchanged=True)
                             for sound in sounds]
            for item, path, duration in zip((first, second), sounds, (1, 2)):
                prepared = item['modules'][0]['settings']
                self.assertIs(prepared['userGraph'], graph)
                self.assertEqual(prepared['userInputs']['snd']['path'], path)
                self.assertEqual(item['output']['totalTime'], duration)
            self.assertEqual(settings['userInputs']['snd']['path'], 'original.wav')
            isolated = apply_sound_to_snapshot(snap, sounds[0], use_sound_dur=True)
            self.assertEqual(isolated, first)
            self.assertIsNot(isolated['modules'][0]['settings']['userGraph'], graph)

    def test_wavetable_active_harmonic_bands(self):
        from Resources import Wavetable

        bands = Wavetable.HARMONIC_BANDS
        self.assertEqual(Wavetable._active_harmonic_bands(bands, 44100.0, (110.0, 110.0)), (128,))
        self.assertEqual(Wavetable._active_harmonic_bands(bands, 44100.0, (440.0, 440.0)), (32,))
        self.assertEqual(Wavetable._active_harmonic_bands(bands, 44100.0, (20.0, 20.0)), (384,))
        self.assertEqual(Wavetable._active_harmonic_bands(bands, 44100.0, (110.0, 1000.0)), (8, 32, 128))
        self.assertEqual(Wavetable._active_harmonic_bands(bands, 44100.0, None), bands)

    def test_normalize_known_peak_matches_full_scan(self):
        from Resources.OfflineRender import _save_multichannel_audio, normalize_audio_file

        with tempfile.TemporaryDirectory() as folder:
            sr = 44100
            t = np.arange(sr // 4, dtype=np.float32) / sr
            sig = np.stack([0.25 * np.sin(2 * np.pi * 220 * t), -0.4 * np.cos(2 * np.pi * 330 * t)], axis=0)
            p_scan = os.path.join(folder, "scan.wav")
            p_known = os.path.join(folder, "known.wav")
            _save_multichannel_audio(sig, p_scan, sr, 0, 3)
            _save_multichannel_audio(sig, p_known, sr, 0, 3)
            normalize_audio_file(p_scan, target_db=-0.1, known_peak=None)
            normalize_audio_file(p_known, target_db=-0.1, known_peak=float(np.max(np.abs(sig))))
            self.assertEqual(Path(p_scan).read_bytes(), Path(p_known).read_bytes())

    def test_stitch_creates_output_directory_and_rejects_damaged_intermediates(self):
        from Resources.AudioFileIO import AudioReader
        from Resources.OfflineRender import _HeadlessRenderWorker, _write_wav_float32

        worker = _HeadlessRenderWorker.__new__(_HeadlessRenderWorker)
        worker.emit_fn = lambda event: None
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / 'tap.wav')
            target = Path(folder) / 'new' / 'nested' / 'master.wav'
            data = np.array([[.125, .25, .5, -.25, .75], [-.25, .5, -.5, .25, 1.]])
            spec = dict(job_id='fixture', output_path=str(target), sr=48000, nchnls=2,
                        chunks=[dict(path=path, a_frame=0, b_frame=4, discard_frames=1)],
                        total_frames=4, xfade_frames=0, global_fade=0, audio_file_type='wav', samp_size=3)
            with self.subTest(case='new batch directory'):
                _write_wav_float32(data, path, 48000)
                worker.stitch_time_chunks(spec)
                with AudioReader(target) as audio:
                    self.assertEqual(audio.info.frames, 4)
                    np.testing.assert_array_equal(audio.read(4), data[:, 1:].T)
            target.parent.mkdir(parents=True, exist_ok=True)
            for name, signal, sr in [('truncated', data[:, :-1], 48000), ('channels', data[:1], 48000),
                                     ('rate', data, 44100)]:
                with self.subTest(case=name):
                    target.write_bytes(b'previous bounce')
                    _write_wav_float32(signal, path, sr)
                    with self.assertRaisesRegex(RuntimeError, 'tap.wav'):
                        worker.stitch_time_chunks(spec)
                    self.assertEqual(target.read_bytes(), b'previous bounce')
                    self.assertEqual(list(target.parent.iterdir()), [target])

    def test_branch_mix_rejects_missing_or_invalid_intermediates(self):
        from unittest.mock import Mock
        from Resources.OfflineRender import _HeadlessRenderWorker, _write_wav_float32

        worker = _HeadlessRenderWorker.__new__(_HeadlessRenderWorker)
        worker.emit_fn = lambda event: None
        worker.srv_shell = Mock()
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / 'branch.wav')
            target = Path(folder) / 'master.wav'
            target.write_bytes(b'original')
            spec = dict(job_id='fixture', branch_files=[None, path], total_cables=2, snapshot={'output': {}},
                        output_path=str(target), sr=48000, nchnls=2, buffersize=64, warmup_frames=2,
                        scratch_dir=folder, total_time=4 / 48000, audio_file_type='wav', samp_size=3)
            for name, channels, frames, sr in [('missing', 2, 0, 48000), ('truncated', 2, 5, 48000),
                                               ('channels', 1, 6, 48000), ('rate', 2, 6, 44100)]:
                with self.subTest(case=name):
                    if frames:
                        _write_wav_float32(np.ones((channels, frames)), path, sr)
                    with self.assertRaises((OSError, RuntimeError)):
                        worker.mix_and_master_branches(spec)
                    self.assertEqual(target.read_bytes(), b'original')
                    self.assertFalse(list(Path(folder).glob('cec_branch_mix_*')))

    def test_trim_and_export_branch_matches_separate_passes(self):
        from Resources.OfflineRender import _HeadlessRenderWorker, _save_multichannel_audio

        with tempfile.TemporaryDirectory() as folder:
            sr = 44100
            t = np.arange(sr // 2, dtype=np.float32) / sr
            sig = np.stack([0.3 * np.sin(2 * np.pi * 220 * t), -0.35 * np.cos(2 * np.pi * 330 * t)], axis=0)
            worker = _HeadlessRenderWorker.__new__(_HeadlessRenderWorker)
            m_sep = os.path.join(folder, "m_sep.wav")
            s_sep = os.path.join(folder, "s_sep.wav")
            m_fused = os.path.join(folder, "m_fused.wav")
            s_fused = os.path.join(folder, "s_fused.wav")
            _save_multichannel_audio(sig, m_sep, sr, 0, 3)
            _save_multichannel_audio(sig, m_fused, sr, 0, 3)
            worker._trim_audio_file(m_sep, sr, 2, 10000 + 512, 0, 3, discard_frames=0)
            worker._trim_audio_file(m_sep, sr, 2, 10000, 0, 0, discard_frames=512,
                                    force_reencode=True, output_path=s_sep, keep_source=True)
            worker._trim_and_export_branch(m_fused, sr, 10000, 512, 0, 3, m_fused, 0, 0, s_fused)
            self.assertEqual(Path(m_sep).read_bytes(), Path(m_fused).read_bytes())
            self.assertEqual(Path(s_sep).read_bytes(), Path(s_fused).read_bytes())


if __name__ == "__main__":
    unittest.main()
