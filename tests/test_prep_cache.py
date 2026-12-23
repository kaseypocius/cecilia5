"""Concurrency, invalidation, and bit-exact chunked parity tests for Resources.PrepCache."""

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import numpy as np

from Resources import PrepCache

ROOT = Path(__file__).resolve().parents[1]
MODULES = ROOT / "Resources/modules"
DSP_AVAILABLE = (
    os.environ.get("CECILIA_DSP_TESTS") == "1"
    and all(importlib.util.find_spec(name) for name in ("numpy", "pyo"))
)


class PrepCacheUnitTests(unittest.TestCase):
    @unittest.skipUnless(DSP_AVAILABLE, 'Requires native DSP')
    def test_native_precision_grain_cache_in_separate_processes(self):
        from Resources.AudioFileIO import AudioWriter
        probe = """
import importlib, sys
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch
import numpy as np
pyo = importlib.import_module(sys.argv[1])
from Resources import PrepCache
from Resources.MosaiqueGranular import CorpusBank
folder = Path(sys.argv[2])
server = pyo.Server(audio='manual', duplex=0).boot()
bank = CorpusBank(None, entries=[SimpleNamespace(path=str(folder / f'{i}.wav'),
                  start_frame=17, frame_count=399) for i in range(2)], channels=2)
def read():
    table = bank.load_data_table(pyo.DataTable)
    return np.array([np.asarray(base.getTableStream()).copy() for base in table._base_objs])
reference = read()
width = reference.dtype.itemsize
assert width == int(sys.argv[3])
with patch('Resources.MosaiqueGranular.sample_width', return_value=width), PrepCache.prep_cache_scope(folder):
    assert read().tobytes() == reference.tobytes()
    assert read().tobytes() == reference.tobytes()
server.shutdown()
"""
        with tempfile.TemporaryDirectory() as td:
            for i in range(2):
                with AudioWriter(str(Path(td)/f'{i}.wav'), 48000, 2, 512) as writer:
                    writer.write(np.random.default_rng(i).normal(0, .1, (512, 2)))
            for module, width in [('pyo', 4), ('pyo64', 8)]:
                if importlib.util.find_spec(module) is None:
                    self.skipTest(f'{module} unavailable')
                result = subprocess.run([sys.executable, '-B', '-c', probe, module, td, str(width)],
                                        cwd=ROOT, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(len(list(Path(td).glob('*.cbank'))), 2)

    def test_pad_table_pitch_and_rate_keys(self):
        from types import SimpleNamespace
        for path in (MODULES/'Synthesis/SpectralPad.c5', MODULES/'Mosaique/MosaiqueSpectralPad.c5'):
            namespace = dict(BaseModule=object, FFT_SIZES=['4096'],
                             MosaiqueSource=SimpleNamespace(SliceSources=type('Slices', (), {})))
            exec(compile(path.read_text().split('Interface =')[0], str(path), 'exec'), namespace)
            module = object.__new__(namespace['Module'])
            spec = ('Warm Strings', 36, None, 0., 'Single Cycle')
            if path.stem.startswith('Mosaique'):
                spec += (None,)
            with tempfile.TemporaryDirectory() as td:
                for index, (rate, size, pitch, bands) in enumerate((
                        (48000, 4096, 420, None), (96000, 4096, 420, None),
                        (48000, 8192, 420, None), (48000, 4096, 520, None),
                        (48000, 4096, 420, {0})), 1):
                    module.sr = rate
                    def prepare():
                        waves, peak = module._compute_timbre_bands(
                            spec, size, 19, [pitch, 1040, 5760], active_bands=bands)
                        return [None if wave is None else wave.tobytes() for wave in waves], peak
                    expected = prepare()
                    with PrepCache.prep_cache_scope(td):
                        self.assertEqual(prepare(), expected)
                        self.assertEqual(prepare(), expected)
                    self.assertEqual(len(list(Path(td).glob('*.npz'))), index)

    def test_analysis_and_wavetable_keys(self):
        from Resources.AudioFileIO import AudioWriter
        from Resources.SinusoidalAnalysis import analyze_recording
        from Resources.Wavetable import read_bank
        with tempfile.TemporaryDirectory() as td:
            source = str(Path(td)/'src.wav')
            with AudioWriter(source, 48000, 1, 8192) as writer:
                writer.write(np.random.default_rng(21).normal(0, .1, (8192, 1)))
            default = dict(offset=0, seconds=.1, size=512, tracks=5, output_rate=48000)
            for index, change in enumerate(({}, dict(offset=.01), dict(seconds=.08), dict(size=1024),
                                            dict(tracks=4), dict(output_rate=96000), dict(frame_limit=1573)), 1):
                args = dict(default, **change)
                reference = analyze_recording(source, **args)
                with PrepCache.prep_cache_scope(td):
                    for _ in range(2):
                        actual = analyze_recording(source, **args)
                        for field in ('frequencies', 'amplitudes', 'noise_rms', 'band_edges'):
                            self.assertEqual(getattr(actual, field).tobytes(), getattr(reference, field).tobytes())
                self.assertEqual(len(list(Path(td).glob('*.npz'))), index)
            for index, (offset, size, limit) in enumerate(((0, 512, 4), (.01, 512, 4),
                                                            (0, 1024, 4), (0, 512, 8)), 1):
                reference = read_bank(source, offset, size, max_frames=limit)
                with PrepCache.prep_cache_scope(td):
                    for _ in range(2):
                        actual = read_bank(source, offset, size, max_frames=limit)
                        self.assertEqual(actual.tobytes(), reference.tobytes())
                self.assertEqual(len(list(Path(td).glob('*.npy'))), index)

    def test_grain_bank_slice_boundaries_and_precision(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from Resources.AudioFileIO import AudioWriter
        from Resources.MosaiqueGranular import CorpusBank

        with tempfile.TemporaryDirectory() as td:
            paths = [str(Path(td)/f'{i}.wav') for i in range(2)]
            for i, path in enumerate(paths):
                with AudioWriter(path, 48000, 1, 512) as writer:
                    writer.write(np.random.default_rng(i).normal(0, .1, (512, 1)))

            def table(size, chnls):
                stream = np.zeros(size, dtype='f' if width == 4 else 'd')
                return SimpleNamespace(_base_objs=[SimpleNamespace(getTableStream=lambda: stream)])

            for index, (offset, length, width) in enumerate(((0, 120, 4), (5, 120, 4), (5, 128, 4),
                                                              (5, 128, 8)), 1):
                entries = [SimpleNamespace(path=path, start_frame=offset, frame_count=n)
                           for path, n in zip(paths, (length, 256-length))]
                bank = CorpusBank(None, entries=entries)
                def audio():
                    return bank.load_data_table(table)._base_objs[0].getTableStream().tobytes()
                reference = audio()
                with patch('Resources.MosaiqueGranular.sample_width', return_value=width), \
                     PrepCache.prep_cache_scope(td):
                    self.assertEqual(audio(), reference)
                    self.assertEqual(audio(), reference)
                self.assertEqual(len(list(Path(td).glob('*.cbank'))), index)

    def test_no_disk_headroom_creates_no_files(self):
        from unittest.mock import patch, Mock
        with tempfile.TemporaryDirectory() as td, PrepCache.prep_cache_scope(td), \
             patch.object(PrepCache.shutil, 'disk_usage', return_value=Mock(free=1)):
            data = np.arange(8)
            self.assertEqual(PrepCache.cached_npy(('x',), data.copy, estimated_bytes=64).tobytes(),
                             data.tobytes())
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_overlapping_scopes_do_not_leak_after_out_of_order_exit(self):
        import threading
        entered, finish = threading.Event(), threading.Event()
        def other():
            with PrepCache.prep_cache_scope('other', leader_workers=3):
                entered.set()
                finish.wait(2)
        with ThreadPoolExecutor(1) as pool:
            with PrepCache.prep_cache_scope('first', leader_workers=2):
                future = pool.submit(other)
                self.assertTrue(entered.wait(1))
                self.assertEqual(PrepCache.get_prep_cache_dir(), 'first')
            finish.set()
            future.result()
        self.assertIsNone(PrepCache.get_prep_cache_dir())
        self.assertEqual(PrepCache.get_prep_leader_workers(), 1)

    def test_replacement_preserving_size_and_mtime(self):
        with tempfile.TemporaryDirectory() as td:
            source = Path(td)/'a'
            source.write_bytes(b'one')
            signature = PrepCache.file_signature(source)
            stamp = source.stat().st_mtime_ns
            other = Path(td)/'b'
            other.write_bytes(b'two')
            os.utime(other, ns=(stamp, stamp))
            other.replace(source)
            self.assertNotEqual(signature, PrepCache.file_signature(source))

    def test_cache_corruption_repaired_and_failed_publication_cleaned(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td, PrepCache.prep_cache_scope(td):
            data = np.arange(100)
            with patch.object(PrepCache.os, 'replace', side_effect=OSError('disk full')):
                np.testing.assert_array_equal(PrepCache.cached_npy(('x',), data.copy), data)
            self.assertFalse(list(Path(td).glob('*.tmp')))
            PrepCache.cached_npy(('x',), data.copy)
            entry = next(Path(td).glob('*.npy'))
            for bad in (entry.read_bytes()[:-1]+b'\x01', b'truncated'):
                entry.write_bytes(bad)
                np.testing.assert_array_equal(PrepCache.cached_npy(('x',), data.copy), data)
                np.testing.assert_array_equal(np.load(entry), data)

    def test_waiter_cancellation_and_leader_failure(self):
        import threading
        from unittest.mock import Mock
        started, release = threading.Event(), threading.Event()
        def fail(tmp):
            Path(tmp).write_bytes(b'partial')
            started.set()
            release.wait(3)
            raise RuntimeError('leader failed')
        with tempfile.TemporaryDirectory() as td, PrepCache.prep_cache_scope(td), ThreadPoolExecutor(1) as pool:
            leader = pool.submit(PrepCache.cached_file, ('key',), '.npy', load_fn=np.load, compute_and_save_fn=fail)
            self.assertTrue(started.wait(2))
            compute = Mock(return_value=np.arange(3))
            try:
                with self.assertRaises(InterruptedError):
                    PrepCache.cached_npy(('key',), compute, on_wait=Mock(side_effect=InterruptedError))
            finally:
                release.set()
            compute.assert_not_called()
            with self.assertRaises(RuntimeError):
                leader.result()
            self.assertFalse(list(Path(td).glob('*.tmp')))
            np.testing.assert_array_equal(PrepCache.cached_npy(('key',), compute), np.arange(3))

    def test_concurrent_subprocesses_compute_exactly_once(self):
        """Four concurrent worker processes racing on the same key run compute_fn once."""
        worker_code = (
            "import json, os, sys, time, numpy as np\n"
            "from Resources import PrepCache\n"
            "cache_dir, counter_file, key = sys.argv[1], sys.argv[2], sys.argv[3]\n"
            "def compute():\n"
            "    time.sleep(0.15)\n"
            "    with open(counter_file, 'a') as f:\n"
            "        f.write(f'{os.getpid()}\\n')\n"
            "    return np.arange(1024, dtype=np.float64) * 0.25\n"
            "with PrepCache.prep_cache_scope(cache_dir):\n"
            "    arr = PrepCache.cached_npy(('test_proc', key), compute, estimated_bytes=8192)\n"
            "print(json.dumps({'sum': float(arr.sum()), 'len': int(arr.size)}))\n"
        )
        with tempfile.TemporaryDirectory() as td:
            counter_file = os.path.join(td, "runs.txt")
            env = dict(os.environ, HOME="/tmp", PYTHONPATH=str(ROOT))
            procs = [
                subprocess.Popen(
                    [sys.executable, "-B", "-c", worker_code, td, counter_file, "shared-k"],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                )
                for _ in range(4)
            ]
            expected_sum = float((np.arange(1024, dtype=np.float64) * 0.25).sum())
            for proc in procs:
                out, err = proc.communicate(timeout=30)
                self.assertEqual(proc.returncode, 0, err)
                data = json.loads(out.strip().splitlines()[-1])
                self.assertEqual(data["len"], 1024)
                self.assertEqual(data["sum"], expected_sum)
            runs = Path(counter_file).read_text().strip().splitlines()
            self.assertEqual(len(runs), 1, f"Expected exactly 1 leader compute, got {len(runs)}")

    def test_helper_threads_inherit_scope_and_deduplicate(self):
        """ThreadPoolExecutor helper threads inherit prep_cache_scope and share entries."""
        calls = 0

        def compute():
            nonlocal calls
            time.sleep(0.05)
            calls += 1
            return np.linspace(0.0, 1.0, 256, dtype=np.float64)

        with tempfile.TemporaryDirectory() as td:
            with PrepCache.prep_cache_scope(td):
                with ThreadPoolExecutor(max_workers=4) as pool:
                    results = list(pool.map(
                        lambda _: PrepCache.cached_npy(("thread_shared", 1), compute, estimated_bytes=4096),
                        range(4),
                    ))
        self.assertEqual(calls, 1)
        for arr in results[1:]:
            np.testing.assert_array_equal(arr, results[0])

    def test_file_signature_invalidates_on_modification(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "input.bin"
            src.write_bytes(b"first-version")
            sig1 = PrepCache.file_signature(str(src))
            src.write_bytes(b"second-longer-version")
            sig2 = PrepCache.file_signature(str(src))
            self.assertNotEqual(sig1, sig2)

    def test_oversized_entry_skips_cache_without_error(self):
        calls = 0

        def compute():
            nonlocal calls
            calls += 1
            return np.ones(8, dtype=np.float32)

        with tempfile.TemporaryDirectory() as td:
            with PrepCache.prep_cache_scope(td):
                a = PrepCache.cached_npy(
                    ("huge",), compute, estimated_bytes=PrepCache.MAX_CACHE_ENTRY_BYTES + 1
                )
                b = PrepCache.cached_npy(
                    ("huge",), compute, estimated_bytes=PrepCache.MAX_CACHE_ENTRY_BYTES + 1
                )
        self.assertEqual(calls, 2)
        np.testing.assert_array_equal(a, b)


@unittest.skipUnless(DSP_AVAILABLE, "Requires CECILIA_DSP_TESTS=1, numpy and pyo")
class PrepCacheChunkedParityTests(unittest.TestCase):
    def _render_pair_and_assert_bit_exact(self, snap, folder, label, *, sr=44100, channels=2, threads=3):
        from unittest.mock import patch
        from Resources.OfflineRender import OfflineRenderManager, RenderJob, RenderSettings, _read_wav_float64

        out_single = str(folder / f"{label}_single.wav")
        out_chunks_cached = str(folder / f"{label}_chunks_cached.wav")
        out_chunks_uncached = str(folder / f"{label}_chunks_uncached.wav")

        s_single = RenderSettings(
            num_threads=1, accel_mode="single", sr=sr, nchnls=channels,
            buffersize=256, audio_file_type="wav", samp_size=3,
        )
        s_chunks = RenderSettings(
            num_threads=threads, accel_mode="chunks", sr=sr, nchnls=channels,
            buffersize=256, audio_file_type="wav", samp_size=3,
            crossfade=0.05,
        )
        sum_s = OfflineRenderManager(s_single).run_blocking([RenderJob("s", label, out_single, snap)])
        self.assertEqual(sum_s.failed, 0, sum_s.jobs[0].error)

        sum_c = OfflineRenderManager(s_chunks).run_blocking([RenderJob("c", label, out_chunks_cached, snap)])
        self.assertEqual(sum_c.failed, 0, sum_c.jobs[0].error)

        # Also compare chunked render WITH PrepCache vs WITHOUT PrepCache (must be byte-for-byte identical!).
        from Resources.OfflineRender import _WorkerPool
        real_submit = _WorkerPool.submit_task

        def _strip_cache(pool_self, cmd, spec, *args, **kwargs):
            if isinstance(spec, dict) and "prep_cache_dir" in spec:
                spec = dict(spec)
                spec.pop("prep_cache_dir", None)
            return real_submit(pool_self, cmd, spec, *args, **kwargs)

        with patch.object(_WorkerPool, "submit_task", _strip_cache):
            sum_u = OfflineRenderManager(s_chunks).run_blocking(
                [RenderJob("u", label, out_chunks_uncached, snap)]
            )
        self.assertEqual(sum_u.failed, 0, sum_u.jobs[0].error)

        # Cached vs uncached chunked renders must be 100% bit-exact (zero sample difference).
        ref_cached = _read_wav_float64(out_chunks_cached)
        ref_uncached = _read_wav_float64(out_chunks_uncached)
        np.testing.assert_array_equal(ref_cached, ref_uncached)
        self.assertEqual(ref_cached.tobytes(), ref_uncached.tobytes())

        ref_single = _read_wav_float64(out_single)
        self.assertEqual(ref_single.shape, ref_cached.shape)
        max_diff = float(np.max(np.abs(ref_single - ref_cached)))
        self.assertLessEqual(max_diff, 1e-6, f"{label} chunked vs single max_diff={max_diff}")
        return max_diff

    def test_chunked_bit_exact_sinusoidal_and_spectral_pad(self):
        from test_new_synthesis_audio import snapshot_for
        from Resources.OfflineRender import _save_multichannel_audio

        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            sr = 44100
            t = np.arange(sr * 2, dtype=np.float32) / sr
            sig = np.stack([
                0.35 * np.sin(2 * np.pi * 220 * t) + 0.15 * np.sin(2 * np.pi * 660 * t),
                0.30 * np.sin(2 * np.pi * 330 * t) + 0.10 * np.cos(2 * np.pi * 880 * t),
            ], axis=0)
            src = str(folder / "tone.wav")
            _save_multichannel_audio(sig, src, sr, 0, 3)

            snap_sin = snapshot_for("SinusoidalNoiseResynth", category="Synthesis",
                                    seconds=3.5, channels=2, source=src)
            self._render_pair_and_assert_bit_exact(snap_sin, folder, "sinresynth", sr=sr, channels=2, threads=3)

            snap_pad = snapshot_for("SpectralPad", category="Synthesis",
                                    seconds=3.5, channels=2, source=None,
                                    popups={"tablesize": 3})  # 32768
            self._render_pair_and_assert_bit_exact(snap_pad, folder, "spectralpad", sr=sr, channels=2, threads=3)

    def test_chunked_bit_exact_mosaique_wavetable_and_grainer(self):
        from check_all_modules import snapshot
        from Resources.MosaiqueAnalysis import CorpusAnalysis, build_corpus
        from Resources.OfflineRender import _save_multichannel_audio

        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            sr = 44100
            audio_dir = folder / "audio"
            audio_dir.mkdir()
            for idx, freq in enumerate((220.0, 330.0, 440.0, 550.0)):
                t = np.arange(sr // 2, dtype=np.float32) / sr
                wave = (0.4 * np.sin(2 * np.pi * freq * t) + 0.1 * np.sin(2 * np.pi * 2 * freq * t))[None, :]
                _save_multichannel_audio(wave, str(audio_dir / f"s{idx}.wav"), sr, 0, 3)
            corpus_path = str(folder / "mini.json")
            build_corpus([str(audio_dir / f"s{i}.wav") for i in range(4)], corpus_path,
                         CorpusAnalysis(mode="fixed", seconds=0.08))

            for mod_name in ("MosaiqueUltimateWavetable", "MosaiqueUltimateGrainer"):
                snap = snapshot(MODULES / "Mosaique" / f"{mod_name}.c5", None)
                snap["output"].update(totalTime=3.5, nchnls=2)
                snap["modules"][0]["settings"]["userInputs"]["manifest"]["path"] = corpus_path
                self._render_pair_and_assert_bit_exact(snap, folder, mod_name, sr=sr, channels=2, threads=3)


if __name__ == "__main__":
    unittest.main()
