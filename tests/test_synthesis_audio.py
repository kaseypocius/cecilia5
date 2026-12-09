"""Native offline and real-time regressions for the synthesis modules."""
import ast
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SYNTHESIS = ROOT / 'Resources/modules/Synthesis'

# Each check starts with isolated controls so the measured effect has one cause.
# The second setting is applied as offline automation or as a live slider edit.
CONTROL_CASES = {
    'WavetableMorph': ({'frequency': 200, 'scandepth': 0, 'position': 0}, 'position', 1),
    'ModalPercussion': ({'frequency': 218, 'strikerate': 4, 'decay': .10}, 'decay', 1.2),
    'SubtractiveSynth': ({'frequency': 200, 'oscbalance': 1, 'sublevel': 0,
                          'cutoff': 9000, 'resonance': 0, 'pulsewidth': .5}, 'pulsewidth', .25),
    'FormantSynth': ({'frequency': 100, 'vowel': 0}, 'vowel', 2),
    'WaveTerrain': ({'frequency': 200, 'orbitratio': .5, 'xradius': 0, 'yradius': 0}, 'yradius', .32),
    'HardSync': ({'frequency': 200, 'syncratio': 1}, 'syncratio', 2.6),
}

AVAILABLE = (os.environ.get('CECILIA_DSP_TESTS') == '1'
             and all(importlib.util.find_spec(name) for name in ('numpy', 'pyo', 'wx')))


def automate(snap, control, points, *, curved):
    from pyo import rescale

    entry = snap['modules'][0]
    tree = ast.parse(Path(entry['module_path']).read_text(encoding='utf-8'))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'cslider':
            options = {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords}
            if options['name'] == control:
                break
    else:
        from Resources.MosaiqueSource import controls

        shared_controls = any(isinstance(node, ast.Attribute) and node.attr == 'controls'
                              and isinstance(node.value, ast.Name) and node.value.id == 'MosaiqueSource'
                              for node in ast.walk(tree))
        options = next((widget for widget in controls() if widget['name'] == control), None) if shared_controls else None
        if options is None:
            raise AssertionError(f'Missing slider {control}')

    normalized = rescale([value for _, value in points], xmin=options['min'], xmax=options['max'],
                         xlog=options.get('rel') == 'log')
    settings = entry['settings']
    settings['userSliders'][control][1] = 1
    settings['userGraph'][control] = {'data': [[x, y] for (x, _), y in zip(points, normalized)],
                                     'curved': curved}


def check_replay(name, folder):
    import numpy as np
    from check_all_modules import CHANNELS, FRAMES, SR, render, snapshot
    from check_spectral_audio import live_render, load_samples

    snap = snapshot(SYNTHESIS / (name + '.c5'), None)
    settings = snap['modules'][0]['settings']
    assert all(slot.get('optional') for slot in settings['userInputs'].values()), settings['userInputs']
    params, control, target = CONTROL_CASES[name]
    settings['userSliders'].update({key: [value, 0, None, 1] for key, value in params.items()})
    automate(snap, control, [(0, params[control]), (1, target)], curved=True)
    settings['userGraph']['env'] = {'data': [[0, 1], [.27, 1], [.30, 0],
                                             [.38, 0], [.41, 1], [1, 1]], 'curved': False}
    # Popup indices for three voices and Major spread.
    settings['userTogglePopups'].update(polynum=2, poly=6)

    single = render(snap, 'single', folder, 'single')
    chunks = render(snap, 'chunks', folder, 'chunks')
    for track in ('master', 'a'):
        np.testing.assert_allclose(chunks[track], single[track], atol=2e-6, rtol=0)
        assert np.all(np.max(np.abs(single[track]), axis=1) > 1e-4), track
        assert np.max(np.abs(single[track])) < 1, track
        assert np.max(np.abs(single[track][:, int(.32 * FRAMES):int(.36 * FRAMES)])) < 1e-6, track

    def check_source(shell, chain, index):
        if index == 0:
            instance = chain.modules[0]
            module = shell.runtimeModules[0]
            assert instance.id in chain.source_ids and instance.primary_input is None
            assert len(module.polyphony_spread) == module.number_of_voices == 3
            assert len(set(module.polyphony_spread)) == 3
            assert len(module.out) == CHANNELS

    _, paths = live_render(snap, folder, 'live', rate=SR, channels=CHANNELS, before_buffer=check_source)
    live = load_samples(paths['master']).T
    # The offline file writer and live capture apply the server's startup gain
    # differently. Compare the signal after both startup and shutdown ramps.
    interior = slice(SR // 10, -(SR // 10))
    np.testing.assert_allclose(live[:, interior], single['master'][:, interior], atol=2e-6, rtol=0)


def check_timbre(name, audio, rate):
    import numpy as np

    def segment(start, end):
        return audio[round(start * rate):round(end * rate), 0]

    def spectrum(start, end):
        samples = segment(start, end)
        windowed = samples * np.hanning(len(samples))
        return np.abs(np.fft.rfft(windowed)), rate / len(samples)

    def magnitude(spectrum_data, frequency):
        bins, hertz_per_bin = spectrum_data
        index = round(frequency / hertz_per_bin)
        return np.max(bins[index - 1:index + 2])

    before = spectrum(.25, .70)
    after = spectrum(.95, 1.40)
    if name in ('WavetableMorph', 'SubtractiveSynth', 'HardSync'):
        # Sine and square start with little energy at even harmonics. The
        # saw morph, narrow pulse and sync sweep each introduce them.
        assert magnitude(before, 400) < .02 * magnitude(before, 200)
        assert magnitude(after, 400) > .2 * magnitude(after, 200)
        if name == 'HardSync':
            assert magnitude(after, 600) > 5 * magnitude(after, 520)
    elif name == 'ModalPercussion':
        # Compare each tail to the start of the same strike. Sustained modes
        # can add to or cancel a new strike depending on their phase.
        early_before = np.linalg.norm(segment(.52, .56))
        late_before = np.linalg.norm(segment(.67, .71))
        early_after = np.linalg.norm(segment(1.27, 1.31))
        late_after = np.linalg.norm(segment(1.42, 1.46))
        assert min(early_before, early_after) > .01
        assert late_after / early_after > 2.5 * late_before / early_before
    elif name == 'FormantSynth':
        # The second formant moves from 1.1 kHz (A) to 2.3 kHz (I).
        assert magnitude(before, 1100) > 2 * magnitude(before, 2300)
        assert magnitude(after, 2300) > 2 * magnitude(after, 1100)
    else:
        # A stationary point is DC. Opening only the Y orbit produces a tone
        # at half the X reference frequency for this fixture.
        assert np.max(np.abs(segment(.25, .70))) < 1e-6
        assert np.max(np.abs(segment(.95, 1.40))) > .02
        assert magnitude(after, 100) > 3 * magnitude(after, 200)


def check_controls(name, folder):
    import copy
    import numpy as np
    from check_all_modules import snapshot
    from check_spectral_audio import live_render, load_samples, render

    rate, channels, duration = 48000, 2, 1.5
    snap = snapshot(SYNTHESIS / (name + '.c5'), None)
    snap['output'].update(totalTime=duration, nchnls=channels)
    settings = snap['modules'][0]['settings']
    params, control, target = CONTROL_CASES[name]
    settings['userSliders'].update({key: [value, 0, None, 1] for key, value in params.items()})
    if name == 'HardSync':
        settings['userTogglePopups']['waveform'] = 0  # Sine

    automated = copy.deepcopy(snap)
    initial = params[control]
    automate(automated, control, [(0, initial), (.49, initial), (.51, target), (1, target)], curved=False)
    _, paths = render(automated, folder, 'automation', rate=rate, channels=channels)
    check_timbre(name, load_samples(paths['master']), rate)

    period = 256 / rate
    change_at = round(.75 / period)
    started = None

    def drive_realtime(shell, _chain, index):
        nonlocal started
        if index == 0:
            started = time.perf_counter()
        remaining = started + index * period - time.perf_counter()
        if remaining > 0:
            time.sleep(remaining)
        if index == change_at:
            assert shell.isAudioServerRunning()
            # This is the same DSP setter used by the live slider widget.
            shell.runtimeModules[0]._sliders[control].setValue(target)

    _, paths = live_render(snap, folder, 'slider', rate=rate, channels=channels, before_buffer=drive_realtime)
    samples = load_samples(paths['master'])
    assert np.max(np.abs(samples)) < 1
    check_timbre(name, samples, rate)


def render_live_pair(snap, folder, label):
    import numpy as np
    from check_spectral_audio import live_render, load_samples, render

    _, paths = render(snap, folder, label)
    _, live_paths = live_render(snap, folder, label + '_live')
    audio = load_samples(paths['master'])
    live = load_samples(live_paths['master'])
    interior = slice(4800, -4800)
    np.testing.assert_allclose(live[interior], audio[interior], atol=2e-6, rtol=0)
    return audio


def check_sync_waveforms(name, folder):
    import numpy as np
    from check_all_modules import snapshot

    snap = snapshot(SYNTHESIS / (name + '.c5'), None)
    snap['output'].update(totalTime=.6, nchnls=2)
    settings = snap['modules'][0]['settings']
    settings['userSliders'].update(frequency=[200, 0], syncratio=[2.6, 0])
    sounds = []
    for index in range(10):
        settings['userTogglePopups']['waveform'] = index
        audio = render_live_pair(snap, folder, f'waveform_{index}')
        samples = audio[4800:-4800, 0]
        assert .02 < np.max(np.abs(samples)) < 1, index
        for previous in sounds:
            assert np.linalg.norm(samples - previous) > .1, index
        sounds.append(samples)


def check_custom_tables(name, folder):
    import copy
    import numpy as np
    from check_all_modules import snapshot
    from check_spectral_audio import load_samples, render
    from Resources.AudioFileIO import AudioWriter
    from Resources.OfflineRender import apply_sound_to_snapshot
    from Resources.OfflineRenderDialog import OfflineRenderDialog
    from Resources.Session import read_session, write_session

    snap = snapshot(SYNTHESIS / (name + '.c5'), None)
    snap['output'].update(totalTime=4.0, nchnls=2)
    validate = OfflineRenderDialog._validate_snapshot_inputs
    assert validate(None, snap) is None  # A fresh module can use the factory bank.
    missing = copy.deepcopy(snap)
    missing['modules'][0]['settings']['userInputs']['tableb']['path'] = str(folder / 'missing.wav')
    assert "'tableb'" in validate(None, missing)

    a_path, b_path = folder / 'packed.wav', folder / 'single.wav'
    phase = np.arange(256) * (2 * np.pi / 256)
    frames = np.r_[np.sin(4 * phase), np.sin(phase), np.sin(2 * phase), np.zeros(11)]
    other_channel = np.r_[np.tile(np.sin(5 * phase), 3), np.zeros(11)]
    with AudioWriter(a_path, 48000, 2, len(frames)) as writer:
        writer.write(np.column_stack((frames, other_channel)))
    phase = np.arange(1024) * (2 * np.pi / 1024)
    with AudioWriter(b_path, 44100, 1, len(phase)) as writer:
        writer.write(np.cos(3 * phase)[:, None])

    snap = apply_sound_to_snapshot(snap, str(a_path), 'tablea')
    snap = apply_sound_to_snapshot(snap, str(b_path), 'tableb')
    settings = snap['modules'][0]['settings']
    settings['userInputs']['tablea']['offtablea'] = 256 / 48000
    settings['userTogglePopups'].update(framesizea=3, framesizeb=0)  # 256 and Single Cycle
    settings['userSliders'].update(frequency=[200, 0], position=[0, 0], scandepth=[0, 0])
    automate(snap, 'position', [(0, 0), (.24, 0), (.26, .25), (.49, .25), (.51, .5),
                                 (.74, .5), (.76, 1), (1, 1)], curved=False)
    session_path = folder / 'tables.c5chain'
    write_session(session_path, snap)
    snap = read_session(session_path, str(SYNTHESIS.parent))
    assert validate(None, snap) is None

    audio = render_live_pair(snap, folder, 'imported')
    _, paths = render(snap, folder, 'imported_chunks', mode='chunks')
    np.testing.assert_allclose(load_samples(paths['master']), audio, atol=2e-6, rtol=0)
    for start, expected in ((.2, [1, 0, 0]), (1.2, [.5, .5, 0]),
                            (2.2, [0, 1, 0]), (3.2, [0, 0, 1])):
        samples = audio[round(start * 48000):round((start + .5) * 48000), 0]
        spectrum = np.abs(np.fft.rfft(samples))
        harmonics = spectrum[[100, 200, 300]]
        assert max(harmonics) > 100
        np.testing.assert_allclose(harmonics / harmonics.sum(), expected, atol=.005, rtol=0)
        # The source offset skips the fourth harmonic. The fifth is on channel 2.
        assert max(spectrum[400], spectrum[500]) < .005 * max(harmonics)

    # A single loaded cycle fills the entire scan, including Position 1.
    settings = snap['modules'][0]['settings']
    settings['userInputs']['tablea']['path'] = ''
    assert validate(None, snap) is None
    snap['output']['totalTime'] = 1.2
    audio = render_live_pair(snap, folder, 'single_cycle')
    spectrum = np.abs(np.fft.rfft(audio[14400:38400, 0]))
    assert spectrum[300] > 100 and max(spectrum[100], spectrum[200]) < .005 * spectrum[300]


def check_modal_morph(name, folder):
    import numpy as np
    from check_all_modules import snapshot

    snap = snapshot(SYNTHESIS / (name + '.c5'), None)
    snap['output'].update(totalTime=3.0, nchnls=2)
    settings = snap['modules'][0]['settings']
    sliders = settings['userSliders']
    sliders.update(frequency=[200, 0], material=[0, 0], texture=[0, 0],
                   strikerate=[3, 0], decay=[.6, 0])
    automate(snap, 'material', [(0, 0), (.30, 0), (.34, .5), (.63, .5), (.67, 1), (1, 1)], curved=False)
    audio = render_live_pair(snap, folder, 'materials')
    for start, expected in ((.35, 798), (1.35, 600), (2.35, 402)):
        samples = audio[round(start * 48000):round((start + .5) * 48000), 0]
        spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
        magnitudes = {hz: max(spectrum[hz // 2 - 1:hz // 2 + 2]) for hz in (402, 600, 798)}
        assert magnitudes[expected] > 3 * max(value for hz, value in magnitudes.items() if hz != expected)

    settings['userGraph'].clear()
    sliders.update(material=[.3, 0], strikerate=[2, 0], decay=[.06, 0])
    automate(snap, 'texture', [(0, 0), (.30, 0), (.33, 1), (.63, 1), (.66, 2), (1, 2)], curved=False)
    audio = render_live_pair(snap, folder, 'textures')
    for start in (.5, 1.5, 2.5):
        attack = audio[round(start * 48000):round((start + .05) * 48000)]
        assert np.max(np.abs(attack)) > .002
    gaps = [np.linalg.norm(audio[round(start * 48000):round((start + .12) * 48000)])
            for start in (.75, 1.75, 2.75)]
    assert gaps[2] > 10 * max(gaps[:2])


def check_hasegawa(name, folder):
    import numpy as np
    from check_all_modules import snapshot
    from check_spectral_audio import load_samples, render
    from Resources.AudioFileIO import AudioWriter
    from Resources.constants import HASEGAWA_MODE, POLY_CHORD_CHOICES
    from Resources.OfflineRender import apply_sound_to_snapshot
    from Resources.Polyphony import HASEGAWA_POPUPS
    from Resources.Session import read_session, write_session

    def configure(snap, prefix):
        popups = snap['modules'][0]['settings']['userTogglePopups']
        popups[prefix] = POLY_CHORD_CHOICES.index(HASEGAWA_MODE)
        selection = {'low': '17', 'high': '20', 'anchor': '13', 'variation': '7'}
        for key, _, choices, _ in HASEGAWA_POPUPS:
            popups[f'{prefix}_hasegawa_{key}'] = choices.index(selection[key])
        snap['output'].update(totalTime=4, nchnls=2)

    def measure_ranks(data):
        samples = data[24000:72000, 0]
        spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
        expected = [260, 340, 360, 380, 400]
        assert all(spectrum[frequency] > .25 * spectrum.max() for frequency in expected), spectrum[expected]
        for frequency in expected:
            spectrum[frequency - 3:frequency + 4] = 0
        assert spectrum.max() < .05 * np.max(np.abs(np.fft.rfft(samples)))

    snap = snapshot(SYNTHESIS / (name + '.c5'), None)
    configure(snap, 'poly')
    settings = snap['modules'][0]['settings']
    settings['userTogglePopups']['polynum'] = 4  # Five voices including the anchor.
    settings['userSliders'].update(frequency=[260, 0], position=[0, 0], scandepth=[0, 0])
    session_path = folder / 'hasegawa.c5chain'
    write_session(session_path, snap)
    snap = read_session(session_path, str(SYNTHESIS.parent))

    audio = render_live_pair(snap, folder, 'hasegawa')
    _, paths = render(snap, folder, 'hasegawa_chunks', mode='chunks')
    np.testing.assert_allclose(load_samples(paths['master']), audio, atol=2e-6, rtol=0)
    measure_ranks(audio)

    # Also exercise the existing sampler path with a custom cpoly name and
    # a voice count selected from a range starting above one.
    module = folder / 'sampler.c5'
    module.write_text('class Module(BaseModule):\n'
                      '    def __init__(self):\n'
                      '        super().__init__()\n'
                      '        self.out = self.addSampler("snd")\n'
                      'Interface = [csampler(name="snd"), cpoly(name="layers", min=2, max=6, init=5)]\n',
                      encoding='utf-8')
    fixture = folder / 'anchor.wav'
    signal = .1 * np.sin(2 * np.pi * 260 * np.arange(6 * 48000) / 48000)
    with AudioWriter(fixture, 48000, 2, len(signal)) as stream:
        stream.write(np.column_stack((signal, signal)))
    snap = snapshot(module, None)
    configure(snap, 'layers')
    snap['modules'][0]['builtin'] = False
    snap = apply_sound_to_snapshot(snap, str(fixture), input_name='snd')
    measure_ranks(render_live_pair(snap, folder, 'hasegawa_sampler'))


def check_shared_mono_table(name, folder):
    import copy
    import numpy as np
    from Resources.AudioFileIO import AudioWriter
    from check_all_modules import snapshot
    from check_spectral_audio import live_render, load_samples, render

    rate, channels = 48000, 12
    path = folder / 'mono.wav'
    wave = 0.25 * np.sin(2 * np.pi * 197 * np.arange(rate) / rate)
    with AudioWriter(path, rate, 1, len(wave)) as writer:
        writer.write(wave[:, None])
    shared = snapshot(SYNTHESIS / (name + '.c5'), str(path))
    shared['output'].update(totalTime=.3, nchnls=channels)
    shared['modules'][0]['settings']['userInputs']['table']['offtable'] = .125
    isolated = copy.deepcopy(shared)
    # Custom modules retain independently writable tables.
    isolated['modules'][0]['builtin'] = False

    def capture(case, label, native_tables):
        def check_table(shell, _chain, index):
            if not index:
                table = shell.runtimeModules[0].table
                assert len(table) == channels
                assert len({id(base) for base in table._base_objs}) == native_tables
                assert table.getSize(all=True) == [42000] * channels

        _, files = live_render(case, folder, label, rate=rate, channels=channels, before_buffer=check_table)
        return load_samples(files['master'])

    np.testing.assert_array_equal(capture(shared, 'shared_live', 1), capture(isolated, 'independent_live', channels))
    measured, files = render(shared, folder, 'shared_offline', rate=rate, channels=channels)
    assert measured['master']['audible']
    _, reference = render(isolated, folder, 'independent_offline', rate=rate, channels=channels)
    np.testing.assert_array_equal(load_samples(files['master']), load_samples(reference['master']))


def probe(mode, name):
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix='cecilia-synthesis-test-') as directory:
        folder = Path(directory)
        expanduser = os.path.expanduser
        with patch('os.path.expanduser', side_effect=lambda path: directory if path == '~' else expanduser(path)):
            from Resources import CeciliaLib
        assert name + '.c5' in CeciliaLib.buildFileTree()[2]['Synthesis']
        {'replay': check_replay, 'controls': check_controls, 'waveforms': check_sync_waveforms,
         'tables': check_custom_tables, 'modal': check_modal_morph,
         'hasegawa': check_hasegawa, 'shared_mono': check_shared_mono_table}[mode](name, folder)


@unittest.skipUnless(AVAILABLE, 'Requires CECILIA_DSP_TESTS=1, numpy, pyo and wx')
class SynthesisAudioTests(unittest.TestCase):
    def run_probe(self, mode, name):
        result = subprocess.run([sys.executable, '-B', '-X', 'faulthandler', str(Path(__file__).resolve()),
                                 '--probe', mode, name], cwd=ROOT, capture_output=True, text=True, timeout=50)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_offline_chunk_replay_and_live_output_match(self):
        for name in CONTROL_CASES:
            with self.subTest(module=name):
                self.run_probe('replay', name)

    def test_offline_automation_and_realtime_edits_shape_each_synth(self):
        for name in CONTROL_CASES:
            with self.subTest(module=name):
                self.run_probe('controls', name)

    def test_hard_sync_waveforms(self):
        self.run_probe('waveforms', 'HardSync')

    def test_wavetable_import_scan_and_session_round_trip(self):
        self.run_probe('tables', 'WavetableMorph')

    def test_modal_material_and_texture_morphs(self):
        self.run_probe('modal', 'ModalMorph')

    def test_hasegawa_ratios_in_synthesis_and_sample_playback(self):
        self.run_probe('hasegawa', 'WavetableMorph')

    def test_shared_mono_table_keeps_wide_output_and_file_offset(self):
        self.run_probe('shared_mono', 'WaveScanSynth')


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--probe':
        probe(sys.argv[2], sys.argv[3])
    else:
        unittest.main()
