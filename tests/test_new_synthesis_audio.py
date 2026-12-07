"""Offline and live DSP regressions for the six additional synthesizers."""

import copy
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
MODULES = ROOT / 'Resources/modules'
RATE = 48000
BUFFER = 256
DSP_AVAILABLE = (os.environ.get('CECILIA_DSP_TESTS') == '1'
                 and all(importlib.util.find_spec(name) for name in ('numpy', 'pyo', 'wx')))

if importlib.util.find_spec('numpy'):
    import numpy as np


def snapshot_for(name, *, category='Synthesis', seconds=2, channels=2, source=None, popups=None, **sliders):
    from check_all_modules import snapshot

    session = snapshot(MODULES / category / (name + '.c5'), source)
    session['output'].update(totalTime=seconds, nchnls=channels)
    settings = session['modules'][0]['settings']
    settings['userSliders'].update({key: [value, 0] for key, value in sliders.items()})
    settings['userTogglePopups'].update(popups or {})
    return session


def compare_engines(session, folder, label, *, rate=RATE, chunked=False, primary_input=None):
    from check_spectral_audio import live_render, load_samples, render

    channels = session['output']['nchnls']
    measured, files = render(session, folder, label, rate=rate, channels=channels)
    assert all(row['audible'] and max(row['peak']) < 1 for row in measured.values()), measured

    def check_runtime(shell, chain, index):
        if index == 0:
            assert chain.modules[0].id in chain.source_ids
            assert chain.modules[0].primary_input == primary_input
            assert len(shell.runtimeModules[0].out) == channels

    live_metrics, live = live_render(session, folder, label + '_live', rate=rate, channels=channels,
                                    before_buffer=check_runtime)
    assert live_metrics['master']['audible'], live_metrics
    audio = load_samples(files['master'])
    interior = slice(rate // 10, -(rate // 10))
    np.testing.assert_allclose(load_samples(live['master'])[interior], audio[interior], atol=2e-6, rtol=0)
    if chunked:
        assert session['output']['totalTime'] > 2
        _, chunks = render(session, folder, label + '_chunks', rate=rate, channels=channels, mode='chunks')
        for track in ('master', 'a'):
            np.testing.assert_allclose(load_samples(chunks[track]), load_samples(files[track]), atol=2e-6, rtol=0)
    return audio


def pace(start, index):
    remaining = start + index * BUFFER / RATE - time.perf_counter()
    if remaining > 0:
        time.sleep(remaining)


def exercise_slider_changes(session, folder, edits, check):
    """Apply the same set of edits through offline graph lines and live widgets."""
    from check_spectral_audio import live_render, load_samples, render
    from test_synthesis_audio import automate

    channels = session['output']['nchnls']
    duration = session['output']['totalTime']
    automated = copy.deepcopy(session)
    sliders = session['modules'][0]['settings']['userSliders']
    changes = {}
    for seconds, name, target in edits:
        before, after = (seconds - 0.002) / duration, (seconds + 0.002) / duration
        initial = sliders[name][0]
        automate(automated, name, [(0, initial), (before, initial), (after, target), (1, target)], curved=False)
        changes.setdefault(round(seconds * RATE / BUFFER), []).append((name, target))

    _, paths = render(automated, folder, 'automated', channels=channels)
    check(load_samples(paths['master']))

    started = None

    def update(shell, _chain, index):
        nonlocal started
        if index == 0:
            started = time.perf_counter()
        pace(started, index)
        for name, target in changes.get(index, ()):
            assert shell.isAudioServerRunning()
            shell.runtimeModules[0]._sliders[name].setValue(target)

    _, live = live_render(session, folder, 'live_edits', channels=channels, before_buffer=update)
    check(load_samples(live['master']))


def region(audio, start, end, rate=RATE):
    return audio[round(start * rate):round(end * rate), 0]


def spectrum(audio, start, end, rate=RATE):
    samples = region(audio, start, end, rate)
    return np.fft.rfftfreq(len(samples), 1 / rate), np.abs(np.fft.rfft(samples * np.hanning(len(samples))))


def peak(bins, center, radius=4):
    hz, magnitude = bins
    return magnitude[abs(hz - center) <= radius].max()


def band_energy(bins, low, high):
    hz, magnitude = bins
    return np.linalg.norm(magnitude[(hz >= low) & (hz <= high)])


def check_plucked_string(folder):
    session = snapshot_for('PluckedString', seconds=2.1, frequency=192, pluckrate=2,
                           pick=0.5, damping=0.7, stiffness=0, sympathetic=0)
    centered = compare_engines(session, folder, 'center_pick', chunked=True)
    sliders = session['modules'][0]['settings']['userSliders']
    sliders['pick'][0] = 0.18
    near_bridge = compare_engines(session, folder, 'bridge_pick')
    center = spectrum(centered, 0.53, 0.88)
    bridge = spectrum(near_bridge, 0.53, 0.88)
    assert peak(center, 192) > 2 * peak(center, 182)
    assert peak(center, 384) / peak(center, 192) < 0.6 * peak(bridge, 384) / peak(bridge, 192)

    sliders['stiffness'][0] = 0.8
    stiff = compare_engines(session, folder, 'stiff')
    assert np.linalg.norm(stiff - near_bridge) > 0.2 * np.linalg.norm(near_bridge)
    sliders['sympathetic'][0] = 0.8
    coupled = compare_engines(session, folder, 'coupled')
    assert np.linalg.norm(coupled - stiff) > 0.03 * np.linalg.norm(stiff)

    sliders['stiffness'][0] = sliders['sympathetic'][0] = 0
    sliders['damping'][0] = 0.13

    def check_decay(audio):
        def tail_fraction(start):
            early = np.linalg.norm(region(audio, start + 0.018, start + 0.055))
            return np.linalg.norm(region(audio, start + 0.16, start + 0.197)) / early

        assert tail_fraction(1.5) > 4 * tail_fraction(0.5)

    exercise_slider_changes(session, folder, [(1.02, 'damping', 1.2)], check_decay)


def check_spectral_pad(folder):
    session = snapshot_for('SpectralPad', seconds=2.1, channels=4, frequency=220, morph=0, width=1,
                           popups={'timbre_a': 0, 'timbre_b': 0, 'bandwidth_a': 0, 'bandwidth_b': 9, 'layout': 1})
    narrow = compare_engines(session, folder, 'narrow_stereo', chunked=True)
    assert np.linalg.norm(narrow[:, 0] - narrow[:, 1]) > 0.2 * np.linalg.norm(narrow[:, 0])
    np.testing.assert_array_equal(narrow[:, :2], narrow[:, 2:])

    def check_spread(audio):
        before = spectrum(audio, 0.2, 0.95)
        after = spectrum(audio, 1.2, 1.95)
        narrow_fraction = band_energy(before, 217, 223) / band_energy(before, 185, 255)
        wide_fraction = band_energy(after, 217, 223) / band_energy(after, 185, 255)
        assert narrow_fraction > 0.8 and wide_fraction < 0.75 * narrow_fraction, (narrow_fraction, wide_fraction)

    exercise_slider_changes(session, folder, [(1.02, 'morph', 1)], check_spread)


def check_partial_morph(folder):
    from Resources.Polyphony import HASEGAWA_MODE
    from Resources.constants import POLY_CHORD_CHOICES

    poly = {'polynum': 2, 'poly': POLY_CHORD_CHOICES.index(HASEGAWA_MODE),
            'poly_hasegawa_low': 7, 'poly_hasegawa_high': 9, 'poly_hasegawa_anchor': 8}
    session = snapshot_for('PartialMorph', seconds=2.1, frequency=180, morph=0, sustain=1,
                           popups={**poly, 'partials_a': [1, 0.9, 0.15],
                                   'partials_b': [1.5, 0.8, 1.2, 3.1, 0.4, 0.8]})
    initial = compare_engines(session, folder, 'custom_hasegawa', chunked=True)

    def check_a(audio):
        bins = spectrum(audio, 0.2, 0.9)
        for hz in (180, 202.5, 225):
            assert peak(bins, hz) > 20 * peak(bins, hz * 1.5)

    def check_morph(audio):
        check_a(audio)
        bins = spectrum(audio, 1.2, 1.9)
        for hz in (180, 202.5, 225):
            assert peak(bins, hz * 1.5) > 20 * peak(bins, hz)
            assert peak(bins, hz * 3.1) > 0.25 * peak(bins, hz * 1.5)

    check_a(initial)
    exercise_slider_changes(session, folder, [(1.02, 'morph', 1)], check_morph)

    decay = snapshot_for('PartialMorph', seconds=1.05, pulserate=2, sustain=0, morph=0,
                         popups={'partials_a': [1, 1, 0.12, 2, 1, 1.2]})
    audio = compare_engines(decay, folder, 'separate_decays')
    early, late = spectrum(audio, 0.51, 0.56), spectrum(audio, 0.67, 0.72)
    first_tail = peak(late, 165, 11) / peak(early, 165, 11)
    second_tail = peak(late, 330, 11) / peak(early, 330, 11)
    assert second_tail > 15 * first_tail


def check_chaos(folder):
    from check_spectral_audio import live_render, load_samples

    session = snapshot_for('ChaosSynth', seconds=2.1, speed=0.66, chaos=0.56, width=1,
                           popups={'attractor': 0})
    sounds = []
    for index in range(3):
        session['modules'][0]['settings']['userTogglePopups']['attractor'] = index
        audio = compare_engines(session, folder, f'attractor_{index}', chunked=index == 0)
        assert np.linalg.norm(audio[:, 0] - audio[:, 1]) > 0.15 * np.linalg.norm(audio[:, 0])
        assert all(np.linalg.norm(audio - other) > 0.4 * np.linalg.norm(other) for other in sounds)
        sounds.append(audio)

    session['modules'][0]['settings']['userTogglePopups']['attractor'] = 0
    started = None

    def switch(shell, _chain, index):
        nonlocal started
        if index == 0:
            started = time.perf_counter()
        pace(started, index)
        if index == round(RATE / BUFFER):
            shell.runtimeModules[0].attractor(2, 'Chen–Lee')

    _, paths = live_render(session, folder, 'switch', before_buffer=switch)
    switched = load_samples(paths['master'])
    np.testing.assert_allclose(switched[9600:38400], sounds[0][9600:38400], atol=2e-6, rtol=0)
    np.testing.assert_allclose(switched[67200:91200], sounds[2][67200:91200], atol=2e-6, rtol=0)


def check_scanned(folder):
    session = snapshot_for('ScannedSynth', seconds=2.1, frequency=183, motionrate=0, position=0.12)
    held = compare_engines(session, folder, 'held_shape', chunked=True)

    def harmonic_profile(audio, start, end):
        bins = spectrum(audio, start, end)
        harmonics = np.array([peak(bins, 183 * order) for order in range(1, 12)])
        assert np.linalg.norm(harmonics) > 2 * band_energy(bins, 190, 230)
        return harmonics / np.linalg.norm(harmonics)

    profile = harmonic_profile(held, 0.2, 0.9)
    np.testing.assert_allclose(profile, harmonic_profile(held, 1.2, 1.9), atol=1e-3)

    def check_scrub(audio):
        before = harmonic_profile(audio, 0.2, 0.9)
        after = harmonic_profile(audio, 1.2, 1.9)
        np.testing.assert_allclose(before, profile, atol=1e-3)
        assert np.linalg.norm(before - after) > 0.15

    exercise_slider_changes(session, folder, [(1.02, 'position', 0.57)], check_scrub)

    changed = snapshot_for('ScannedSynth', frequency=183, motionrate=0.68, position=0.12,
                           popups={'stiffness': 2, 'damping': 2, 'excitation': 2})
    motion = compare_engines(changed, folder, 'moving_shape')
    assert np.linalg.norm(harmonic_profile(motion, 0.2, 0.5) - harmonic_profile(motion, 0.9, 1.2)) > 0.1


def recording_fixture(folder):
    from Resources.AudioFileIO import AudioWriter

    rate = 32000
    t = np.arange(rate) / rate
    intro = np.sin(2 * np.pi * 1234 * t[:rate // 2]) * 0.4
    low = 0.5 * np.sin(2 * np.pi * 220 * t) + 0.17 * np.sin(2 * np.pi * 440 * t)
    rng = np.random.default_rng(118)
    noise = np.diff(rng.uniform(-0.18, 0.18, len(t) + 1))
    high = 0.38 * np.sin(2 * np.pi * 360 * t) + noise
    audio = np.concatenate((intro, low, high))
    path = folder / 'analysis_source.wav'
    with AudioWriter(path, rate, 2, len(audio)) as writer:
        writer.write(np.column_stack((audio, audio)))
    return path


def check_resynthesis(folder):
    from Resources.constants import FFT_SIZES

    path = recording_fixture(folder)
    session = snapshot_for('SinusoidalNoiseResynth', seconds=2.35, source=path, partialpitch=1,
                           partialrate=0, noiserate=0, partialposition=0.25, noiseposition=0.75)
    cfg = session['modules'][0]['settings']
    cfg['userInputs']['recording']['offrecording'] = 0.5
    audio = compare_engines(session, folder, 'independent_layers', chunked=True)
    initial = spectrum(audio, 0.2, 0.65)
    assert peak(initial, 220) > 40 * peak(initial, 1234)

    def check_edits(audio):
        start = spectrum(audio, 0.19, 0.54)
        scrub = spectrum(audio, 0.82, 1.17)
        pitched = spectrum(audio, 1.40, 1.75)
        noise_scrub = spectrum(audio, 1.94, 2.29)
        assert peak(start, 220) > 30 * peak(start, 360)
        assert peak(scrub, 360) > 30 * peak(scrub, 220)
        assert peak(pitched, 540) > 30 * peak(pitched, 360)
        assert peak(noise_scrub, 540) > 30 * peak(noise_scrub, 360)
        assert 0.9 < band_energy(start, 4000, 12000) / band_energy(scrub, 4000, 12000) < 1.1
        assert band_energy(pitched, 4000, 12000) > 20 * band_energy(noise_scrub, 4000, 12000)

    exercise_slider_changes(session, folder, [(0.65, 'partialposition', 0.75), (1.25, 'partialpitch', 1.5),
                                             (1.8, 'noiseposition', 0.25)], check_edits)

    reverse = copy.deepcopy(session)
    sliders = reverse['modules'][0]['settings']['userSliders']
    sliders.update(partialposition=[0.98, 0], partialrate=[-1, 0], noiselevel=[0, 0])
    backward = compare_engines(reverse, folder, 'reverse_scan')
    first = spectrum(backward, 0.21, 0.65)
    last = spectrum(backward, 1.17, 1.61)
    assert peak(first, 360) > 20 * peak(first, 220)
    assert peak(last, 220) > 20 * peak(last, 360)

    cfg['userTogglePopups'].update(fftsize=FFT_SIZES.index('65536'), tracks=2)
    large = compare_engines(session, folder, 'large_fft', rate=44100)
    large_bins = spectrum(large, 0.2, 0.65, 44100)
    assert peak(large_bins, 220) > 10 * peak(large_bins, 1234)


CHECKS = {
    'PluckedString': check_plucked_string,
    'SpectralPad': check_spectral_pad,
    'PartialMorph': check_partial_morph,
    'ChaosSynth': check_chaos,
    'ScannedSynth': check_scanned,
    'SinusoidalNoiseResynth': check_resynthesis,
}


def probe(name):
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix='cecilia-synthesis-') as directory:
        expanduser = os.path.expanduser
        with patch('os.path.expanduser', side_effect=lambda path: directory if path == '~' else expanduser(path)):
            from Resources import CeciliaLib
        assert name + '.c5' in CeciliaLib.buildFileTree()[2]['Synthesis']
        CHECKS[name](Path(directory))


@unittest.skipUnless(DSP_AVAILABLE, 'Requires CECILIA_DSP_TESTS=1, numpy, pyo and wx')
class NewSynthesisAudioTests(unittest.TestCase):
    def run_probe(self, name):
        result = subprocess.run([sys.executable, '-B', '-X', 'faulthandler', str(Path(__file__).resolve()), name],
                                cwd=ROOT, env={**os.environ, 'PYTHONMALLOC': 'debug'},
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_plucked_string_pick_dispersion_coupling_and_decay(self):
        self.run_probe('PluckedString')

    def test_spectral_pad_bandwidth_morph_and_stereo(self):
        self.run_probe('SpectralPad')

    def test_partial_morph_custom_profiles_hasegawa_and_decay(self):
        self.run_probe('PartialMorph')

    def test_chaos_attractors_and_live_switching(self):
        self.run_probe('ChaosSynth')

    def test_scanned_synth_motion_freeze_and_scrub(self):
        self.run_probe('ScannedSynth')

    def test_resynthesis_independent_layers_offset_and_large_fft(self):
        self.run_probe('SinusoidalNoiseResynth')


if __name__ == '__main__':
    if len(sys.argv) == 2 and sys.argv[1] in CHECKS:
        probe(sys.argv[1])
    else:
        unittest.main()
