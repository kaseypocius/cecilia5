"""Regressions for exact true-sample peak_db reporting across render modes and 1..64 channels."""
import copy
import importlib.util
import math
import os
from pathlib import Path
import tempfile
import unittest

AVAILABLE = (os.environ.get('CECILIA_DSP_TESTS') == '1'
             and all(importlib.util.find_spec(name) for name in ('pyo', 'wx', 'numpy')))


@unittest.skipUnless(AVAILABLE, 'Requires CECILIA_DSP_TESTS=1, pyo, wx and numpy')
class OfflineTruePeakReportingTests(unittest.TestCase):
    def setUp(self):
        import numpy as np
        from Resources import OfflineRender as engine
        from Resources.AudioFileIO import AudioReader
        self.np = np
        self.engine = engine
        self.AudioReader = AudioReader
        self.temp = tempfile.TemporaryDirectory(prefix='cecilia-peak-tests-')
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def _snapshot(self, frames, nchnls, expr, sr=44100, *, two_branches=False):
        mod = self.folder / f'peak_mod_{nchnls}.c5'
        mod.write_text(
            'class Module(BaseModule):\n'
            '    def __init__(self):\n'
            '        BaseModule.__init__(self)\n'
            f'        self.out = {expr}\n'
            'Interface = []\n'
        )
        m1 = {'id': 'a', 'module_path': str(mod), 'builtin': False, 'preset': 'init',
              'settings': {'userInputs': {}, 'userSliders': {}, 'userTogglePopups': {}, 'userGraph': {}}}
        modules = [m1]
        sources = ['a']
        outputs = ['a']
        positions = {'a': [0, 0]}
        if two_branches:
            m2 = copy.deepcopy(m1)
            m2['id'] = 'b'
            modules.append(m2)
            sources.append('b')
            outputs.append('b')
            positions['b'] = [0, 80]
        return {
            'source_id': 'a', 'source_ids': sources, 'connections': [],
            'output_connections': outputs, 'positions': positions, 'muted_ids': [],
            'modules': modules,
            'output': {'totalTime': frames / sr, 'nchnls': nchnls, 'gainSlider': 0.0,
                       'startOffset': 0.0, 'plugins': {}, 'userGraph': {}},
        }

    def _actual_peak_db(self, path):
        with self.AudioReader(str(path)) as reader:
            data = reader.read(reader.info.frames)
        return round(self.engine.amp_to_db(float(self.np.max(self.np.abs(data)))), 2)

    def test_single_auto_chunks_and_branches_report_exact_true_peak_up_to_20ch(self):
        sr = 44100
        frames = sr * 2 + 17
        for nchnls in (2, 20):
            # Put the loudest channel at the top index (ch 19 is beyond pyo's 16-ch GUI meter).
            amps = [0.5 if i == nchnls - 1 else 0.1 for i in range(nchnls)]
            snap = self._snapshot(frames, nchnls, f'Sig({amps!r})', sr=sr)
            for mode in ('single', 'auto', 'chunks'):
                with self.subTest(nchnls=nchnls, mode=mode):
                    out = str(self.folder / f'm_{nchnls}_{mode}.wav')
                    tap = str(self.folder / f't_{nchnls}_{mode}.wav')
                    job = self.engine.RenderJob(mode, mode, out, snap, module_outputs={'a': tap})
                    mgr = self.engine.OfflineRenderManager(self.engine.RenderSettings(
                        sr=sr, nchnls=nchnls, buffersize=256, num_threads=2,
                        accel_mode=mode, global_fade=0.0, samp_size=3))
                    summary = mgr.run_blocking([job])
                    self.assertEqual((summary.completed, summary.failed), (1, 0), job.error)
                    actual_db = self._actual_peak_db(out)
                    self.assertAlmostEqual(actual_db, -6.02, places=2)
                    self.assertAlmostEqual(job.peak_db, actual_db, places=2)
                    self.assertAlmostEqual(job.module_results['a']['peak_db'], actual_db, places=2)

            # Parallel branches (both combined master and branch-only stems) on 20 channels.
            bsnap = self._snapshot(frames, nchnls, f'Sig({amps!r})', sr=sr, two_branches=True)
            for master_out in (True, False):
                with self.subTest(nchnls=nchnls, mode='branches', master_output=master_out):
                    out = str(self.folder / f'b_{nchnls}_{int(master_out)}.wav')
                    job = self.engine.RenderJob('br', 'br', out, bsnap,
                                                master_output=master_out, export_stems=True)
                    mgr = self.engine.OfflineRenderManager(self.engine.RenderSettings(
                        sr=sr, nchnls=nchnls, buffersize=256, num_threads=2,
                        accel_mode='branches', global_fade=0.0, samp_size=3))
                    summary = mgr.run_blocking([job])
                    self.assertEqual((summary.completed, summary.failed), (1, 0), job.error)
                    if master_out:
                        expected_db = self._actual_peak_db(out)
                    else:
                        expected_db = max(self._actual_peak_db(p) for p in job.stem_paths)
                    self.assertAlmostEqual(job.peak_db, expected_db, places=2)

    def test_clipped_integer_pcm_clamps_reported_peak_db_across_all_modes(self):
        sr = 44100
        frames = sr * 2 + 17
        snap = self._snapshot(frames, 2, 'Sig([2.0, -2.0])', sr=sr)
        for mode in ('single', 'chunks', 'auto'):
            with self.subTest(mode=mode):
                out = str(self.folder / f'clip_{mode}.wav')
                job = self.engine.RenderJob(mode, mode, out, snap)
                mgr = self.engine.OfflineRenderManager(self.engine.RenderSettings(
                    sr=sr, nchnls=2, buffersize=256, num_threads=2,
                    accel_mode=mode, global_fade=0.0, samp_size=0, normalize=False))
                summary = mgr.run_blocking([job])
                self.assertEqual((summary.completed, summary.failed), (1, 0), job.error)
                self.assertLessEqual(job.peak_db, 0.0)
                self.assertAlmostEqual(job.peak_db, 0.0, places=2)

    def test_live_progress_peak_db_decodes_pyo_squared_amplitude(self):
        events = []
        rep = self.engine._WorkerProgressReporter('j1', 2.0, 2, events.append)
        # pyo Server_process_gui sends squared amplitude (0.5**2 = 0.25 -> -6.02 dBFS).
        rep.setRms(0.25, 0.01)
        rep.last_emit = 0.0
        rep.setTime(0, 0, 1, 0)
        self.assertTrue(events)
        self.assertAlmostEqual(events[-1]['peak_db'], round(self.engine.amp_to_db(math.sqrt(0.25)), 2), places=2)


class EncodedChunkPeakTests(unittest.TestCase):
    def test_report_matches_decoded_samples(self):
        import numpy as np
        from Resources import OfflineRender as engine
        from Resources.AudioFileIO import AudioWriter, audio_peak

        with tempfile.TemporaryDirectory() as folder:
            frames = 8192
            source = os.path.join(folder, "source.wav")
            for fmt, code, subtype in (("wav", 0, 0), ("ogg", 7, 0), ("wav", 0, 3)):
                with self.subTest(fmt=fmt, subtype=subtype):
                    amplitude = 0.0001 if subtype == 0 and fmt == "wav" else 0.75
                    signal = amplitude * np.sin(np.arange(frames) * 0.2)
                    with AudioWriter(source, 48000, 1, frames, 0, 3) as writer:
                        writer.write(signal[:, None])

                    worker = engine._HeadlessRenderWorker.__new__(engine._HeadlessRenderWorker)
                    worker.emit_fn = lambda event: None
                    output = os.path.join(folder, "output." + fmt)
                    for defer in (False, True):
                        result = worker.stitch_time_chunks(dict(
                            job_id="chunk", sr=48000, nchnls=1, total_frames=frames,
                            chunks=[dict(path=source, a_frame=0, b_frame=frames, discard_frames=0)],
                            xfade_frames=0, global_fade=0, audio_file_type=fmt, samp_size=subtype,
                            output_path=output, defer_replace=defer))
                        peak = audio_peak(result.get("staged_path", output))
                        self.assertEqual(result["raw_peak_amp"], peak)
                        self.assertEqual(result["peak_db"], round(engine.amp_to_db(peak), 2))


if __name__ == '__main__':
    unittest.main()
