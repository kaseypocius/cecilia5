"""Mosaïque metadata, OSC replies and native playback regressions."""

from concurrent.futures import CancelledError
from importlib.util import find_spec
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Resources import MosaiqueBridge as osc
from test_new_synthesis_audio import (
    DSP_AVAILABLE, compare_engines, exercise_slider_changes, peak, snapshot_for, spectrum,
)


MODULE = ROOT / 'Resources/modules/Mosaique/MosaiqueConcat.c5'
RATE = 48000
CHANNELS = 4


def packets(request, label):
    match = (osc._osc_string(osc.MATCH) + osc._osc_string(',iisf') + struct.pack('>ii', request, 0)
             + osc._osc_string(label) + struct.pack('>f', 1.0))
    done = osc._osc_string(osc.DONE) + osc._osc_string(',ii') + struct.pack('>ii', request, 1)
    return match, done


def corpus_fixture(folder):
    import numpy as np
    from Resources.AudioFileIO import AudioWriter

    length = RATE // 2
    t = np.arange(length) / RATE
    segments = [np.column_stack([0.4 * np.sin(2 * np.pi * freq * t) for freq in pair])
                for pair in ((220, 280), (660, 730))]
    points, paths, info = {}, {}, {}
    for index, data in enumerate(segments):
        label = f'1 {index + 1}'
        filename = f'Slice {index + 1}.wav'
        with AudioWriter(folder / filename, RATE, 2, length) as writer:
            writer.write(data)
        points[label] = [2 * index - 1, 0, 0]
        paths[label] = '/' + filename
        info[label] = [2, RATE, 500, index * length, (index + 1) * length - 1, 1]
    result = {'Corpus3D': {'data': points}, 'CorpusPath': {'data': paths}, 'CorpusInfos': {'data': info},
              '1Corpus': {'audioSourcePath': 'relative'}}
    path = folder / 'Export.json'
    path.write_text(json.dumps(result), encoding='utf-8')
    return path, result, segments


def _snapshot(manifest):
    from check_all_modules import snapshot

    snap = snapshot(MODULE, None)
    snap['output'].update(totalTime=2.3, nchnls=CHANNELS)
    settings = snap['modules'][0]['settings']
    settings['userInputs']['manifest']['path'] = str(manifest)
    settings['userSliders'].update(x=[-0.9, 0], rate=[8, 0], length=[0.18, 0])
    return snap


def granular_snapshot(manifest, **sliders):
    controls = dict(x=-0.9, dens=127, matchrate=8, dev=0.1, pitrnd=0.00001, dur=0.13)
    controls.update(sliders)
    snap = snapshot_for('MosaiqueUltimateGrainer', category='Mosaique', seconds=2.3, channels=CHANNELS, **controls)
    snap['modules'][0]['settings']['userInputs']['manifest']['path'] = str(manifest)
    return snap


def clustered_corpus_fixture(folder):
    path, document, _ = corpus_fixture(folder)
    document['Corpus3D']['data'] = {'1 1': [0.55, 0, 0], '1 2': [0.80, 0, 0]}
    path.write_text(json.dumps(document), encoding='utf-8')
    return path


class MosaiqueOscTests(unittest.TestCase):
    def test_osc_message_types_and_padding(self):
        packet = osc._query_packet(44, (-1, 0.5, 1), 7)
        address, offset = osc._read_string(packet, 0)
        tags, offset = osc._read_string(packet, offset)
        self.assertEqual((address, tags), (osc.QUERY, ',ifffi'))
        self.assertEqual(struct.unpack('>ifffi', packet[offset:]), (44, -1, 0.5, 1, 7))
        match, done = packets(44, '1 12')
        self.assertEqual(osc._reply(match), (44, 0, (1, 12)))
        self.assertEqual(osc._reply(done), (44, 1, None))
        with self.assertRaises((ValueError, struct.error)):
            osc._reply(match[:-1])
        with self.assertRaises(ValueError):
            osc.validate_ports([23779, 23779])

    @unittest.skipUnless(os.environ.get('CECILIA_OSC_TESTS') == '1', 'Enable for native UDP loopback')
    def test_udp_round_trip_and_out_of_order_completion(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
            server.bind(('127.0.0.1', 0))
            server.settimeout(1)
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as available:
                available.bind(('127.0.0.1', 0))
                reply_port = available.getsockname()[1]
            client = osc.BridgeClient(server.getsockname()[1], reply_port)
            try:
                request = client.request((-1, 0, 1), 1)
                message, sender = server.recvfrom(1024)
                self.assertEqual(message, osc._query_packet(request, (-1, 0, 1), 1))
                match, done = packets(request, '1 2')
                server.sendto(done, sender)
                server.sendto(packets(request + 1, '2 3')[0], sender)
                server.sendto(match, sender)
                deadline = time.monotonic() + 1
                while client.result is None and time.monotonic() < deadline:
                    time.sleep(0.005)
                self.assertEqual(client.result, (request, ((1, 2),)))
            finally:
                client.close()


@unittest.skipUnless(find_spec('numpy'), 'Requires NumPy')
class MosaiqueWarpTests(unittest.TestCase):
    def test_warp_filters_and_size_boundaries(self):
        from itertools import product
        import numpy as np
        from Resources import MosaiqueCorpus as mc
        for n in (1023, 1024, 1025, 50000, 250000):
            rng = np.random.default_rng(784)
            coords = rng.integers(-50, 51, (n, 3)) / 50
            coords[:, 1] = .2
            coords[:30] = [.1, .2, .3]
            corpus = mc.Corpus([mc.Slice(i % 3 + 1, i + 1, 'x', i, 1, RATE, 1, tuple(row))
                                for i, row in enumerate(coords)], {})
            corpus.prepare_spatial_index((True, True, True))
            self.assertEqual(corpus._index is None, n < 1024)
            for axes in list(product((False, True), repeat=3)) * 2:
                point = tuple(rng.uniform(-1, 1, 3))
                for groups in (None, [1, 3], [1, 2, 3]):
                    actual = corpus.nearest(point, 11, groups, warp_axes=axes)
                    with patch.object(mc, 'SPATIAL_INDEX_MIN_SLICES', n+1):
                        expected = corpus.nearest(point, 11, groups, warp_axes=axes)
                    self.assertEqual(actual, expected)
                    self.assertTrue(all(a[0] is b[0] for a, b in zip(actual, expected)))

    def test_playback_prepares_ranks_for_live_matching_and_saved_offline_warps(self):
        from Resources.MosaiqueCorpus import Corpus, Slice
        from Resources.MosaiqueSource import prepare_warp_for_playback

        entry = Slice(1, 1, 'source.wav', 0, 1, RATE, 1, (0.8, 0.1, -0.9))
        with patch.dict(os.environ, {'CECILIA_OFFLINE_WORKER': '1'}):
            corpus = Corpus([entry], {})
            prepare_warp_for_playback(corpus, (False, False, False))
            self.assertIsNone(corpus._warped_xyz)
            prepare_warp_for_playback(corpus, (True, False, False))
        self.assertEqual(corpus.nearest((0, 0.1, -0.9), warp_axes=(True, False, False)), ((entry, 0),))

        with patch.dict(os.environ, {'CECILIA_OFFLINE_WORKER': '0'}):
            corpus = Corpus([entry], {})
            prepare_warp_for_playback(corpus, (False, False, False))
        self.assertIsNotNone(corpus._warped_xyz)

    def test_each_axis_uses_even_rank_spacing_independently(self):
        from Resources.MosaiqueCorpus import Corpus, Slice

        original = [(-0.91, 0.76, 0.22), (0.49, 0.11, 0.91), (-0.93, 0.72, -0.7), (-0.788, -0.85, 0.42)]
        warped = [(-1 / 3, 1, -1 / 3), (1, -1 / 3, 1), (-1, 1 / 3, -1), (1 / 3, -1, 1 / 3)]
        entries = [Slice(1, i, 'source.wav', i, 1, RATE, 1, point) for i, point in enumerate(original)]
        corpus = Corpus(reversed(entries), {})
        for axes in ((False, False, False), (True, False, False), (False, True, False),
                     (False, False, True), (True, True, True)):
            for entry, equalized in zip(entries, warped):
                point = tuple(new if enabled else old for enabled, old, new in zip(axes, entry.xyz, equalized))
                with self.subTest(axes=axes, point=point):
                    (match, distance), = corpus.nearest(point, warp_axes=axes)
                    self.assertEqual(match, entry)
                    self.assertAlmostEqual(distance, 0)
        self.assertEqual([entry.xyz for entry in corpus.slices], original)

    def test_warp_keeps_ties_and_centers_degenerate_axes(self):
        from Resources.MosaiqueCorpus import Corpus, Slice

        coords = [(-0.9, -0.3, 1e-16), (-0.9, -0.3, -1e-16), (0.0, -0.3, 0.0), (0.75, -0.3, 0.0)]
        slices = [Slice(1, i, 'source.wav', i, 1, RATE, 1, point) for i, point in enumerate(coords)]
        corpus = Corpus(slices, {})
        warp = (True, True, True)
        self.assertEqual(corpus.nearest((-1, 0, 0), 2, warp_axes=warp), ((slices[0], 0), (slices[1], 0)))
        # The tied ranks are 0.5, 0.5, 2, 3 before scaling against the end ranks.
        (middle, distance), = corpus.nearest((0.2, 0, 0), warp_axes=warp)
        self.assertEqual(middle, slices[2])
        self.assertAlmostEqual(distance, 0)
        self.assertEqual(Corpus(slices[:1], {}).nearest((0, 0, 0), warp_axes=warp), ((slices[0], 0),))

    def test_blockwise_matches_keep_stable_ties_and_corpus_filters(self):
        from Resources import MosaiqueCorpus

        origins = [(0, 0, 0), (0, 0, 0), (1, 0, .5), (-1, 0, 1), (0, 0, 0)]
        entries = [MosaiqueCorpus.Slice(group, i, 'source.wav', i, 1, RATE, 1, point)
                   for group in (1, 2, 3) for i, point in enumerate(origins)]
        corpus = MosaiqueCorpus.Corpus(entries, {})
        queries = [((0, 0, 0), 4, None, (False, False, False)),
                   ((1, 0, 1), 1, (2, 3), (True, False, True)),
                   ((0, 1, 0), 20, (1, 3), (True, True, True)),
                   ((0, 0, 0), 3, (), (False, False, False))]
        expected = [corpus.nearest(point, k, groups, warp_axes=axes)
                    for point, k, groups, axes in queries]
        self.assertEqual([entry for entry, _ in expected[0]], [entries[i] for i in (0, 1, 4, 5)])
        with patch.object(MosaiqueCorpus, 'MATCH_BLOCK_SIZE', 3):
            for (point, k, groups, axes), matches in zip(queries, expected):
                with self.subTest(point=point, k=k, groups=groups, axes=axes):
                    self.assertEqual(corpus.nearest(point, k, groups, warp_axes=axes), matches)

    def test_spatial_index_matches_brute_force_with_ties_and_warps(self):
        from itertools import product
        import numpy as np
        from Resources import MosaiqueCorpus, MosaiqueSource

        rng = np.random.default_rng(99)
        xyz = rng.uniform(-1, 1, (1024, 3))
        xyz[:40] = [0.25, -0.5, 0.1]  # heavy exact-tie cluster
        entries = [MosaiqueCorpus.Slice(1, i + 1, 'source.wav', i, 1, RATE, 1, tuple(xyz[i].tolist()))
                   for i in range(len(xyz))]
        corpus = MosaiqueCorpus.Corpus(entries, {})
        with patch.dict(os.environ, {'CECILIA_OFFLINE_WORKER': '0'}):
            MosaiqueSource.prepare_warp_for_playback(corpus, (False, True, False))
        self.assertIsNotNone(corpus._index)
        queries = [((0.25, -0.5, 0.1), 16), ((0, 0, 0), 1), ((-0.8, 0.7, -0.3), 8),
                   ((0.9, -0.9, 0.9), 12)]
        with patch.object(MosaiqueCorpus, '_SpatialIndex', side_effect=AssertionError('live rebuild')), \
             patch.object(type(corpus._index), 'query', wraps=corpus._index.query) as search:
            for axes in product((False, True), repeat=3):
                for pt, k in queries:
                    with self.subTest(point=pt, k=k, axes=axes):
                        indexed = corpus.nearest(pt, k, warp_axes=axes)
                        with patch.object(MosaiqueCorpus, 'SPATIAL_INDEX_MIN_SLICES', 10**9):
                            brute = corpus.nearest(pt, k, warp_axes=axes)
                        self.assertEqual(indexed, brute)
            self.assertEqual(search.call_count, 8 * len(queries))

    def test_offline_search_defers_index_and_keeps_one_tree(self):
        from Resources import MosaiqueCorpus as mc

        corpus = mc.Corpus([mc.Slice(1, i, 'bank.wav', i, 1, RATE, 1, (i % 13, i / 8, 0))
                            for i in range(mc.SPATIAL_INDEX_MIN_SLICES)], {})
        for axes in ((False, False, False), (True, False, False)):
            previous = corpus._index
            for _ in range(mc._DIRECT_SEARCHES):
                direct = corpus.nearest((0.1, 0.4, -1), 4, warp_axes=axes)
                self.assertIs(corpus._index, previous)
            self.assertEqual(corpus.nearest((0.1, 0.4, -1), 4, warp_axes=axes), direct)
            self.assertIsNot(corpus._index, previous)
            if not any(axes):
                self.assertIsNone(corpus._warped_xyz)


@unittest.skipUnless(DSP_AVAILABLE, 'Requires native Cecilia audio fixtures')
class MosaiqueCorpusBuilderTests(unittest.TestCase):
    def test_whole_files_folder_build_is_deterministic_and_preserves_native_audio(self):
        import numpy as np
        from Resources.AudioFileIO import AudioWriter
        from Resources.MosaiqueAnalysis import CorpusAnalysis, build_corpus
        from Resources.MosaiqueCorpus import load_corpus

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            audio = folder / 'audio' / 'subfolder'
            audio.mkdir(parents=True)
            recording = np.sin(2 * np.pi * 230 * np.arange(RATE // 7) / RATE) * 0.4
            frequencies = [(audio / 'a.WAV', RATE, recording), (audio / 'b.wav', RATE, recording),
                           (audio / 'c.wav', 32000, np.random.default_rng(123).normal(0, 0.1, 4096))]
            for path, rate, samples in frequencies:
                with AudioWriter(path, rate, 2, len(samples)) as writer:
                    writer.write(np.column_stack((samples, samples / 2)))
            (audio / 'notes.txt').write_text('Corpus annotations', encoding='utf-8')
            path = build_corpus([audio.parent, frequencies[0][0]], folder / 'first.json', CorpusAnalysis('files'))
            rebuilt = build_corpus([audio.parent], folder / 'second.json', CorpusAnalysis('files'))
            self.assertEqual(path.read_bytes(), rebuilt.read_bytes())
            manifest = json.loads(path.read_text(encoding='utf-8'))
            self.assertEqual(manifest['CeciliaAudioBanks']['1'], './audio/subfolder/a.WAV')
            corpus = load_corpus(path)
            self.assertTrue(corpus.native)
            self.assertEqual(len(corpus.slices), 3)
            for entry, (filename, rate, samples) in zip(corpus.slices, frequencies):
                self.assertEqual((Path(entry.path), entry.sample_rate, entry.channels, entry.start_frame, entry.frame_count),
                                 (filename.resolve(), rate, 2, 0, len(samples)))
                self.assertTrue(all(-1 <= coordinate <= 1 for coordinate in entry.xyz))
            a, b, c = corpus.slices
            self.assertEqual(a.xyz, b.xyz)
            self.assertGreater(np.linalg.norm(np.subtract(a.xyz, c.xyz)), 0.5)
            self.assertEqual([entry for entry, _ in corpus.nearest(a.xyz, 3)], [a, b, c])

    def test_fixed_length_and_onset_slices_cover_recording(self):
        import numpy as np
        from Resources import MosaiqueAnalysis
        from Resources.AudioFileIO import AudioWriter
        from Resources.MosaiqueAnalysis import CorpusAnalysis, build_corpus
        from Resources.MosaiqueCorpus import load_corpus

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            recording = folder / 'attacks.wav'
            frames = RATE * 5 // 4 + 3
            signal = np.zeros(frames)
            for index, seconds in enumerate((0.2, 0.52, 0.89), 1):
                start = round(seconds * RATE)
                attack = np.arange(RATE // 10)
                signal[start:start + len(attack)] = 0.65 * np.sin(2 * np.pi * index * 250 * attack / RATE)
            with AudioWriter(recording, RATE, 1, frames) as writer:
                writer.write(signal[:, None])
            for mode in ('fixed', 'onsets'):
                progress = []
                manifest = build_corpus([recording], folder / f'{mode}.json', CorpusAnalysis(mode, 0.5),
                                        progress=lambda fraction, _: progress.append(fraction))
                parallel_progress = []
                with patch.object(MosaiqueAnalysis, 'DESCRIPTOR_BATCH_SIZE', 1), \
                     patch.object(MosaiqueAnalysis.os, 'cpu_count', return_value=2), \
                     patch.object(MosaiqueAnalysis, '_describe_batch',
                                  wraps=MosaiqueAnalysis._describe_batch) as batches:
                    parallel = build_corpus(
                        [recording], folder / f'{mode}_parallel.json', CorpusAnalysis(mode, 0.5),
                        progress=lambda fraction, _: parallel_progress.append(fraction),
                    )
                self.assertTrue(batches.called)
                self.assertEqual(parallel.read_bytes(), manifest.read_bytes())
                self.assertEqual(parallel_progress, progress)
                entries = load_corpus(manifest).slices
                offset = 0
                for entry in entries:
                    self.assertEqual(entry.start_frame, offset)
                    self.assertLessEqual(entry.duration, 0.5)
                    offset += entry.frame_count
                self.assertEqual(offset, frames)
                self.assertEqual(progress, sorted(progress))
                starts = [entry.start_frame / RATE for entry in entries]
                if mode == 'fixed':
                    self.assertEqual(starts, [0.0, 0.5, 1.0])
                else:
                    self.assertEqual(len(starts), 4)
                    for onset, start in zip((0.2, 0.52, 0.89), starts[1:]):
                        self.assertLessEqual(abs(onset - start), 0.035)

    def test_cancelled_build_keeps_previous_manifest_and_removes_temporary_file(self):
        from Resources import MosaiqueAnalysis
        from Resources.MosaiqueAnalysis import CorpusAnalysis, build_corpus

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            manifest, _, _ = corpus_fixture(folder)
            previous = manifest.read_bytes()

            for phase in ('Analyzing', 'Saving'):
                with self.subTest(phase=phase):
                    cancelled = False

                    def progress(fraction, message):
                        nonlocal cancelled
                        if message.startswith(phase) and fraction > 0:
                            cancelled = True

                    with patch.object(MosaiqueAnalysis, 'DESCRIPTOR_BATCH_SIZE', 2), \
                         patch.object(MosaiqueAnalysis.os, 'cpu_count', return_value=2), \
                         self.assertRaises(CancelledError):
                        build_corpus([folder], manifest, CorpusAnalysis('fixed', 0.03),
                                     progress=progress, cancelled=lambda: cancelled)
                    self.assertEqual(manifest.read_bytes(), previous)
                    self.assertEqual(list(folder.glob('.cecilia-corpus-*')), [])

    def test_multifile_parallel_build_matches_single_threaded_bytes(self):
        import numpy as np
        from Resources import MosaiqueAnalysis
        from Resources.AudioFileIO import AudioWriter
        from Resources.MosaiqueAnalysis import CorpusAnalysis, build_corpus

        rng = np.random.default_rng(7)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            audio = folder / 'multi'
            audio.mkdir()
            t = np.arange(RATE) / RATE
            for idx in range(6):
                sig = (0.4 * np.sin(2 * np.pi * (180 + idx * 75) * t) + 0.08 * rng.standard_normal(len(t)))
                with AudioWriter(audio / f'clip_{idx}.wav', RATE, 1, len(sig)) as writer:
                    writer.write(sig[:, None])
            for mode in ('files', 'fixed', 'onsets'):
                with self.subTest(mode=mode):
                    cfg = CorpusAnalysis(mode, 0.25)
                    with patch.object(MosaiqueAnalysis.os, 'cpu_count', return_value=1):
                        seq = build_corpus([audio], folder / f'{mode}_seq.json', cfg)
                    with patch.object(MosaiqueAnalysis.os, 'cpu_count', return_value=4):
                        par = build_corpus([audio], folder / f'{mode}_par.json', cfg)
                    self.assertEqual(par.read_bytes(), seq.read_bytes())


class _AudioChecks(unittest.TestCase):
    def check_corpus_inputs_in_synthesis_and_spectral_modules(self):
        from check_all_modules import snapshot
        from check_spectral_audio import live_render, render
        from Resources.MosaiqueSource import SPECTRAL_PAIR, SPECTRAL_SINGLE
        from Resources.OfflineRenderDialog import OfflineRenderDialog

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            manifest, _, _ = corpus_fixture(folder)
            synthesis = ('WaveScanSynth', 'WavetableMorph', 'UltimateWavetable', 'SpectralPad',
                         'SinusoidalNoiseResynth')
            modules = SPECTRAL_SINGLE + SPECTRAL_PAIR + synthesis
            self.assertEqual(len(modules), 18)
            for name in modules:
                module = MODULE.with_name(f'Mosaique{name}.c5')
                snap = snapshot(module, None)
                snap['output'].update(totalTime=.85, nchnls=CHANNELS)
                cfg = snap['modules'][0]['settings']
                cfg['userInputs']['manifest']['path'] = str(manifest)
                cfg['userSliders']['x'] = [-.9, 0]
                if name in ('SpectralGate', 'Vectral'):
                    cfg['userSliders']['gthresh'] = [-90, 0]
                if name == 'UltimateWavetable':
                    cfg['userTogglePopups'].update(pitchmode=1, pitchwave=9, ampmode=2, ampwave=9)
                primary = None
                self.assertIsNone(OfflineRenderDialog._validate_snapshot_inputs(None, snap), module.stem)

                def check_routing(_shell, chain, index):
                    if index == 0:
                        self.assertEqual(chain.modules[0].primary_input, primary, module.stem)

                offline, _ = render(snap, folder, module.stem, channels=CHANNELS)
                live, _ = live_render(snap, folder, module.stem + '_live', channels=CHANNELS,
                                      before_buffer=check_routing)
                for metrics in (offline['master'], live['master']):
                    self.assertTrue(metrics['audible'], (module.stem, metrics))
                    self.assertLess(max(metrics['peak']), 1, (module.stem, metrics))

    def check_wavetable_matching_and_bounded_spectral_analysis(self):
        import numpy as np
        from check_all_modules import snapshot
        from check_spectral_audio import live_render
        from Resources.AudioFileIO import AudioWriter
        from Resources.Wavetable import CORPUS_PAGE_ROWS

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            length = 2048 * 8
            phase = 2 * np.pi * np.arange(length) / 2048
            a = .35 * np.sin(7 * phase)
            b = .35 * np.sin(23 * phase)
            guard = np.full(37, .98)
            packed = np.r_[guard, a, guard, b, guard]
            # Keep the two matches on different native matrix pages.
            filler_frames = 64
            filler = np.zeros((CORPUS_PAGE_ROWS - 1) * filler_frames)
            with AudioWriter(folder / 'bank.wav', RATE, 1, len(packed) + len(filler)) as writer:
                writer.write(packed[:, None])
                writer.write(filler[:, None])
            start_a = len(guard)
            start_b = 2 * len(guard) + length
            last = f'1 {CORPUS_PAGE_ROWS + 1}'
            points = {'1 1': [-1, 0, 0], last: [1, 0, 0]}
            infos = {
                name: [1, RATE, length * 1000 / RATE, start, start + length - 1, 1]
                for name, start in (('1 1', start_a), (last, start_b))
            }
            for index in range(CORPUS_PAGE_ROWS - 1):
                name = f'1 {index + 2}'
                start = len(packed) + index * filler_frames
                points[name] = [0, 0, 0]
                infos[name] = [1, RATE, filler_frames * 1000 / RATE, start, start + filler_frames - 1, 1]
            manifest = folder / 'bank.json'
            manifest.write_text(json.dumps({
                'Corpus3D': {'data': points},
                'CorpusInfos': {'data': infos},
                'CeciliaAudioBanks': {'1': 'bank.wav'},
            }))
            wavetable = snapshot_for('MosaiqueWavetableMorph', category='Mosaique', seconds=2.3,
                                     channels=CHANNELS, x=-.9, matchrate=16,
                                     scandepth=0, position=0, frequency=110)
            wavetable['modules'][0]['settings']['userInputs']['manifest']['path'] = str(manifest)

            def check_match(audio):
                first = spectrum(audio, .25, .92)
                second = spectrum(audio, 1.45, 2.1)
                self.assertGreater(peak(first, 770), 30 * peak(first, 2530))
                self.assertGreater(peak(second, 2530), 30 * peak(second, 770))

            exercise_slider_changes(wavetable, folder, [(1.1, 'x', .9)], check_match)
            compare_engines(wavetable, folder, 'corpus_wavetable_replay', chunked=True)

            spectral = snapshot(MODULE.with_name('MosaiqueBinWarper.c5'), None)
            spectral['output'].update(totalTime=.7, nchnls=CHANNELS)
            cfg = spectral['modules'][0]['settings']
            cfg['userInputs']['manifest']['path'] = str(manifest)
            cfg['userSliders']['x'] = [.9, 0]

            def check_table(shell, _chain, index):
                if not index:
                    table = shell.runtimeModules[0]._corpus_spectral_table
                    self.assertEqual(table.getSize(), length)
                    np.testing.assert_allclose(table.getTable(), b, atol=5e-8, rtol=0)

            live_render(spectral, folder, 'corpus_fft_bounds', channels=CHANNELS, before_buffer=check_table)

    def check_live_wavetable_match_uses_bridge_then_warped_corpus(self):
        from check_spectral_audio import live_render

        class ReplyingClient:
            result = None
            requests = 0
            closed = False

            def request(self, point, count):
                self.requests += 1
                self.result = self.requests, ((1, 2),)
                return self.requests

            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path, _, _ = corpus_fixture(folder)
            snap = snapshot_for('MosaiqueWavetableMorph', category='Mosaique', seconds=.75,
                                channels=CHANNELS, x=-.9, matchrate=10,
                                popups={'matchsource': 1})
            snap['modules'][0]['settings']['userInputs']['manifest']['path'] = str(path)
            client = ReplyingClient()
            queries = None

            def check_selection(shell, _chain, index):
                nonlocal queries
                module = shell.runtimeModules[0]
                if index == round(.30 * RATE / 256):
                    self.assertEqual(module._slice_selection.selected[0].slice_id, 2)
                    queries = client.requests
                    module.warpx(True)
                if index == round(.55 * RATE / 256):
                    self.assertEqual(module._slice_selection.selected[0].slice_id, 1)
                    self.assertEqual(client.requests, queries)

            with patch.object(osc, 'BridgeClient', return_value=client):
                live_render(snap, folder, 'live_wavetable_bridge', channels=CHANNELS, before_buffer=check_selection)
            self.assertTrue(client.closed)

    def check_load_original_files_and_packed_ranges(self):
        import numpy as np
        from Resources.AudioFileIO import AudioWriter
        from Resources.MosaiqueCorpus import load_corpus

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path, document, segments = corpus_fixture(folder)
            corpus = load_corpus(path)
            self.assertEqual(corpus.get(1, 2).start_frame, 0)
            self.assertEqual(corpus.nearest((0, 0, 0), 2)[0][0].slice_id, 1)
            self.assertEqual(corpus.nearest((0.9, 0, 0))[0][0].slice_id, 2)
            bank = np.concatenate(segments)
            with AudioWriter(folder / 'bank.wav', RATE, 2, len(bank)) as writer:
                writer.write(bank)
            document['CeciliaAudioBanks'] = {'1': 'bank.wav'}
            path.write_text(json.dumps(document), encoding='utf-8')
            corpus = load_corpus(path)
            second = corpus.get(1, 2)
            self.assertEqual((second.path, second.start_frame, second.frame_count),
                             (str((folder / 'bank.wav').resolve()), len(bank) // 2, len(bank) // 2))
            document['CorpusInfos']['data']['1 2'][4] += 1
            path.write_text(json.dumps(document), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'exceeds its packed audio file'):
                load_corpus(path)

    def check_corpus_audio_local_live_chunked_and_automated(self):
        import numpy as np
        from check_spectral_audio import load_samples, render

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path, _, _ = corpus_fixture(folder)
            snap = _snapshot(path)
            local = compare_engines(snap, folder, 'mosaïque', chunked=True)
            self.assertGreater(np.linalg.norm(local[:, 0] - local[:, 1]), 0.1)
            np.testing.assert_array_equal(local[:, :2], local[:, 2:])

            def check_position(audio):
                first = spectrum(audio, 0.25, 0.9)
                second = spectrum(audio, 1.4, 2.05)
                self.assertGreater(peak(first, 220), 25 * peak(first, 660))
                self.assertGreater(peak(second, 660), 25 * peak(second, 220))

            exercise_slider_changes(snap, folder, [(1.1, 'x', 0.9)], check_position)
            snap['modules'][0]['settings']['userTogglePopups']['matchsource'] = 1
            _, results = render(snap, folder, 'live_setting_offline', channels=CHANNELS)
            np.testing.assert_array_equal(local, load_samples(results['master']))

    def check_live_replies_select_slices_and_release_the_client(self):
        from check_spectral_audio import live_render, load_samples

        class ReplyingClient:
            result = None
            requests = 0
            closed = False

            def request(self, point, count):
                self.requests += 1
                self.result = (self.requests, ((1, 2),))
                return self.requests

            def close(self):
                self.closed = True

        client = ReplyingClient()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path, _, _ = corpus_fixture(folder)
            snap = _snapshot(path)
            snap['modules'][0]['settings']['userTogglePopups']['matchsource'] = 1
            with patch.object(osc, 'BridgeClient', return_value=client):
                _, results = live_render(snap, folder, 'remote', channels=CHANNELS)
            received = spectrum(load_samples(results['master']), 0.6, 1.5)
            self.assertGreater(peak(received, 660), 25 * peak(received, 220))
            self.assertGreater(client.requests, 2)
            self.assertTrue(client.closed)

    def check_granular_bank_packs_unique_mono_ranges(self):
        import numpy as np
        from Resources.AudioFileIO import AudioReader, AudioWriter
        from Resources.MosaiqueCorpus import load_corpus
        from Resources.MosaiqueGranular import CorpusBank
        from Resources.RenderMemory import estimate_snapshot_memory

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path, document, segments = corpus_fixture(folder)
            length = len(segments[0])
            packed = np.concatenate((segments[0], np.ones((length, 2)), segments[1]))
            with AudioWriter(folder / 'bank.wav', RATE, 2, len(packed)) as writer:
                writer.write(packed)
            document['CeciliaAudioBanks'] = {'1': 'bank.wav'}
            infos = document['CorpusInfos']['data']
            infos['1 2'][3:5] = [length * 2, length * 3 - 1]
            infos['1 3'] = infos['1 1'][:]
            document['Corpus3D']['data']['1 3'] = [-0.5, 0, 0]
            path.write_text(json.dumps(document), encoding='utf-8')
            corpus = load_corpus(path)
            bank = CorpusBank(corpus)
            self.assertEqual(bank.offset(corpus.get(1, 1)), bank.offset(corpus.get(1, 3)))
            self.assertLess(bank.frames, len(packed))
            atlas = folder / 'atlas.caf'
            bank.write(atlas, 44100)
            with AudioReader(atlas) as reader:
                self.assertEqual((reader.info.frames, reader.info.channels, reader.info.sample_rate),
                                 (bank.frames, 1, 44100))
                mono = reader.read(bank.frames)[:, 0]
            for index, segment in enumerate(segments, 1):
                start = bank.offset(corpus.get(1, index))
                np.testing.assert_allclose(mono[start:start + length], segment.mean(axis=1), atol=3e-8, rtol=0)
                np.testing.assert_array_equal(mono[[start - 1, start + length]], 0)
            from Resources.MosaiqueMemory import PACK_SCRATCH, _index_bytes
            expected_bytes = (
                256 * 1024**2
                + _index_bytes(corpus)
                + (24 * CHANNELS + 16) * 512 * 4
                + bank.frames * 4
                + PACK_SCRATCH
            )
            self.assertEqual(estimate_snapshot_memory(granular_snapshot(path), CHANNELS), expected_bytes)

    def check_granular_local_offline_live_and_automation(self):
        import numpy as np
        from check_spectral_audio import load_samples, render

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path, _, _ = corpus_fixture(folder)
            snap = granular_snapshot(path)
            local = compare_engines(snap, folder, 'granular', chunked=True)
            self.assertTrue((abs(local).max(axis=0) > 0.01).all())
            self.assertGreater(np.linalg.norm(local[:, 0] - local[:, 1]), 0.1)

            def check_position(audio):
                first = spectrum(audio, 0.25, 0.9)
                second = spectrum(audio, 1.5, 2.05)
                self.assertGreater(peak(first, 220), 15 * peak(first, 660))
                self.assertGreater(peak(second, 660), 15 * peak(second, 220))

            exercise_slider_changes(snap, folder, [(1.1, 'x', 0.9)], check_position)
            snap['modules'][0]['settings']['userTogglePopups']['matchsource'] = 1
            _, results = render(snap, folder, 'saved_live', channels=CHANNELS)
            np.testing.assert_array_equal(local, load_samples(results['master']))

    def check_granular_packed_boundaries_and_source_pitch(self):
        import numpy as np
        from check_spectral_audio import live_render, load_samples, render
        from Resources.AudioFileIO import AudioWriter

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            rate = 32000
            length = rate // 2
            tone = 0.5 * np.sin(2 * np.pi * 375 * np.arange(length) / rate)
            samples = np.concatenate((np.zeros(length), tone))[:, None]
            with AudioWriter(folder / 'bank.wav', rate, 1, len(samples)) as writer:
                writer.write(samples)
            document = {
                'Corpus3D': {'data': {'1 1': [-1, 0, 0], '1 2': [1, 0, 0]}},
                'CorpusInfos': {'data': {'1 1': [1, rate, 500, 0, length - 1, 1],
                                         '1 2': [1, rate, 500, length, 2 * length - 1, 1]}},
                'CeciliaAudioBanks': {'1': 'bank.wav'},
            }
            path = folder / 'packed.json'
            path.write_text(json.dumps(document), encoding='utf-8')
            snap = granular_snapshot(path, pos=1, posrnd=0.5, dur=10, durrnd=1, transp=4800, pitrnd=0.5)
            for engine, label in ((render, 'offline_edge'), (live_render, 'live_edge')):
                _, files = engine(snap, folder, label, channels=CHANNELS)
                np.testing.assert_array_equal(load_samples(files['master']), 0)

            snap = granular_snapshot(path, x=0.9, transp=1200)
            audio = compare_engines(snap, folder, 'source_rate')
            bins = spectrum(audio, 0.25, 1.9)
            self.assertGreater(peak(bins, 750), 20 * max(peak(bins, 375), peak(bins, 1125)))

    def check_granular_neighbor_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path, _, _ = corpus_fixture(folder)
            snap = granular_snapshot(path, neighbors=2, matchrate=2, dur=0.06)
            settings = snap['modules'][0]['settings']['userTogglePopups']
            for mode, label, expected in ((0, 'closest', (220, 220)),
                                          (1, 'cycle', (220, 660)),
                                          (2, 'random', (660, 660))):
                settings['neighbormode'] = mode
                audio = compare_engines(snap, folder, label)
                for (start, end), frequency in zip(((0.16, 0.44), (0.67, 0.95)), expected):
                    bins = spectrum(audio, start, end)
                    self.assertGreater(peak(bins, frequency), 10 * peak(bins, 880 - frequency), label)

    def check_granular_live_replies_hold_and_fallback(self):
        from check_spectral_audio import live_render, load_samples

        class ReplyingClient:
            result = None
            closed = False

            def __init__(self):
                self.requests = []

            def request(self, point, count):
                self.requests.append((point, count))
                request = len(self.requests)
                if request <= 2:
                    self.result = (request, ((2, 999), (1, 2), (1, 2)))
                else:
                    self.result = (1, ((1, 2),))
                return request

            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path, _, _ = corpus_fixture(folder)
            snap = granular_snapshot(path, matchrate=5, dens=300, neighbors=3)
            snap['modules'][0]['settings']['userTogglePopups'].update(matchsource=1, neighbormode=0)
            client = ReplyingClient()

            def toggle_hold(shell, _chain, index):
                if index == round(0.35 * RATE / 256):
                    shell.runtimeModules[0].hold(True)
                elif index == round(1.1 * RATE / 256):
                    self.assertEqual(len(client.requests), 2)
                    shell.runtimeModules[0].hold(False)

            with patch.object(osc, 'BridgeClient', return_value=client):
                _, files = live_render(snap, folder, 'granular_max', channels=CHANNELS, before_buffer=toggle_hold)
            audio = load_samples(files['master'])
            held = spectrum(audio, 0.55, 1.0)
            fallback = spectrum(audio, 1.55, 2.15)
            self.assertGreater(peak(held, 660), 15 * peak(held, 220))
            self.assertGreater(peak(fallback, 220), 15 * peak(fallback, 660))
            self.assertGreater(len(client.requests), 2)
            self.assertLessEqual(len(client.requests), 10)
            self.assertTrue(all(count == 3 for _, count in client.requests))
            self.assertTrue(client.closed)

            with patch.object(osc, 'BridgeClient', side_effect=OSError('reply port is in use')):
                _, files = live_render(snap, folder, 'granular_port_busy', channels=CHANNELS)
            bins = spectrum(load_samples(files['master']), 0.5, 1.5)
            self.assertGreater(peak(bins, 220), 15 * peak(bins, 660))

    def check_native_corpus_plays_both_modules_without_a_bridge(self):
        from Resources.MosaiqueAnalysis import CorpusAnalysis, build_corpus
        from Resources.MosaiqueCorpus import load_corpus

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            corpus_fixture(folder)
            path = build_corpus([folder], folder / 'native.json', CorpusAnalysis('fixed', 0.25))
            second_tone = load_corpus(path).get(2, 1)
            x, y, z = second_tone.xyz
            concat = _snapshot(path)
            concat['modules'][0]['settings']['userSliders'].update(x=[x, 0], y=[y, 0], z=[z, 0])
            granular = granular_snapshot(path, x=x, y=y, z=z)
            with patch.object(osc, 'BridgeClient', side_effect=AssertionError('Native corpora play locally.')):
                for label, snapshot in (('concat', concat), ('grains', granular)):
                    # A reused Max preset must still play the native corpus locally.
                    snapshot['modules'][0]['settings']['userTogglePopups']['matchsource'] = 1
                    samples = compare_engines(snapshot, folder, label + '_native', chunked=True)
                    bins = spectrum(samples, 0.5, 1.8)
                    self.assertGreater(peak(bins, 660), 15 * peak(bins, 220))

    def check_saved_axis_warp_agrees_in_live_single_and_chunked_renders(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            manifest = clustered_corpus_fixture(folder)
            for label, snapshot in (('concat', _snapshot(manifest)), ('grains', granular_snapshot(manifest))):
                settings = snapshot['modules'][0]['settings']
                settings['userSliders']['x'] = [0.3, 0]
                settings['userTogglePopups']['warpx'] = 1
                samples = compare_engines(snapshot, folder, f'{label}_warped', chunked=True)
                bins = spectrum(samples, 0.5, 1.8)
                self.assertGreater(peak(bins, 660), 15 * peak(bins, 220))

    def check_toggling_warp_changes_matches_and_pauses_max_queries(self):
        from check_spectral_audio import live_render, load_samples
        from Resources import MosaiqueCorpus

        class ReplyingClient:
            result = None
            requests = 0

            def request(self, point, count):
                self.requests += 1
                self.result = (self.requests, ((1, 1),))
                return self.requests

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            manifest = clustered_corpus_fixture(folder)
            for label, snapshot in (('concat', _snapshot(manifest)), ('grains', granular_snapshot(manifest))):
                settings = snapshot['modules'][0]['settings']
                settings['userSliders']['x'] = [0.3, 0]
                settings['userTogglePopups']['matchsource'] = 1
                client = ReplyingClient()
                before_warp = 0
                warped_queries = []

                def nearest(corpus, *args, **kwargs):
                    if any(kwargs.get('warp_axes', ())):
                        warped_queries.append(args)
                    return original_nearest(corpus, *args, **kwargs)

                def toggle_warp(shell, _chain, index):
                    nonlocal before_warp
                    module = shell.runtimeModules[0]
                    if index == 0:
                        self.assertEqual(rank_sort.call_count, 3)
                    if index == round(0.55 * RATE / 256):
                        before_warp = client.requests
                        self.assertGreater(before_warp, 0)
                        module.warpx(True)
                    elif index == round(1.42 * RATE / 256):
                        self.assertEqual(client.requests, before_warp)
                        module.warpx(False)

                original_nearest = MosaiqueCorpus.Corpus.nearest
                with (patch.object(osc, 'BridgeClient', return_value=client),
                      patch.object(MosaiqueCorpus, '_uniform_ranks', wraps=MosaiqueCorpus._uniform_ranks) as rank_sort,
                      patch.object(MosaiqueCorpus.Corpus, 'nearest', nearest)):
                    _, files = live_render(snapshot, folder, label + '_toggle_warp', channels=CHANNELS,
                                           before_buffer=toggle_warp)
                self.assertEqual(rank_sort.call_count, 3)
                self.assertEqual(len(warped_queries), 1)
                self.assertGreater(client.requests, before_warp)
                samples = load_samples(files['master'])
                for start, end, freq in ((0.25, 0.52, 220), (0.95, 1.34, 660), (1.82, 2.19, 220)):
                    bins = spectrum(samples, start, end)
                    self.assertGreater(peak(bins, freq), 15 * peak(bins, 880 - freq), f'{label}, {start}s')

    def check_granular_chunk_monitor_reports_corpus_preparation(self):
        from Resources.AudioFileIO import AudioReader
        from Resources.OfflineRender import OfflineRenderManager, RenderJob, RenderSettings

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            manifest, _, _ = corpus_fixture(folder)
            snapshot = granular_snapshot(manifest)
            channels, rate = 50, 96000
            snapshot['output']['nchnls'] = channels
            settings = RenderSettings(sr=rate, nchnls=channels, buffersize=512, num_threads=2,
                                      accel_mode='chunks', samp_size=3)
            target = folder / 'monitor.wav'
            job = RenderJob('mosaique-monitor', 'Mosaïque Ultimate Grainer', str(target), snapshot)
            events = []
            result = OfflineRenderManager(settings, on_progress=events.append).run_blocking([job])
            self.assertEqual((result.completed, result.failed), (1, 0), job.error)
            with AudioReader(target) as reader:
                self.assertEqual((reader.info.channels, reader.info.sample_rate, reader.info.frames),
                                 (channels, rate, round(snapshot['output']['totalTime'] * rate)))

            for part in ('Chunk 1/2', 'Chunk 2/2'):
                states = [worker for event in events for worker in event['workers'] if worker.get('part') == part]
                details = [state['detail'] for state in states]
                phases = [state['phase'] for state in states]
                self.assertLess(details.index('Reading corpus index'), details.index('Packing corpus audio'))
                self.assertLess(details.index('Packing corpus audio'), details.index('Loading grain table'))
                self.assertLess(details.index('Loading grain table'), phases.index('rendering'))
                packed = [state for state in states if state['detail'] == 'Packing corpus audio']
                self.assertTrue(any(state['phase_fraction'] > 0 for state in packed))
                self.assertTrue(all(state['fraction'] == 0.0 for state in packed))
                if part == 'Chunk 2/2':
                    self.assertLess(details.index('Replaying earlier audio'), details.index('Rendering audio'))
            self.assertTrue(any(worker.get('detail') == 'Stitching master' and worker.get('phase_fraction') == 1.0
                                for event in events for worker in event['workers']))


@unittest.skipUnless(DSP_AVAILABLE, 'Requires native Cecilia audio fixtures')
class MosaiqueAudioTests(unittest.TestCase):
    def run_audio(self, check):
        # The live harness installs a headless CeciliaLib session. Keep it
        # out of the parent process used by the routing and preference tests.
        result = subprocess.run([sys.executable, '-B', '-X', 'faulthandler', __file__, check],
                                cwd=ROOT, env={**os.environ, 'PYTHONMALLOC': 'debug'},
                                capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_load_original_files_and_packed_ranges(self):
        self.run_audio('load_original_files_and_packed_ranges')

    def test_corpus_inputs_in_synthesis_and_spectral_modules(self):
        self.run_audio('corpus_inputs_in_synthesis_and_spectral_modules')

    def test_wavetable_matching_and_bounded_spectral_analysis(self):
        self.run_audio('wavetable_matching_and_bounded_spectral_analysis')

    def test_live_wavetable_match_uses_bridge_then_warped_corpus(self):
        self.run_audio('live_wavetable_match_uses_bridge_then_warped_corpus')

    def test_corpus_audio_local_live_chunked_and_automated(self):
        self.run_audio('corpus_audio_local_live_chunked_and_automated')

    def test_live_replies_select_slices_and_release_the_client(self):
        self.run_audio('live_replies_select_slices_and_release_the_client')

    def test_granular_bank_packs_unique_mono_ranges(self):
        self.run_audio('granular_bank_packs_unique_mono_ranges')

    def test_granular_local_offline_live_and_automation(self):
        self.run_audio('granular_local_offline_live_and_automation')

    def test_granular_packed_boundaries_and_source_pitch(self):
        self.run_audio('granular_packed_boundaries_and_source_pitch')

    def test_granular_neighbor_selection(self):
        self.run_audio('granular_neighbor_selection')

    def test_granular_live_replies_hold_and_fallback(self):
        self.run_audio('granular_live_replies_hold_and_fallback')

    def test_native_corpus_plays_both_modules_without_a_bridge(self):
        self.run_audio('native_corpus_plays_both_modules_without_a_bridge')

    def test_saved_axis_warp_agrees_in_live_single_and_chunked_renders(self):
        self.run_audio('saved_axis_warp_agrees_in_live_single_and_chunked_renders')

    def test_toggling_warp_changes_matches_and_pauses_max_queries(self):
        self.run_audio('toggling_warp_changes_matches_and_pauses_max_queries')

    def test_granular_chunk_monitor_reports_corpus_preparation(self):
        self.run_audio('granular_chunk_monitor_reports_corpus_preparation')


if __name__ == '__main__':
    if DSP_AVAILABLE and len(sys.argv) == 2 and hasattr(_AudioChecks, 'check_' + sys.argv[1]):
        with tempfile.TemporaryDirectory(prefix='cecilia-mosaique-home-') as directory:
            expanduser = os.path.expanduser
            with patch('os.path.expanduser', side_effect=lambda path: directory if path == '~' else expanduser(path)):
                import Resources.CeciliaLib
            getattr(_AudioChecks(), 'check_' + sys.argv[1])()
    else:
        unittest.main()
