"""Opt-in regressions for saturating PCM exports of overloaded multichannel audio."""
import copy
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

AVAILABLE = os.environ.get('CECILIA_DSP_TESTS') == '1' and all(
    importlib.util.find_spec(name) for name in ('pyo', 'wx', 'numpy'))


@unittest.skipUnless(AVAILABLE, 'Requires CECILIA_DSP_TESTS=1, pyo, wx and numpy')
class PcmExportTests(unittest.TestCase):
    def test_aligned_float_master_rejects_nonfinite_samples_before_publication(self):
        master = self.folder / 'master.wav'
        for frames in (1024, 1025):
            with self.subTest(frames=frames):
                master.write_bytes(b'previous master')
                snapshot = self.snapshot(frames, "Sig([.5, .25, float('nan'), .125])")
                job = self.engine.RenderJob('nan', 'nan', str(master), snapshot)
                manager = self.engine.OfflineRenderManager(self.engine.RenderSettings(
                    sr=44100, nchnls=4, buffersize=64, accel_mode='single', samp_size=3))
                result = manager.run_blocking([job])
                self.assertEqual(result.failed, 1)
                self.assertIn('non-finite', job.error.lower())
                self.assertEqual(master.read_bytes(), b'previous master')

    def test_normalization_uses_settings_or_explicit_job_target(self):
        snap = self.snapshot(4417, 'Sig([.1, .2, .3, .4])')
        for override, target in ((False, -6.), (True, 0.)):
            with self.subTest(override=override):
                master, tap = (str(self.folder/name) for name in ('master.wav', 'tap.wav'))
                job = self.engine.RenderJob('target', 'target', master, snap, module_outputs={'a': tap})
                if override:
                    job.normalize = True
                    job.normalize_target_db = target
                manager = self.engine.OfflineRenderManager(self.engine.RenderSettings(
                    sr=44100, nchnls=4, normalize=True, normalize_target_db=-6., samp_size=3))
                self.assertEqual(manager.run_blocking([job]).completed, 1, job.error)
                for path in (master, tap):
                    self.assertAlmostEqual(self.np.max(self.np.abs(self.read(path, 4417))),
                                           10**(target/20), places=6)

    def test_no_output_request_cannot_report_a_successful_bounce(self):
        for mode in ('single', 'chunks', 'branches'):
            with self.subTest(mode=mode):
                snapshot = self.snapshot(2 * 44100 + 17)
                if mode == 'branches':
                    snapshot['modules'].append(dict(copy.deepcopy(snapshot['modules'][0]), id='b'))
                    snapshot['source_ids'].append('b')
                    snapshot['output_connections'].append('b')
                master = self.folder / 'master.wav'
                job = self.engine.RenderJob('empty', 'No output', str(master), snapshot, master_output=False)
                manager = self.engine.OfflineRenderManager(self.engine.RenderSettings(
                    sr=44100, nchnls=4, num_threads=2, accel_mode=mode, samp_size=3))
                result = manager.run_blocking([job])
                self.assertEqual((result.completed, result.failed), (0, 1))
                self.assertIn('output', job.error.lower())
                self.assertFalse(master.exists())

    def test_branch_stems_only_never_writes_master(self):
        snap = self.snapshot(5513)
        snap['modules'].append(dict(copy.deepcopy(snap['modules'][0]), id='b'))
        snap['source_ids'].append('b')
        snap['output_connections'].append('b')
        master = self.folder/'master.wav'
        master.write_bytes(b'prior')
        job = self.engine.RenderJob('branches', 'branches', str(master), snap,
                                    master_output=False, export_stems=True)
        manager = self.engine.OfflineRenderManager(self.engine.RenderSettings(
            sr=44100, nchnls=4, num_threads=2, accel_mode='branches', samp_size=3))
        self.assertEqual(manager.run_blocking([job]).completed, 1, job.error)
        self.assertEqual(master.read_bytes(), b'prior')
        self.assertEqual(len(job.stem_paths), 2)
        for path in job.stem_paths:
            self.read(path, 5513)

    def setUp(self):
        import numpy as np
        from pyo import Server
        from Resources import OfflineRender as engine
        self.np, self.engine = np, engine
        self.temp = tempfile.TemporaryDirectory(prefix='cecilia-pcm-tests-')
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.server = Server(sr=44100, nchnls=4, buffersize=64, audio='manual', duplex=0).boot()
        self.server.verbosity = 0
        self.addCleanup(self.server.shutdown)

    def read(self, path, frames, channels=4):
        from pyo import SndTable, sndinfo
        info = sndinfo(str(path))
        self.assertIsNotNone(info)
        self.assertEqual((info[0], info[3]), (frames, channels))
        audio = self.engine._read_wav_float64(str(path))
        if audio is None:
            table = SndTable(str(path))
            audio = self.np.array([table[ch].getTable() for ch in range(len(table))])
        self.assertTrue(self.np.isfinite(audio).all())
        return audio

    def expected(self, audio, bit):
        bits = {0: 16, 1: 24, 2: 32}[bit]
        maximum = min(1-2**(1-bits), float(self.np.nextafter(self.np.float32(1), self.np.float32(0))))
        return self.np.clip(audio, -1, maximum)

    def test_pcm_writer_saturates_without_wrapping(self):
        from Resources.constants import AUDIO_FILE_FORMATS
        audio = self.np.tile(self.np.linspace(-2, 2, 1025), (4, 1))
        for fmt, bit in (('wav', 0), ('wav', 1), ('aif', 1), ('flac', 1), ('wav', 2)):
            with self.subTest(format=fmt, bits=bit):
                path = self.folder / (f'writer_{bit}.' + fmt)
                self.engine._save_multichannel_audio(audio, str(path), 44100, AUDIO_FILE_FORMATS[fmt], bit)
                actual = self.read(path, 1025)
                self.np.testing.assert_allclose(actual, self.expected(audio, bit),
                    atol=2e-6 + 2**(1-{0:16,1:24,2:32}[bit]), rtol=0)

    def test_mono_pcm24_odd_data_chunk_is_padded(self):
        import struct
        audio = self.np.array([self.np.linspace(-0.75, 0.75, 1025)])
        path = self.folder / 'odd_mono.wav'
        self.engine._save_multichannel_audio(audio, str(path), 44100, 0, 1)
        data = path.read_bytes()
        self.assertEqual(len(data) % 2, 0)
        self.assertEqual(struct.unpack('<I', data[4:8])[0], len(data)-8)
        self.assertEqual(struct.unpack('<I', data[40:44])[0], 1025*3)
        self.np.testing.assert_allclose(self.read(path, 1025, channels=1), audio, atol=1/8388608, rtol=0)

    def test_harmonizer_window_stays_inside_circular_buffer(self):
        from Resources.audio import _harmonizer_window_seconds
        for rate in (44100, 48000, 96000, 192000):
            for requested in (.025, .05, .1, .15, .2, .25, .5, .75, 1):
                with self.subTest(rate=rate, window=requested):
                    window = _harmonizer_window_seconds(requested, rate)
                    self.assertLessEqual(abs(window-requested)*rate, 1.000001)
                    delay = float(self.np.float32(window)) * rate * 0.5
                    relative = self.np.float32(self.np.floor(delay)-delay)
                    wrapped = self.np.float32(relative+rate)
                    self.assertLess(int(wrapped)+1, rate+1)
                    self.assertGreater(abs(float(relative)), .1)

    def snapshot(self, frames, signal='Sig([1.5, -1.5, 1.25, -1.25])'):
        path = self.folder / 'overload.c5'
        path.write_text('class Module(BaseModule):\n'
                        '    def __init__(self):\n'
                        '        BaseModule.__init__(self)\n'
                        f'        self.out = {signal}\n'
                        'Interface = []\n')
        return {'source_id':'a','source_ids':['a'],'connections':[],
            'output_connections':['a'],'positions':{'a':[0,0]},'muted_ids':[],
            'modules':[{'id':'a','module_path':str(path),'builtin':False,'preset':'init',
                        'settings':{'userInputs':{},'userSliders':{},'userTogglePopups':{},'userGraph':{}}}],
            'output':{'totalTime':frames/44100,'nchnls':4,'gainSlider':0,'startOffset':0,
                      'plugins':{},'userGraph':{}}}

    def render(self, snap, fmt, bit, mode='single', stems=False, *, threads=2, normalize=False):
        label = fmt + str(bit) + mode
        job = self.engine.RenderJob(label, label, str(self.folder/(label+'.'+fmt)), snap,
            export_stems=stems, module_outputs={} if stems else {'a':str(self.folder/(label+'_tap.'+fmt))})
        manager = self.engine.OfflineRenderManager(self.engine.RenderSettings(
            sr=44100,nchnls=4,buffersize=64,num_threads=threads,accel_mode=mode,
            audio_file_type=fmt,samp_size=bit,global_fade=0,normalize=normalize))
        summary = manager.run_blocking([job])
        self.assertEqual((summary.completed, summary.failed), (1,0), job.error)
        frames = round(snap['output']['totalTime']*44100)
        return [self.read(path, frames) for path in [job.output_path, *job.stem_paths]]

    def test_parallel_chunk_stitching_matches_ordered_stitching_bitwise(self):
        snap = self.snapshot(44100*2+17, 'Sine([227, 311, 439, 613], mul=[.16, .25, .43, .51])')
        for fmt, bit in (('wav', 3), ('flac', 1)):
            with self.subTest(format=fmt):
                parallel = self.render(snap, fmt, bit, mode='chunks')
                # Force ordered stitching while retaining identical chunks.
                with patch.object(self.engine, '_distinct_outputs', return_value=False):
                    ordered = self.render(snap, fmt, bit, mode='chunks')
                for first, second in zip(parallel, ordered, strict=True):
                    self.assertEqual(first.tobytes(), second.tobytes())

    def test_parallel_encoding_and_normalization_match_serial_samples_bitwise(self):
        snap = self.snapshot(44100+17, 'Sine([227, 311, 439, 613], mul=[.16, .25, .43, .51])')
        for fmt, bit in (('wav', 3), ('flac', 1)):
            with self.subTest(format=fmt):
                serial = self.render(snap, fmt, bit, threads=1, normalize=True)
                parallel = self.render(snap, fmt, bit, threads=2, normalize=True)
                for first, second in zip(parallel, serial, strict=True):
                    self.assertEqual(first.tobytes(), second.tobytes())

    def test_auto_single_pass_matches_replay_and_overwrites_master_and_tap(self):
        snap = self.snapshot(44100*8+17, 'Sine([227, 311, 439, 613], mul=[.16, .25, .43, .51])')
        snap['output']['startOffset'] = .125
        for fmt, bit in (('wav', 0), ('wav', 1), ('wav', 2), ('wav', 3), ('wav', 4), ('flac', 1)):
            with self.subTest(format=fmt, bit=bit):
                replay = self.render(snap, fmt, bit, mode='chunks')
                for suffix in ('', '_tap'):
                    (self.folder / f'{fmt}{bit}auto{suffix}.{fmt}').write_bytes(b'previous')
                pool = self.engine._WorkerPool
                with patch.object(pool, 'submit_task', autospec=True, side_effect=pool.submit_task) as submit:
                    auto = self.render(snap, fmt, bit, mode='auto')
                self.assertEqual(sum(call.args[1] == 'render' for call in submit.call_args_list), 1)
                self.assertEqual(len(auto), 2)
                for actual, expected in zip(auto, replay, strict=True):
                    self.assertEqual(actual.tobytes(), expected.tobytes())

    def test_integer_master_and_taps_encode_from_float(self):
        snap = self.snapshot(44100*2+17)
        reference = self.render(snap, 'wav', 3)
        for fmt, bit, mode in (('wav',0,'single'),('aif',1,'single'),('flac',1,'single'),
                                ('wav',2,'single'),('wav',0,'chunks')):
            with self.subTest(format=fmt, bit=bit, mode=mode):
                actual = self.render(snap,fmt,bit,mode)
                self.assertEqual(len(actual),len(reference))
                for got, original in zip(actual, reference):
                    self.np.testing.assert_allclose(got,self.expected(original,bit),
                        atol=2e-6+2**(1-{0:16,1:24,2:32}[bit]),rtol=0)

    def test_branch_stems_and_master_saturate(self):
        snap = self.snapshot(5513)
        snap['modules'].append(dict(copy.deepcopy(snap['modules'][0]), id='b'))
        snap['source_ids'].append('b')
        snap['output_connections'].append('b')
        reference = self.render(snap,'wav',3,'branches',stems=True)
        encoded = self.render(snap,'wav',0,'branches',stems=True)
        self.assertEqual(len(encoded),3)
        for got, original in zip(encoded,reference):
            self.np.testing.assert_allclose(got,self.expected(original,0),atol=2/32768,rtol=0)

    def test_normalization_scales_in_float_before_integer_encoding(self):
        # +6 dBFS input normalized to -1 dBFS must not clip before 16/24-bit encoding.
        frames = 44100 * 2 + 17
        snap = self.snapshot(frames, 'Sine([220, 330, 440, 550], mul=2.0)')
        for mode in ('single', 'chunks', 'auto'):
            ref_master = str(self.folder / f'norm_ref_{mode}.wav')
            ref_tap = str(self.folder / f'norm_ref_{mode}_tap.wav')
            ref_job = self.engine.RenderJob(f'ref_{mode}', mode, ref_master, snap, module_outputs={'a': ref_tap})
            ref_mgr = self.engine.OfflineRenderManager(self.engine.RenderSettings(
                sr=44100, nchnls=4, buffersize=64, num_threads=2, accel_mode=mode,
                audio_file_type='wav', samp_size=3, global_fade=0,
                normalize=True, normalize_target_db=-1.0))
            self.assertEqual(ref_mgr.run_blocking([ref_job]).completed, 1, ref_job.error)
            ref_m = self.read(ref_master, frames)
            ref_t = self.read(ref_tap, frames)

            for fmt, bit, tol in (('wav', 0, 2/32768), ('wav', 1, 2/8388608),
                                  ('flac', 1, 2/8388608), ('aif', 1, 2/8388608)):
                if mode != 'single' and fmt != 'wav':
                    continue
                with self.subTest(mode=mode, fmt=fmt, bit=bit):
                    out_m = str(self.folder / f'norm_{mode}_{fmt}_{bit}.{fmt}')
                    out_t = str(self.folder / f'norm_{mode}_{fmt}_{bit}_tap.{fmt}')
                    job = self.engine.RenderJob(f'{mode}_{fmt}_{bit}', mode, out_m, snap,
                                                module_outputs={'a': out_t})
                    mgr = self.engine.OfflineRenderManager(self.engine.RenderSettings(
                        sr=44100, nchnls=4, buffersize=64, num_threads=2, accel_mode=mode,
                        audio_file_type=fmt, samp_size=bit, global_fade=0,
                        normalize=True, normalize_target_db=-1.0))
                    self.assertEqual(mgr.run_blocking([job]).completed, 1, job.error)
                    self.np.testing.assert_allclose(self.read(out_m, frames), ref_m, atol=tol, rtol=0)
                    self.np.testing.assert_allclose(self.read(out_t, frames), ref_t, atol=tol, rtol=0)

    def test_normalization_preserves_quiet_signal_precision_and_branch_headroom(self):
        # Quiet -48 dBFS signal normalized to -1 dBFS in 16-bit PCM must retain full precision.
        frames = 44100 // 2 + 13
        quiet_snap = self.snapshot(frames, 'Sine([220, 330, 440, 550], mul=0.004)')
        out_f32 = str(self.folder / 'quiet_f32.wav')
        out_pcm = str(self.folder / 'quiet_pcm16.wav')
        for out, bit in ((out_f32, 3), (out_pcm, 0)):
            job = self.engine.RenderJob(f'q{bit}', 'quiet', out, quiet_snap)
            mgr = self.engine.OfflineRenderManager(self.engine.RenderSettings(
                sr=44100, nchnls=4, buffersize=64, num_threads=1, accel_mode='single',
                audio_file_type='wav', samp_size=bit, global_fade=0,
                normalize=True, normalize_target_db=-1.0))
            self.assertEqual(mgr.run_blocking([job]).completed, 1, job.error)
        self.np.testing.assert_allclose(self.read(out_pcm, frames), self.read(out_f32, frames),
                                        atol=2/32768, rtol=0)

        # Hot parallel branches normalized to -1 dBFS in 16-bit PCM must not clip master or stems.
        bsnap = self.snapshot(frames, 'Sine([220, 330, 440, 550], mul=2.0)')
        bsnap['modules'].append(dict(copy.deepcopy(bsnap['modules'][0]), id='b'))
        bsnap['source_ids'].append('b')
        bsnap['output_connections'].append('b')
        ref_b = self.render(bsnap, 'wav', 3, 'branches', stems=True, normalize=True)
        pcm_b = self.render(bsnap, 'wav', 0, 'branches', stems=True, normalize=True)
        self.assertEqual(len(pcm_b), 3)
        for got, expected in zip(pcm_b, ref_b):
            self.np.testing.assert_allclose(got, expected, atol=2/32768, rtol=0)

    def test_normalization_encodes_silent_render_to_target_format(self):
        from Resources.AudioFileIO import AudioReader
        frames = 4417
        silent_snap = self.snapshot(frames, 'Sig([0.0, 0.0, 0.0, 0.0])')
        for fmt, bit, expected_format in (('wav', 0, 0x010002), ('flac', 1, 0x170003)):
            with self.subTest(fmt=fmt, bit=bit):
                out = str(self.folder / f'silent_{fmt}.{fmt}')
                job = self.engine.RenderJob(f'sil_{fmt}', 'silent', out, silent_snap)
                mgr = self.engine.OfflineRenderManager(self.engine.RenderSettings(
                    sr=44100, nchnls=4, buffersize=64, num_threads=1, accel_mode='single',
                    audio_file_type=fmt, samp_size=bit, global_fade=0,
                    normalize=True, normalize_target_db=-1.0))
                self.assertEqual(mgr.run_blocking([job]).completed, 1, job.error)
                with AudioReader(out) as reader:
                    self.assertEqual(reader.info.frames, frames)
                    self.assertEqual(reader.info.format, expected_format)
                self.assertEqual(job.peak_db, -90.0)


class EncodedNormalizationPeakTests(unittest.TestCase):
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

                    reported = engine.normalize_audio_file(
                        source, target_db=engine.amp_to_db(amplitude), fileformat=code, sampletype=subtype)
                    self.assertEqual(reported, round(engine.amp_to_db(audio_peak(source)), 2))


if __name__ == '__main__':
    unittest.main()
