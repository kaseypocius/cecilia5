"""Native offline and real-time regressions for the six input-free synths."""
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
    assert not settings['userInputs'], settings['userInputs']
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


def probe(mode, name):
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix='cecilia-synthesis-test-') as directory:
        folder = Path(directory)
        expanduser = os.path.expanduser
        with patch('os.path.expanduser', side_effect=lambda path: directory if path == '~' else expanduser(path)):
            from Resources import CeciliaLib
        assert name + '.c5' in CeciliaLib.buildFileTree()[2]['Synthesis']
        {'replay': check_replay, 'controls': check_controls}[mode](name, folder)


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


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--probe':
        probe(sys.argv[2], sys.argv[3])
    else:
        unittest.main()
