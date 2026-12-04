"""Mosaïque metadata, OSC replies and native playback regressions."""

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
from test_new_synthesis_audio import DSP_AVAILABLE, compare_engines, exercise_slider_changes, peak, spectrum


MODULE = ROOT / 'Resources/modules/Synthesis/MosaiqueConcat.c5'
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


class _AudioChecks(unittest.TestCase):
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

    def test_corpus_audio_local_live_chunked_and_automated(self):
        self.run_audio('corpus_audio_local_live_chunked_and_automated')

    def test_live_replies_select_slices_and_release_the_client(self):
        self.run_audio('live_replies_select_slices_and_release_the_client')


if __name__ == '__main__':
    if DSP_AVAILABLE and len(sys.argv) == 2 and hasattr(_AudioChecks, 'check_' + sys.argv[1]):
        with tempfile.TemporaryDirectory(prefix='cecilia-mosaique-home-') as directory:
            expanduser = os.path.expanduser
            with patch('os.path.expanduser', side_effect=lambda path: directory if path == '~' else expanduser(path)):
                import Resources.CeciliaLib
            getattr(_AudioChecks(), 'check_' + sys.argv[1])()
    else:
        unittest.main()
