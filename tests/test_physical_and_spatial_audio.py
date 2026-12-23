"""Native coverage for physical processors and the updated synthesis controls."""

import copy
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from test_new_synthesis_audio import (
    BUFFER, DSP_AVAILABLE, RATE, ROOT, band_energy, compare_engines,
    exercise_slider_changes, pace, peak, recording_fixture, snapshot_for, spectrum,
)


if DSP_AVAILABLE:
    import numpy as np

EFFECTS = ('StringResonator', 'MaterialResonator', 'ScannedBody')
MODULES = ROOT / 'Resources/modules'


def write_audio(path, samples):
    from Resources.AudioFileIO import AudioWriter

    with AudioWriter(path, RATE, samples.shape[1], len(samples)) as writer:
        writer.write(samples)
    return path


def drive_fixture(folder):
    rng = np.random.default_rng(12396)
    pulse = rng.uniform(-0.55, 0.55, (960, 4)) * np.hanning(960)[:, None]
    cycle = np.zeros((RATE // 2, 4))
    cycle[:len(pulse)] = pulse
    return write_audio(folder / 'excitation.wav', np.tile(cycle, (5, 1)))


def effect_path(name):
    category = 'Multiband' if name.startswith('MultiBand') else 'Resonators&Verbs'
    return MODULES / category / (name + '.c5')


def effect_snapshot(name, source, **sliders):
    from check_all_modules import snapshot

    session = snapshot(effect_path(name), source)
    session['output'].update(totalTime=2.35, nchnls=4)
    session['modules'][0]['settings']['userSliders'].update({key: [value, 0] for key, value in sliders.items()})
    return session


def check_effect(name, folder):
    from Resources import CeciliaLib
    from check_spectral_audio import live_render, load_samples

    module = effect_path(name)
    assert module.name in CeciliaLib.buildFileTree()[2][module.parent.name]
    multiband = name.startswith('MultiBand')
    body = name.removeprefix('MultiBand')
    root = 290 if multiband else 184
    sliders = {'mix': 1, 'drive': 2}
    if multiband:
        sliders.update(band1mix=0, band2mix=1, band3mix=0, band4mix=0, band2pitch=root)
    else:
        sliders['frequency'] = root

    if body == 'StringResonator':
        sliders.update(stiffness=0, sympathetic=0, damping=1.1)
        control = 'band2pitch' if multiband else 'frequency'
        target = root + 54
    elif body == 'MaterialResonator':
        sliders.update(material=0, decay=0.8)
        control, target = 'material', 1
    else:
        sliders.update(scanrate=0, pickup=0, ringtime=0.7)
        control, target = 'pickup', 0.25

    session = effect_snapshot(name, drive_fixture(folder), **sliders)
    stable = compare_engines(session, folder, 'fixed', chunked=True, primary_input='snd')
    assert np.linalg.norm(stable[:, 0] - stable[:, 2]) > 0.1 * np.linalg.norm(stable[:, 0])

    started = None

    def update(shell, _chain, index):
        nonlocal started
        if index == 0:
            started = time.perf_counter()
        pace(started, index)
        if index == round(1.1 * RATE / BUFFER):
            assert shell.isAudioServerRunning()
            shell.runtimeModules[0]._sliders[control].setValue(target)

    _, files = live_render(session, folder, 'edited_live', channels=4, before_buffer=update)
    edited = load_samples(files['master'])
    np.testing.assert_allclose(edited[8000:48000], stable[8000:48000], atol=2e-6, rtol=0)
    unchanged = spectrum(stable, 1.555, 1.875)
    changed = spectrum(edited, 1.555, 1.875)
    if body == 'StringResonator':
        assert peak(unchanged, root) > 4 * peak(unchanged, target)
        assert peak(changed, target) > 4 * peak(changed, root)
    elif body == 'MaterialResonator':
        bell = root * 2.01  # The second mode of the Bell endpoint.
        assert peak(changed, bell) > 5 * peak(unchanged, bell)
    else:
        assert peak(unchanged, root) > 3 * peak(changed, root)
        assert band_energy(changed, root * 1.05, root * 2.3) > 0.05


def check_chain(folder):
    from check_all_modules import snapshot
    from check_spectral_audio import live_render, load_samples, render

    # Every effect can take the preceding stage's signal with an empty sampler slot.
    session = snapshot_for('HardSync', seconds=1, channels=4, frequency=210, syncratio=1)
    previous = 'a'
    for index, name in enumerate((*EFFECTS, *('MultiBand' + kind for kind in EFFECTS)), start=1):
        module = snapshot(effect_path(name), None)['modules'][0]
        current = str(index)
        module['id'] = current
        module['settings']['userSliders']['mix'] = [0.25, 0]
        session['modules'].append(module)
        session['connections'].append([previous, current])
        session['positions'][current] = [index, 0]
        previous = current
    session['output_connections'] = [previous]
    measured, offline = render(session, folder, 'physical_chain', channels=4)
    assert all(row['audible'] for row in measured.values()), measured
    _, live = live_render(session, folder, 'physical_chain_live', channels=4)
    interior = slice(RATE // 10, -(RATE // 10))
    np.testing.assert_allclose(load_samples(live['master'])[interior], load_samples(offline['master'])[interior],
                               atol=2e-6, rtol=0)


def check_pad_files(folder):
    from Resources.OfflineRender import apply_sound_to_snapshot
    from Resources.Wavetable import FRAME_SIZES

    phase = 2 * np.pi * np.arange(1024) / 1024
    a = write_audio(folder / 'pad_a.wav', np.r_[np.sin(phase * 2), np.sin(phase * 3)][:, None] * 0.8)
    b = write_audio(folder / 'pad_b.wav', np.sin(phase * 5)[:, None] * 0.8)
    choices = {'timbre_a': 4, 'timbre_b': 4, 'framesize_a': FRAME_SIZES.index('1024'),
               'bandwidth_a': 0, 'bandwidth_b': 0}
    session = snapshot_for('SpectralPad', seconds=2.1, channels=5, source=a, popups=choices,
                           frequency=120, morph=0, width=1, rotation=0)
    session = apply_sound_to_snapshot(session, str(b), input_name='tableb')
    config = session['modules'][0]['settings']
    config['userInputs']['tablea']['offtablea'] = 1024 / RATE
    original = compare_engines(session, folder, 'file_a', chunked=True)
    for index in range(1, 5):
        assert np.linalg.norm(original[:, index] - original[:, 0]) > 0.1 * np.linalg.norm(original[:, 0])

    rotated = copy.deepcopy(session)
    rotated['modules'][0]['settings']['userSliders']['rotation'][0] = 0.2
    rotated_audio = compare_engines(rotated, folder, 'file_a_rotated')
    interior = slice(6000, -6000)
    np.testing.assert_allclose(rotated_audio[interior], np.roll(original[interior], 1, axis=1), atol=2e-6, rtol=0)

    def check_morph(audio):
        before = spectrum(audio, 0.2, 0.85)
        after = spectrum(audio, 1.25, 1.9)
        assert peak(before, 360) > 30 * max(peak(before, 240), peak(before, 600))
        assert peak(after, 600) > 30 * peak(after, 360)

    exercise_slider_changes(session, folder, [(1.05, 'morph', 1)], check_morph)


def check_pad_rotation_bypass(folder):
    from check_spectral_audio import load_samples, render
    from test_mosaique import corpus_fixture
    from test_synthesis_audio import automate

    manifest, _, _ = corpus_fixture(folder)
    for category, name in (('Synthesis', 'SpectralPad'), ('Mosaique', 'MosaiqueSpectralPad')):
        # Exercise an odd layout and the wider 96 kHz configuration.
        for rate, channels in ((RATE, 5), (96000, 50)):
            session = snapshot_for(name, category=category, seconds=0.4, channels=channels,
                                   popups={'tablesize': 0}, width=1, rotation=0, orbit=0)
            if category == 'Mosaique':
                session['modules'][0]['settings']['userInputs']['manifest']['path'] = str(manifest)
            work = folder / f'{name}_{channels}'

            def bounce(snapshot, label):
                metrics, paths = render(snapshot, work, label, rate=rate, channels=channels)
                assert metrics['master']['audible']
                return {track: load_samples(path) for track, path in paths.items()}

            optimized = bounce(session, 'fixed')
            automated = copy.deepcopy(session)
            # A playing automation curve requires the complete rotation graph.
            automate(automated, 'rotation', [(0, 0), (1, 0)], curved=False)
            reference = bounce(automated, 'zero_automation')
            for track in optimized:
                np.testing.assert_array_equal(optimized[track].view(np.uint64), reference[track].view(np.uint64))

            if channels == 5:
                automate(automated, 'rotation', [(0, 0), (0.3, 0), (0.5, 0.2), (1, 0.2)], curved=False)
                moving = bounce(automated, 'moving')['master']
                before = slice(RATE // 20, RATE // 10)
                after = slice(RATE // 4, RATE // 3)
                np.testing.assert_array_equal(moving[before], optimized['master'][before])
                np.testing.assert_allclose(moving[after], np.roll(optimized['master'][after], 1, axis=1),
                                           atol=2e-6, rtol=0)


def check_chaos_channels(folder):
    session = snapshot_for('ChaosSynth', seconds=2.1, channels=8, speed=0.64, width=1, rotation=0)
    original = compare_engines(session, folder, 'chaos_eight', chunked=True)
    for channel in range(1, 8):
        assert np.linalg.norm(original[:, channel] - original[:, 0]) > 0.16 * np.linalg.norm(original[:, 0])

    def check_rotation(audio):
        np.testing.assert_allclose(audio[9600:42000], original[9600:42000], atol=2e-6, rtol=0)
        np.testing.assert_allclose(audio[60000:90000], np.roll(original[60000:90000], 3, axis=1), atol=2e-6, rtol=0)

    exercise_slider_changes(session, folder, [(1.05, 'rotation', 0.375)], check_rotation)


def check_resynth_faders(folder):
    session = snapshot_for('SinusoidalNoiseResynth', seconds=2.35, source=recording_fixture(folder),
                           partialrate=0, noiserate=0, partialposition=0.25, noiseposition=0.75,
                           sinetones=2, partiallevel=1, noiselevel=1)
    session['modules'][0]['settings']['userInputs']['recording']['offrecording'] = 0.5

    def check_layers(audio):
        two_tones = spectrum(audio, 0.15, 0.50)
        one_tone = spectrum(audio, 0.69, 1.04)
        noise_only = spectrum(audio, 1.23, 1.58)
        assert peak(two_tones, 440) > 0.2 * peak(two_tones, 220)
        assert peak(one_tone, 440) < 0.06 * peak(one_tone, 220)
        assert 0.96 < peak(one_tone, 220) / peak(two_tones, 220) < 1.04
        assert peak(noise_only, 220) < 0.02 * peak(one_tone, 220)
        assert 0.9 < band_energy(noise_only, 4000, 12000) / band_energy(two_tones, 4000, 12000) < 1.1
        assert np.max(np.abs(audio[round(1.96 * RATE):round(2.27 * RATE)])) < 1e-6

    exercise_slider_changes(session, folder, [(0.56, 'sinetones', 1), (1.12, 'partiallevel', 0),
                                             (1.78, 'noiselevel', 0)], check_layers)


CHECKS = {'chain': check_chain, 'pad_files': check_pad_files, 'pad_rotation_bypass': check_pad_rotation_bypass,
          'chaos_channels': check_chaos_channels, 'resynth_faders': check_resynth_faders}


def probe(name):
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix='cecilia-physical-') as directory:
        expanduser = os.path.expanduser
        with patch('os.path.expanduser', side_effect=lambda path: directory if path == '~' else expanduser(path)):
            from Resources import CeciliaLib
        folder = Path(directory)
        if name in CHECKS:
            CHECKS[name](folder)
        else:
            check_effect(name, folder)


@unittest.skipUnless(DSP_AVAILABLE, 'Requires CECILIA_DSP_TESTS=1, numpy, pyo and wx')
class PhysicalAndSpatialAudioTests(unittest.TestCase):
    def test_fixed_endpoints_and_seeded_successor(self):
        from check_all_modules import snapshot
        from check_spectral_audio import load_samples, render
        from test_mosaique import corpus_fixture
        from test_synthesis_audio import automate

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = write_audio(folder/"excite.wav", np.random.default_rng(442).normal(0, .05, (RATE, 4)))
            manifest, _, _ = corpus_fixture(folder)
            cases = [
                ('Convolve', {'morph': m, 'drywet': 1}) for m in (0, .25, .33, .5, .9, 1)
            ] + [
                ('Convolve', {'drywet': 0}), ('ConvolutionReverb', {'drywet': 0}),
                ('StringResonator', {'stiffness': 0, 'sympathetic': 0}),
                ('StringResonator', {'stiffness': 1, 'sympathetic': 0}),
                ('SpectralPad', {'morph': 1, 'width': 0}),
                ('MosaiqueSpectralPad', {'morph': 0, 'width': 0}),
                ('Binaural', {'azispan': 0}),
            ]
            for name, controls in cases:
                with self.subTest(name=name, controls=controls):
                    path = next(MODULES.glob('*/'+name+'.c5'))
                    snap = snapshot(path, source)
                    snap['output'].update(totalTime=.413, nchnls=4)
                    cfg = snap['modules'][0]['settings']
                    if name.startswith('Mosaique'):
                        cfg['userInputs']['manifest']['path'] = str(manifest)
                    cfg['userSliders'].update({key: [value, 0] for key, value in controls.items()})
                    downstream = snapshot(MODULES/'Synthesis/BucketBrigadeDevice.c5', source)['modules'][0]
                    snap['modules'].append(dict(downstream, id='b'))
                    snap.update(connections=[['a', 'b']], output_connections=['b'])
                    _, fixed = render(snap, folder, 'fixed', channels=4)
                    for key, value in controls.items():
                        if name == 'StringResonator':
                            cfg['userSliders'][key][1] = 1
                            cfg['userGraph'][key] = {'data': [[0, value], [1, value]], 'curved': False}
                        else:
                            automate(snap, key, [(0, value), (1, value)], curved=False)
                    if name == 'Binaural':
                        # Force the live mono + multi graph for the reference.
                        full = folder / path.name
                        full.write_text(path.read_text().replace(
                            'os.environ.get("CECILIA_OFFLINE_WORKER") == "1"', 'False'))
                        snap['modules'][0]['module_path'] = str(full)
                    _, flat = render(snap, folder, 'flat', channels=4)
                    for role in fixed:
                        a, b = load_samples(fixed[role]), load_samples(flat[role])
                        self.assertTrue(np.isfinite(a).all() and np.isfinite(b).all())
                        self.assertGreater(np.max(np.abs(a)), 1e-6)
                        if name == 'Convolve':
                            np.testing.assert_array_equal(a, b)
                        else:
                            np.testing.assert_allclose(a, b, atol=2e-6, rtol=0)

    def run_probe(self, name):
        result = subprocess.run([sys.executable, '-B', '-X', 'faulthandler', str(Path(__file__).resolve()), name],
                                cwd=ROOT, env={**os.environ, 'PYTHONMALLOC': 'debug'},
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_full_band_physical_processors(self):
        for name in EFFECTS:
            with self.subTest(name=name):
                self.run_probe(name)

    def test_multiband_physical_processors(self):
        for name in EFFECTS:
            with self.subTest(name=name):
                self.run_probe('MultiBand' + name)

    def test_physical_processors_in_series(self):
        self.run_probe('chain')

    def test_spectral_pad_import_morph_and_five_channel_rotation(self):
        self.run_probe('pad_files')

    def test_pad_fixed_zero_rotation_bit_exact_in_both_variants(self):
        self.run_probe('pad_rotation_bypass')

    def test_chaos_eight_channel_rotation(self):
        self.run_probe('chaos_channels')

    def test_resynthesis_sine_count_and_level_faders(self):
        self.run_probe('resynth_faders')


if __name__ == '__main__':
    if len(sys.argv) == 2 and DSP_AVAILABLE:
        probe(sys.argv[1])
    else:
        unittest.main()
