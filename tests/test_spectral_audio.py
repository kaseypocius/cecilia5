"""Spectral analysis must not consume the audible performance timeline."""
import ast
import argparse
import copy
import contextlib
import hashlib
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


def audio_method(name, namespace):
    tree = ast.parse((ROOT/'Resources/audio.py').read_text())
    node = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), '<spectral timing>', 'exec'), namespace)
    return namespace[name]


class SpectralTimingTests(unittest.TestCase):
    def test_live_timer_excludes_analysis_before_stopping_playback(self):
        panel = SimpleNamespace(setTime=Mock(), closeBounceToDiskDialog=Mock())
        cursor = SimpleNamespace(setTime=Mock())
        values = {'grapher': SimpleNamespace(cursorPanel=cursor),
                  'interface': SimpleNamespace(controlPanel=panel), 'totalTime': 4}
        lib = SimpleNamespace(getVar=values.get, getControlPanel=lambda: panel,
                              callAfter=Mock(), stopCeciliaSound=Mock())
        method = audio_method('setTime', {'CeciliaLib': lib})
        server = SimpleNamespace(timeOpened=True, analysis_warmup=8.0)
        method(server, 0, 0, 6, 0)
        panel.setTime.assert_called_with(0, 0, 0, 0)
        lib.callAfter.assert_not_called()
        method(server, 0, 0, 9, 250)
        panel.setTime.assert_called_with(1.25, 0, 1, 25)
        lib.callAfter.assert_not_called()
        method(server, 0, 0, 12, 0)
        self.assertIn(((lib.stopCeciliaSound,), {}), lib.callAfter.call_args_list)

    def test_non_buffer_graph_has_no_added_analysis_delay(self):
        instance = SimpleNamespace(id='a', module_class=type('Module', (), {}), state={})
        lib = SimpleNamespace(session=SimpleNamespace(connections=[]),
            getVar={'sr': 48000, 'bufferSize': '256', 'totalTime': 4}.get)
        method = audio_method('_plan_spectral_analysis', {'CeciliaLib': lib, 'math': math})
        server = SimpleNamespace()
        method(server, [instance])
        self.assertEqual(server.analysis_warmup, 0)
        self.assertEqual(server.analysis_readers, [])

    def test_later_live_controls_do_not_repeat_the_analysis_delay(self):
        method = audio_method('_schedule_spectral_start',
                              {'CallAfter': lambda function, time: function()})
        server = SimpleNamespace(analysis_warmup=8, analysis_control_start=8,
                                 analysis_readers=[], runtimeModules=[])
        method(server)
        self.assertEqual(server.analysis_control_start, 0)


class SpectralCleanupTests(unittest.TestCase):
    def check_cleanup(self, mode, failure=False):
        """Exercise the real CLI lifetime with files left by each audit mode."""
        tree = ast.parse((ROOT/'tests/check_spectral_audio.py').read_text())
        node = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'main')
        with tempfile.TemporaryDirectory(prefix='cecilia-cleanup-test-') as directory:
            root = Path(directory)
            modules = root/'Resources/modules/Spectral'
            modules.mkdir(parents=True)
            (modules/'BinWarper.c5').write_text('')
            generated = []

            def fixtures(folder):
                folder.mkdir(parents=True)
                path = folder/'input.wav'
                path.write_bytes(b'fixture')
                generated.append(path)
                return [path]

            def render(snap, folder, label):
                folder.mkdir(parents=True, exist_ok=True)
                files = {name: str(folder/(name+'.wav')) for name in ['master', 'tap']}
                for path in files.values():
                    Path(path).write_bytes(b'partial render')
                    generated.append(Path(path))
                if failure:
                    raise RuntimeError('render failed after writing audio')
                return {'master': {'audible': True}}, files

            def audit(sources):
                render(None, sources[0].parent.parent/'outputs', 'audit')
                return [{'status': 'pass'}]

            namespace = {'ROOT': root, 'argparse': argparse, 'tempfile': tempfile,
                         'Path': Path, 'json': json, 'hashlib': hashlib,
                         'fixtures': fixtures, 'module_snapshot': lambda *args: {},
                         'render': render, 'live_render': render,
                         'full_audit': lambda modules, sources, *args: audit(sources),
                         'functional_audit': lambda sources, report: audit(sources)}
            exec(compile(ast.Module(body=[node], type_ignores=[]), '<spectral CLI>', 'exec'), namespace)
            args = ['spectral-audit'] + ([mode] if mode else [])
            with patch.object(sys, 'argv', args), contextlib.redirect_stdout(io.StringIO()):
                if failure and mode in ('--full', '--functional'):
                    with self.assertRaisesRegex(RuntimeError, 'render failed'):
                        namespace['main']()
                else:
                    self.assertEqual(namespace['main'](), int(failure))
            self.assertEqual(len(generated), 3)
            self.assertTrue(all(not path.exists() for path in generated))
            self.assertFalse(generated[0].parent.parent.exists())
            self.assertEqual(list(root.rglob('*.wav')), [])
            if mode in ('', '--live'):
                report = json.loads((root/'tests/reports/spectral_audio_probe.json').read_text())
                self.assertEqual(report[0]['status'], 'error' if failure else 'audible')

    def test_cli_removes_generated_audio_after_success(self):
        for mode in ['', '--live', '--full', '--functional']:
            with self.subTest(mode=mode):
                self.check_cleanup(mode)

    def test_cli_removes_partial_audio_after_failure(self):
        for mode in ['', '--live', '--full', '--functional']:
            with self.subTest(mode=mode):
                self.check_cleanup(mode, failure=True)


def probe(mode):
    import numpy as np
    sys.path.insert(0, str(ROOT/'tests'))
    from check_spectral_audio import fixtures, module_snapshot, render, live_render, load_samples
    with tempfile.TemporaryDirectory(prefix='cecilia-spectral-regression-') as directory:
        folder = Path(directory)
        os.environ['HOME'] = str(folder)
        if mode == 'spectrum':
            check_spectrum_peaks()
            return
        sources = fixtures(folder/'inputs')
        if mode == 'windows':
            check_large_windows(folder, sources)
        elif mode == 'synthesis':
            check_synthesis_windows(folder, sources)
        elif mode == 'dry_delays':
            check_dry_spectral_delays(folder, sources)
        elif mode == 'warpers':
            for name in ['BinWarper', 'SpectralWarper']:
                snap = module_snapshot(ROOT/'Resources/modules/Spectral'/(name+'.c5'), sources)
                first, files = render(snap, folder, name)
                reference = load_samples(files['master'])
                reference_tap = load_samples(files['a'])
                second, files = render(snap, folder, name+'_chunks', mode='chunks')
                chunked = load_samples(files['master'])
                chunked_tap = load_samples(files['a'])
                live, _ = live_render(snap, folder, name+'_live')
                assert all(row['master']['audible'] for row in [first, second, live]), name
                np.testing.assert_allclose(reference, chunked, atol=2e-6, rtol=0)
                np.testing.assert_allclose(reference_tap, chunked_tap, atol=2e-6, rtol=0)
        elif mode == 'graphs':
            from Resources.OfflineRender import OfflineRenderManager, RenderSettings, RenderJob
            first = ROOT/'Resources/modules/Spectral/SpectralWarper.c5'
            snap = module_snapshot(first, sources)
            other = module_snapshot(ROOT/'Resources/modules/Filters/StateVar2.c5', sources)['modules'][0]
            other['id'] = 'b'
            snap['modules'].append(other)
            snap['source_ids'].append('b')
            snap['output_connections'].append('b')
            for index, plugins in enumerate([{}, {'0': ['Filter', [1.0, 2500, 1.2, 1],
                    [[1.0, 0, None, 1], [2500, 1, None, 1], [1.2, 0, None, 1]]]}]):
                snap['output']['plugins'] = plugins
                snap['output']['userGraph'] = {'plugin_0_filter_freq': {
                    'data': [[0, .2], [.5, .9], [1, .3]], 'curved': True}} if plugins else {}
                measured, files = render(snap, folder, 'mixed_'+str(index))
                reference = load_samples(files['master'])
                assert all(value['audible'] for value in measured.values()), measured
                job = RenderJob('branches', 'branches', str(folder/f'branches_{index}.wav'), snap, export_stems=True)
                result = OfflineRenderManager(RenderSettings(sr=48000, nchnls=2, num_threads=2, buffersize=256,
                    accel_mode='branches', samp_size=3)).run_blocking([job])
                assert result.completed == 1 and not result.failed, job.error
                np.testing.assert_allclose(reference, load_samples(job.output_path), atol=2e-6, rtol=0)
            snap['output']['plugins'] = {}
            snap['output']['userGraph'] = {}
            # A second buffer must record after its upstream buffer is ready.
            second = module_snapshot(ROOT/'Resources/modules/Spectral/BinWarper.c5', sources)['modules'][0]
            second['id'] = 'b'
            snap['modules'][1] = second
            snap['source_ids'] = ['a']
            snap['connections'] = [['a', 'b']]
            snap['output_connections'] = ['b']
            for runner in [render, live_render]:
                measured, _ = runner(snap, folder, 'series_'+runner.__name__)
                assert measured['master']['audible'], measured


def check_dry_spectral_delays(folder, sources):
    import numpy as np
    from check_all_modules import snapshot
    from check_spectral_audio import load_samples, render
    from Resources.AudioFileIO import AudioReader

    modules = ROOT / 'Resources/modules'
    corpus = folder / 'dry_corpus.json'
    with AudioReader(sources[0]) as reader:
        span = reader.info.frames // 2
        rate = reader.info.sample_rate
        channels = reader.info.channels
    corpus.write_text(json.dumps({
        'Corpus3D': {'data': {'1 1': [-1, 0, 0], '1 2': [1, 0, 0]}},
        'CorpusInfos': {'data': {
            f'1 {index + 1}': [channels, rate, 1000 * span / rate,
                              index * span, (index + 1) * span - 1, 1]
            for index in range(2)
        }},
        'CeciliaAudioBanks': {'1': str(sources[0])},
    }), encoding='utf-8')

    for name, category in [('SpectralDelay', 'Spectral'), ('MosaiqueSpectralDelay', 'Mosaique')]:
        path = modules / category / (name + '.c5')
        is_corpus = category == 'Mosaique'
        snap = snapshot(path, None if is_corpus else sources[0])
        snap['output'].update(totalTime=3.2, nchnls=4)
        config = snap['modules'][0]['settings']
        config['userSliders'].update(mix=[0.0, 0], maxd=[0.1, 0])
        config['userTogglePopups'].update(fftsize=10 if is_corpus else 4, overlaps=2)
        config['userGraph']['env'] = {'data': [[0, 0.5], [0.4, 1], [1, 0.7]], 'curved': True}
        if is_corpus:
            config['userInputs']['manifest']['path'] = str(corpus)
            config['userSliders']['x'] = [-1.0, 1]
            config['userGraph']['x'] = {'data': [[0, 0], [1, 1]], 'curved': False}

        downstream = snapshot(modules / 'Synthesis/BucketBrigadeDevice.c5', sources[0])['modules'][0]
        downstream['id'] = 'b'
        snap['modules'].append(downstream)
        snap['connections'] = [['a', 'b']]
        snap['output_connections'] = ['b']
        snap['positions']['b'] = [100, 0]

        def bounce(label, *, force_full=False, automated=False, mode='single'):
            test_path = folder / label / category / path.name
            test_path.parent.mkdir(parents=True)
            expected_dry = not force_full and not automated
            test_path.write_text(path.read_text(encoding='utf-8') + f"""

class Probe(Module):
    def _offline_fixed_values(self, *names):
        return None if {force_full!r} else super()._offline_fixed_values(*names)

    def _setWidgetValues(self):
        super()._setWidgetValues()
        assert (self.fin is None) == {expected_dry!r}, 'Unexpected phase-vocoder graph'

Module = Probe
""", encoding='utf-8')
            settings = copy.deepcopy(snap)
            settings['modules'][0]['module_path'] = str(test_path)
            if automated:
                controls = settings['modules'][0]['settings']
                controls['userSliders']['mix'] = [0.0, 1]
                controls['userGraph']['mix'] = {'data': [[0, 0], [1, 1]], 'curved': False}
            measured, paths = render(settings, folder, label, channels=4, mode=mode)
            assert max(measured['a']['peak']) > 1e-4, label
            return {role: load_samples(output).astype(np.float32).view(np.uint32)
                    for role, output in paths.items()}

        unpruned = bounce(name + '_unpruned', force_full=True)
        dry = bounce(name + '_dry')
        chunked = bounce(name + '_dry_chunks', mode='chunks')
        for role, samples in unpruned.items():
            np.testing.assert_array_equal(dry[role], samples, err_msg=f'{name} {role} dry path')
            np.testing.assert_array_equal(chunked[role], samples, err_msg=f'{name} {role} chunked dry path')
        automated = bounce(name + '_automated', automated=True)
        assert np.any(automated['a'] != dry['a']), name


def check_large_windows(folder, sources):
    import numpy as np
    from check_spectral_audio import live_render, load_samples, module_snapshot, render
    from Resources.AudioFileIO import AudioWriter

    short = folder / 'short.wav'
    samples = .5 * np.sin(2 * np.pi * 440 * np.arange(2400) / 48000)
    with AudioWriter(short, 48000, 1, len(samples)) as writer:
        writer.write(samples[:, None])

    spectral = ROOT / 'Resources/modules/Spectral'
    convolution = ROOT / 'Resources/modules/Resonators&Verbs/ConvolutionReverb.c5'
    for path in sorted(spectral.glob('*.c5')) + [convolution]:
        name = path.stem
        inputs = [short] if name in ('BinWarper', 'SpectralWarper') else sources
        snap = module_snapshot(path, inputs, seconds=4.15)
        settings = snap['modules'][0]['settings']
        popups, sliders = settings['userTogglePopups'], settings['userSliders']
        first_exponent = 6 if name == 'SpectralDelay' else 4
        choices = [str(2 ** exponent) for exponent in range(first_exponent, 17)]
        popups['fftsize'] = choices.index('65536')
        sliders['mix'] = [1, 0]
        if name in ('SpectralGate', 'Vectral'):
            sliders['gthresh'] = [-90, 0]
        elif name == 'AddResynth':
            sliders['inc'] = [3, 0]
        elif name == 'BinModulator':
            popups['routing'] = 2
            sliders.update(amspread=[1, 0], fmspread=[1, 0])
        elif name == 'SpectralDelay':
            popups['overlaps'] = 0
            sliders['maxd'] = [.1, 0]
        elif name == 'ConvolutionReverb':
            sliders['drywet'] = [1, 0]

        def start(shell, chain, index):
            if index == 0:
                widget = next(w for w in chain.modules[0].interface if w['name'] == 'fftsize')
                assert widget['value'] == choices, name
                module = shell.runtimeModules[0]
                analysts = [getattr(module, key) for key in ('fin', 'fin1', 'fin2') if hasattr(module, key)]
                assert all(obj.size == 65536 for obj in analysts), name
                if name == 'ConvolutionReverb':
                    assert module.verb._size == 32768
                if hasattr(module, 'delsrc'):
                    assert module.delsrc._maxdelay >= 65536 / 48000, name

        offline, files = render(snap, folder, name + '_offline')
        live, live_files = live_render(snap, folder, name + '_live', before_buffer=start)
        assert offline['master']['audible'] and live['master']['audible'], name
        region = slice(4800, -4800)
        np.testing.assert_allclose(load_samples(live_files['master'])[region],
                                   load_samples(files['master'])[region], atol=2e-6, rtol=2e-6, err_msg=name)

    snap = module_snapshot(spectral / 'CrossSynth.c5', sources, seconds=5)
    changes = {32: '16384', 128: '32768', 256: '65536'}

    def change(shell, chain, index):
        if index in changes:
            module = shell.runtimeModules[0]
            module.fftsize(0, changes[index])
            assert module.fin1.size == module.fin2.size == int(changes[index])

    _, paths = live_render(snap, folder, 'resize_cross', before_buffer=change)
    assert np.max(np.abs(load_samples(paths['master'])[192000:230400])) > 1e-4


def check_spectrum_peaks():
    import numpy as np
    from pyo import Server, Sine, Spectrum
    from Resources.Widgets import SpectrumView

    server = Server(sr=48000, nchnls=1, buffersize=256, duplex=0, audio='manual').boot().start()
    tone = Sine(1900, mul=.5)
    spectrum = Spectrum(tone, function=lambda _: None)
    view = SimpleNamespace(obj=spectrum, _bounds=(0, .5), GetSize=lambda: (500, 400),
                           IsBeingDeleted=lambda: False, setImage=Mock(), Refresh=Mock(), fscaling=False)
    view.setFrequencyBounds = lambda bounds: SpectrumView.setFrequencyBounds(view, bounds)
    try:
        for size in (16384, 32768, 65536):
            SpectrumView.setFFTSize(view, size)
            for _ in range(size // 128):
                server.process()
            spectrum.refreshView()
            for logarithmic in (False, True):
                SpectrumView.setFscaling(view, logarithmic)
                SpectrumView.draw_peaks(view, spectrum.points, size)
                pixels = np.asarray(view.setImage.call_args.args[0][0])
                peak = pixels[np.argmin(pixels[:, 1])]
                position = math.log(1900 / 20) / math.log(24000 / 20) if logarithmic else 1900 / 24000
                assert np.ptp(pixels[:, 1]) > 100 and abs(peak[0] - position * 500) <= 1, (size, peak)
    finally:
        spectrum.poll(False)
        server.stop()
        server.shutdown()


def check_synthesis_windows(folder, sources):
    import numpy as np
    from check_spectral_audio import live_render, load_samples, module_snapshot, render
    from Resources.AudioFileIO import AudioWriter
    from Resources.Wavetable import FRAME_SIZES, read_bank

    bank = folder / 'bank.wav'
    phase = np.arange(65536) * (2 * np.pi / 65536)
    samples = np.concatenate([np.sin(phase), np.cos(2 * phase)])
    with AudioWriter(bank, 48000, 1, len(samples)) as writer:
        writer.write(samples[:, None])
    assert FRAME_SIZES[-3:] == ['16384', '32768', '65536']
    harmonics = read_bank(bank, 0, '65536')
    np.testing.assert_array_equal(np.argmax(np.abs(harmonics), axis=1), [1, 2])

    module = ROOT / 'Resources/modules/Synthesis/HardSync.c5'
    snap = module_snapshot(module, sources, seconds=1)
    snap['modules'][0]['settings']['userTogglePopups'].update(waveform=5, wavesize=5)
    offline, files = render(snap, folder, 'sync_window')
    live, live_files = live_render(snap, folder, 'sync_window_live')
    assert offline['master']['audible'] and live['master']['audible']
    region = slice(4800, -4800)
    np.testing.assert_allclose(load_samples(live_files['master'])[region],
                               load_samples(files['master'])[region], atol=2e-6, rtol=2e-6)


@unittest.skipUnless(os.environ.get('CECILIA_DSP_TESTS') == '1', 'Set CECILIA_DSP_TESTS=1 for native audio')
class SpectralNativeTests(unittest.TestCase):
    def test_spectral_warmup_offset_and_adaptive_replay(self):
        import numpy as np
        from check_spectral_audio import module_snapshot, load_samples
        from Resources import OfflineRender as engine
        rate = 48000
        frames = rate * 4 + 71
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path = folder / 'drive.wav'
            engine._write_wav_float32(np.random.default_rng(131).normal(0, .05, (2, rate)), str(path), rate)
            snap = module_snapshot(ROOT/'Resources/modules/Spectral/SpectralWarper.c5', [path, path],
                                   seconds=frames/rate)
            snap['output'].update(startOffset=.0237, gainSlider=0)
            for mode in ('single', 'auto', 'chunks'):
                master, tap = [str(folder/(mode+s+'.wav')) for s in ('', '_tap')]
                job = engine.RenderJob(mode, mode, master, snap, module_outputs={'a': tap})
                manager = engine.OfflineRenderManager(engine.RenderSettings(
                    sr=rate, nchnls=2, buffersize=256, num_threads=2, chunk_min_dur=4,
                    accel_mode=mode, crossfade=.077, crossfade_shape='equal_power', samp_size=3))
                if mode == 'auto':
                    self.assertEqual(manager._render_plan(job, 1), ('single', 2))
                self.assertEqual(manager.run_blocking([job]).completed, 1, job.error)
                mix, stem = map(load_samples, (master, tap))
                self.assertEqual(mix.shape, (frames, 2))
                self.assertTrue(np.isfinite(mix).all() and np.max(np.abs(mix)) > 1e-5)
                # The tap is pre-server. pyo applies its own 5 ms startup
                # gain ramp after preroll, accumulating increments in float32.
                ramp = np.zeros(frames, dtype=np.float32)
                ramp[:240] = 1 / 240
                np.cumsum(ramp, out=ramp)
                np.testing.assert_array_equal(mix, stem.astype(np.float32) * ramp[:, None])
                if mode == 'single':
                    reference = mix
                else:
                    np.testing.assert_array_equal(mix, reference)

    def run_probe(self, mode):
        completed = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--probe', mode],
                                   cwd=ROOT, capture_output=True, text=True, timeout=90)
        self.assertEqual(completed.returncode, 0, completed.stdout+completed.stderr)

    def test_long_source_warpers_are_audible_live_and_offline(self):
        self.run_probe('warpers')

    def test_mixed_branches_and_serial_buffers_are_audible(self):
        self.run_probe('graphs')

    def test_maximum_windows_render_across_fft_modules(self):
        self.run_probe('windows')

    def test_fixed_dry_spectral_delays_are_bit_exact(self):
        self.run_probe('dry_delays')

    def test_new_spectrum_sizes_show_narrow_peaks(self):
        self.run_probe('spectrum')

    def test_largest_waveform_and_wavetable_transforms(self):
        self.run_probe('synthesis')


if __name__ == '__main__':
    if '--probe' in sys.argv:
        probe(sys.argv[-1])
    else:
        unittest.main()
