"""Native regressions for Ultimate Wavetable's modulation and live controls."""

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / 'Resources/modules/Synthesis/UltimateWavetable.c5'
AVAILABLE = (os.environ.get('CECILIA_DSP_TESTS') == '1'
             and all(importlib.util.find_spec(name) for name in ('numpy', 'pyo', 'wx')))


def setup_snapshot(seconds=1.0, channels=2):
    from check_all_modules import snapshot

    snap = snapshot(MODULE, None)
    snap['output'].update(totalTime=seconds, nchnls=channels)
    sliders = snap['modules'][0]['settings']['userSliders']
    sliders.update(frequency=[400, 0], position=[0, 0], scandepth=[0, 0], pitchratio=[.25, 0],
                   pitchindex=[1.3, 0], ampfreq=[90, 0], ampdepth=[1, 0], width=[.33, 0])
    return snap


def compare_playback(snap, folder, label, rate=48000):
    import numpy as np
    from check_spectral_audio import live_render, load_samples, render

    channels = snap['output']['nchnls']
    _, paths = render(snap, folder, label, rate=rate, channels=channels)
    _, live_paths = live_render(snap, folder, label + '_live', rate=rate, channels=channels)
    reference = load_samples(paths['master'])
    live = load_samples(live_paths['master'])
    interior = slice(rate // 10, -(rate // 10))
    np.testing.assert_allclose(live[interior], reference[interior], atol=2e-6, rtol=0)
    assert np.all((np.max(np.abs(reference), axis=0) > .001) & (np.max(np.abs(reference), axis=0) < 1))
    return reference


def check_modes(folder):
    import numpy as np

    snap = setup_snapshot()
    settings = snap['modules'][0]['settings']
    popups, sliders = settings['userTogglePopups'], settings['userSliders']

    def sound(label):
        audio = compare_playback(snap, folder, label)
        samples = audio[9600:33600, 0]
        spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
        return samples, lambda hz: spectrum[round(hz / 2)]

    dry, magnitude = sound('dry')
    assert magnitude(400) > 100 and magnitude(310) < .01 * magnitude(400)

    for mode in (1, 3):  # FM and PM have both sidebands at the expected offset.
        popups['pitchmode'] = mode
        _, magnitude = sound(f'pitch_{mode}')
        assert min(magnitude(300), magnitude(500)) > .2 * magnitude(400)

    popups['pitchmode'] = 2
    uncoupled, _ = sound('cross_no_return')
    sliders['crossreturn'] = [1, 0]
    coupled, _ = sound('cross_return')
    assert np.linalg.norm(coupled - uncoupled) > .35 * np.linalg.norm(uncoupled)

    for mode in (4, 5):  # Sync and phase feedback add harmonics to the carrier.
        popups['pitchmode'] = mode
        _, magnitude = sound(f'pitch_{mode}')
        assert magnitude(800) > .1 * magnitude(400)

    popups['pitchmode'] = 0
    for mode in range(1, 5):
        popups['ampmode'] = mode
        _, magnitude = sound(f'amp_{mode}')
        lower, carrier, upper = (magnitude(hz) for hz in (310, 400, 490))
        if mode == 1:
            assert min(lower, upper) > .25 * carrier and carrier > 100
        elif mode == 2:
            assert min(lower, upper) > 50 and carrier < .03 * max(lower, upper)
        elif mode == 3:
            assert upper > 100 and lower < .02 * upper
        else:
            assert lower > 100 and upper < .02 * lower

    popups['ampmode'] = 0
    for mode in (1, 2):
        popups['cyclemode'] = mode
        audio, magnitude = sound(f'cycle_{mode}')
        assert magnitude(800) > .1 * magnitude(400) and np.linalg.norm(audio - dry) > .5


def check_import_and_replay(folder):
    import numpy as np
    from check_spectral_audio import render, load_samples
    from Resources.AudioFileIO import AudioWriter
    from Resources.constants import HASEGAWA_MODE, POLY_CHORD_CHOICES
    from Resources.OfflineRender import apply_sound_to_snapshot
    from Resources.Session import read_session, write_session

    path = folder / 'bank.wav'
    phase = np.arange(256) * (2 * np.pi / 256)
    waves = np.concatenate((np.sin(phase), np.cos(2 * phase), np.sin(3 * phase)))
    with AudioWriter(path, 44100, 1, len(waves)) as stream:
        stream.write(waves[:, None])
    snap = apply_sound_to_snapshot(setup_snapshot(seconds=4.013, channels=4), str(path), 'tablea')
    settings = snap['modules'][0]['settings']
    settings['userTogglePopups'].update(framesizea=3, pitchmode=2, pitchwave=9, ampmode=2, ampwave=9,
                                        cyclemode=2, filtertype=3, balance=2, polynum=2,
                                        poly=POLY_CHORD_CHOICES.index(HASEGAWA_MODE),
                                        pitchratios=[1, 1.25], filterratios=[.75, 1, 1.5])
    settings['userSliders'].update(position=[.4, 0], scandepth=[.1, 0], panjitter=[.35, 0],
                                    pitchjitter=[40, 0], qjitter=[.25, 0], leveljitter=[.1, 0],
                                    filtersweep=[1.5, 0])
    settings['userGraph']['modenv'] = {'data': [[0, .2], [.6, 1], [1, .3]], 'curved': True}
    session_path = folder / 'combined.c5chain'
    write_session(session_path, snap)
    snap = read_session(session_path, str(MODULE.parents[1]))
    audio = compare_playback(snap, folder, 'combined', rate=44100)
    _, paths = render(snap, folder, 'combined_chunks', rate=44100, channels=4, mode='chunks')
    np.testing.assert_allclose(load_samples(paths['master']), audio, atol=2e-6, rtol=0)
    assert np.linalg.norm(audio[:, 0] - audio[:, 3]) > .01


def check_modulator_files(folder):
    import numpy as np
    from Resources.AudioFileIO import AudioWriter
    from Resources.OfflineRender import apply_sound_to_snapshot
    from Resources.Session import read_session, write_session
    from Resources.Wavetable import FRAME_SIZES

    snap = setup_snapshot()
    for slot, size, harmonics in (('pitchtable', 128, (2, 3)), ('amptable', 256, (3, 4))):
        path = folder / (slot + '.wav')
        phase = np.arange(size) * (2 * np.pi / size)
        waves = np.concatenate([np.sin(harmonic * phase) for harmonic in harmonics])
        with AudioWriter(path, 44100, 1, len(waves)) as stream:
            stream.write(waves[:, None])
        snap = apply_sound_to_snapshot(snap, str(path), slot)

    settings = snap['modules'][0]['settings']
    popups, sliders, graph = (settings[key] for key in ('userTogglePopups', 'userSliders', 'userGraph'))
    popups.update(pitchwave=10, ampwave=10, pitchframesize=FRAME_SIZES.index('128'),
                  ampframesize=FRAME_SIZES.index('256'))
    sliders['ampfreq'] = [80, 0]
    for name, first, last in (('pitchmodposition', 0, 1), ('ampmodposition', 1, 0)):
        sliders[name] = [first, 1]
        graph[name] = {'data': [[0, first], [.4, first], [.6, last], [1, last]], 'curved': False}

    def check_sidebands(audio, first, last):
        for start, expected, other in ((4800, first, last), (31200, last, first)):
            segment = audio[start:start + 12000, 0]
            spectrum = abs(np.fft.rfft(segment * np.hanning(len(segment))))
            assert spectrum[expected // 4] > 45
            assert spectrum[other // 4] < .05 * spectrum[expected // 4]

    popups.update(pitchmode=3, ampmode=0)
    check_sidebands(compare_playback(snap, folder, 'pitch_file'), 600, 700)
    popups.update(pitchmode=0, ampmode=2)
    check_sidebands(compare_playback(snap, folder, 'amp_file'), 720, 640)

    popups.update(pitchmode=2, ampmode=3, cyclemode=1, polynum=2)
    session_path = folder / 'modulator_files.c5chain'
    write_session(session_path, snap)
    reopened = read_session(session_path, str(MODULE.parents[1]))
    inputs = reopened['modules'][0]['settings']['userInputs']
    for slot in ('pitchtable', 'amptable'):
        assert inputs[slot]['path'] == str(folder / (slot + '.wav'))
    before = compare_playback(snap, folder, 'both_modulator_files')
    after = compare_playback(reopened, folder, 'reopened_modulator_files')
    np.testing.assert_array_equal(before, after)


def check_live_edits(folder):
    import numpy as np
    from check_spectral_audio import live_render, load_samples

    snap = setup_snapshot(seconds=1.5)
    snap['modules'][0]['settings']['userSliders'].update(cutoff=[750, 0], choicerate=[20, 0])

    def change(shell, _chain, index):
        if index == 75:
            module = shell.runtimeModules[0]
            assert shell.isAudioServerRunning()
            module.pitchratios([2])
        elif index == 169:
            module = shell.runtimeModules[0]
            module.filtertype(2, 'Highpass')
            module._sliders['cutoff'].setValue(6000)

    _, paths = live_render(snap, folder, 'live_edits', before_buffer=change)
    audio = load_samples(paths['master'])[:, 0]
    for start, end, hz in ((.1, .3, 400), (.55, .8, 800)):
        samples = audio[round(48000 * start):round(48000 * end)]
        peak_bin = np.argmax(np.abs(np.fft.rfft(samples * np.hanning(len(samples)))))
        assert abs(peak_bin * 48000 / len(samples) - hz) < 5
    assert np.linalg.norm(audio[52800:62400]) < .10 * np.linalg.norm(audio[28800:38400])


def probe(mode):
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix='cecilia-ultimate-wavetable-') as directory:
        expanduser = os.path.expanduser
        with patch('os.path.expanduser', side_effect=lambda path: directory if path == '~' else expanduser(path)):
            from Resources import CeciliaLib
        assert MODULE.name in CeciliaLib.buildFileTree()[2]['Synthesis']
        checks = {'modes': check_modes, 'replay': check_import_and_replay, 'edits': check_live_edits,
                  'modulator_files': check_modulator_files}
        checks[mode](Path(directory))


@unittest.skipUnless(AVAILABLE, 'Requires CECILIA_DSP_TESTS=1, numpy, pyo and wx')
class UltimateWavetableTests(unittest.TestCase):
    def run_probe(self, mode):
        result = subprocess.run([sys.executable, '-B', '-X', 'faulthandler', str(Path(__file__).resolve()), mode],
                                cwd=ROOT, env={**os.environ, 'PYTHONMALLOC': 'debug'},
                                capture_output=True, text=True, timeout=50)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_modulation_modes_and_sideband_spectra(self):
        self.run_probe('modes')

    def test_imported_polyphonic_patch_replays_live_and_offline(self):
        self.run_probe('replay')

    def test_independent_modulator_files_and_scan_automation(self):
        self.run_probe('modulator_files')

    def test_live_pitch_ratio_and_filter_changes(self):
        self.run_probe('edits')


if __name__ == '__main__':
    if len(sys.argv) == 2 and sys.argv[1] in ('modes', 'replay', 'edits', 'modulator_files'):
        probe(sys.argv[1])
    else:
        unittest.main()
