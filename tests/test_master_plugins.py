import math
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from Resources.AudioFileIO import AudioReader
from Resources.OfflineRender import (
    OfflineRenderManager,
    RenderJob,
    RenderSettings,
)


def _dsp_enabled():
    return os.environ.get("CECILIA_DSP_TESTS") == "1"


def _make_snapshot(mod_path, nchnls=1, total_time=0.4, plugins=None, sr=44100):
    return {
        "source_id": "m1",
        "source_ids": ["m1"],
        "modules": [
            {
                "id": "m1",
                "module_path": mod_path,
                "builtin": True,
                "settings": {
                    "userInputs": {},
                    "userSliders": {},
                    "userTogglePopups": {},
                    "userGraph": {},
                },
            }
        ],
        "connections": [],
        "output_connections": ["m1"],
        "muted_ids": [],
        "positions": {},
        "output": {
            "nchnls": nchnls,
            "sr": sr,
            "bufferSize": 256,
            "totalTime": total_time,
            "startOffset": 0.0,
            "gainSlider": 0.0,
            "plugins": plugins or {},
            "userGraph": {},
        },
    }


def _render_to_array(snapshot, nchnls, sr=44100):
    with tempfile.TemporaryDirectory() as td:
        out_wav = os.path.join(td, "out.wav")
        settings = RenderSettings(
            sr=sr,
            nchnls=nchnls,
            buffersize=256,
            audio_file_type="wav",
            samp_size=3,
            accel_mode="single",
            num_threads=1,
            global_fade=0.0,
        )
        job = RenderJob(job_id="j1", title="master-plugin-test", snapshot=snapshot, output_path=out_wav)
        OfflineRenderManager(settings).run_blocking([job])
        if job.status != "Done":
            raise AssertionError(f"Offline render failed: status={job.status}, error={job.error}")
        with AudioReader(out_wav) as reader:
            data = reader.read(reader.info.frames)
        return data


class _FakeKnob:
    def __init__(self, name, value=0.5, mini=0.0, maxi=1.0, play=0, log=False):
        self._name = name
        self._value = value
        self._mini = mini
        self._maxi = maxi
        self._play = play
        self._log = log

    def getName(self):
        return self._name

    def getPlay(self):
        return self._play

    def getRec(self):
        return 0

    def getWithMidi(self):
        return False

    def getValue(self):
        return self._value

    def getMinValue(self):
        return self._mini

    def getMaxValue(self):
        return self._maxi

    def getLog(self):
        return self._log

    def getPath(self):
        return ""


class _FakeLine:
    def __init__(self, name, curved=True, data=None):
        self.name = name
        self._curved = curved
        self._data = data if data is not None else [(0.0, 0.99), (0.4, 0.99)]

    def getCurved(self):
        return self._curved

    def getData(self):
        return list(self._data)


class _FakePlotter:
    def __init__(self, lines):
        self._lines = lines

    def getData(self):
        return list(self._lines)


class _FakeGrapher:
    def __init__(self, lines):
        self.plotter = _FakePlotter(lines)


@unittest.skipUnless(_dsp_enabled(), "Set CECILIA_DSP_TESTS=1 to run native Pyo plugin tests.")
class MasterPluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "Resources",
            "modules",
            "Synthesis",
            "AdditiveSynth.c5",
        )

    def test_chaosmod_mono_depth_zero_matches_dry_unity_gain(self):
        dry = _render_to_array(_make_snapshot(self.mod_path, nchnls=1), nchnls=1)
        wet = _render_to_array(
            _make_snapshot(self.mod_path, nchnls=1, plugins={"0": ["ChaosMod", [0.5, 0.5, 0.0, 1], []]}),
            nchnls=1,
        )
        self.assertEqual(dry.shape, wet.shape)
        self.assertTrue(np.all(np.isfinite(wet)))
        max_diff = float(np.max(np.abs(dry - wet)))
        self.assertLess(max_diff, 1e-5, f"Mono ChaosMod depth=0 altered gain (max_abs_diff={max_diff})")

    def test_chaosmod_mono_bypass_and_active_stay_single_channel_bounded(self):
        from pyo import Server, Sig
        from Resources.audio import CeciliaChaosModPlugin

        srv = Server(sr=44100, nchnls=1, buffersize=256, duplex=0, audio="offline")
        srv.boot()
        try:
            with tempfile.TemporaryDirectory() as td:
                lines = [
                    _FakeLine("p1", curved=False, data=[(0.0, 0.5), (0.4, 0.5)]),
                    _FakeLine("p2", curved=False, data=[(0.0, 0.5), (0.4, 0.5)]),
                    _FakeLine("p3", curved=False, data=[(0.0, 0.8), (0.4, 0.8)]),
                ]
                knobs = [_FakeKnob("p1", 0.5), _FakeKnob("p2", 0.5), _FakeKnob("p3", 0.8)]
                from Resources import CeciliaLib

                prev_grapher = CeciliaLib.getVar("grapher")
                prev_total = CeciliaLib.getVar("totalTime")
                CeciliaLib.setVar("grapher", _FakeGrapher(lines))
                CeciliaLib.setVar("totalTime", 0.4)
                try:
                    sig = Sig(0.5)
                    bypassed = CeciliaChaosModPlugin(sig, [0.5, 0.5, 0.8, 0], knobs)
                    self.assertEqual(len(bypassed.out), 1, "Bypassed mono ChaosMod must remain 1 channel")
                    active = CeciliaChaosModPlugin(sig, [0.5, 0.5, 0.8, 1], knobs)
                    self.assertEqual(len(active.out), 1, "Active mono ChaosMod must remain 1 channel")
                    self.assertEqual(len(active.lfolo), 1)
                    self.assertEqual(len(active.lforo), 1)
                    self.assertEqual(len(active.lfoch), 1)
                    out_wav = os.path.join(td, "mono_bypass.wav")
                    srv.recordOptions(dur=0.05, filename=out_wav, fileformat=0, sampletype=3)
                    bypassed.out.out()
                    srv.start()
                    with AudioReader(out_wav) as reader:
                        arr = reader.read(reader.info.frames)
                    self.assertTrue(np.all(np.isfinite(arr)))
                    # Skip pyo's 5 ms (220-sample at 44.1 kHz) server startup gain ramp.
                    self.assertLess(float(np.max(np.abs(arr[256:] - 0.5))), 1e-5)
                finally:
                    CeciliaLib.setVar("grapher", prev_grapher)
                    CeciliaLib.setVar("totalTime", prev_total)
        finally:
            if srv.getIsBooted():
                srv.shutdown()

    def test_chaosmod_mono_active_peak_bounded_by_dry(self):
        dry = _render_to_array(_make_snapshot(self.mod_path, nchnls=1), nchnls=1)
        wet = _render_to_array(
            _make_snapshot(self.mod_path, nchnls=1, plugins={"0": ["ChaosMod", [0.5, 0.5, 0.8, 1], []]}),
            nchnls=1,
        )
        self.assertEqual(dry.shape, wet.shape)
        self.assertTrue(np.all(np.isfinite(wet)))
        dry_peak = float(np.max(np.abs(dry)))
        wet_peak = float(np.max(np.abs(wet)))
        self.assertLessEqual(
            wet_peak,
            dry_peak * 1.05,
            f"Mono ChaosMod active peak ({wet_peak}) exceeded dry peak ({dry_peak})",
        )

    def test_chaosmod_stereo_and_quad_remain_multichannel_finite(self):
        for nchnls in (2, 4):
            wet = _render_to_array(
                _make_snapshot(self.mod_path, nchnls=nchnls, plugins={"0": ["ChaosMod", [0.5, 0.5, 0.8, 1], []]}),
                nchnls=nchnls,
            )
            self.assertEqual(wet.shape[1], nchnls)
            self.assertTrue(np.all(np.isfinite(wet)))
            self.assertGreater(float(np.max(np.abs(wet))), 1e-3)
            # Stereo ChaosMod keeps distinct modulation between ch0 and ch1
            self.assertGreater(float(np.max(np.abs(wet[:, 0] - wet[:, 1]))), 1e-4)

    def test_plugin_empty_and_unrelated_grapher_curves_safe(self):
        from pyo import LinTable, Server, Sig
        from Resources import CeciliaLib
        from Resources.audio import CeciliaPlugin

        srv = Server(sr=44100, nchnls=2, buffersize=256, duplex=0, audio="offline")
        srv.boot()
        try:
            prev_grapher = CeciliaLib.getVar("grapher")
            prev_total = CeciliaLib.getVar("totalTime")
            CeciliaLib.setVar("totalTime", 0.4)
            try:
                knobs = [
                    _FakeKnob("k1", 0.25, play=1),
                    _FakeKnob("k2", 0.50, play=1),
                    _FakeKnob("k3", 0.75, play=1),
                ]
                # 1. Empty grapher data must not raise UnboundLocalError
                CeciliaLib.setVar("grapher", _FakeGrapher([]))
                plug_empty = CeciliaPlugin(Sig([0.0, 0.0]), [0.25, 0.50, 0.75, 1], knobs)
                self.assertIsInstance(plug_empty.table_p1, LinTable)
                self.assertIsInstance(plug_empty.table_p2, LinTable)
                self.assertIsInstance(plug_empty.table_p3, LinTable)
                self.assertAlmostEqual(plug_empty.table_p1.getTable()[0], 0.25, places=4)
                self.assertAlmostEqual(plug_empty.table_p2.getTable()[0], 0.50, places=4)
                self.assertAlmostEqual(plug_empty.table_p3.getTable()[0], 0.75, places=4)

                # 2. Unrelated curve in grapher must not be bound to missing plugin knobs
                unrelated = _FakeLine("unrelated_widget", curved=True, data=[(0.0, 0.99), (0.4, 0.99)])
                CeciliaLib.setVar("grapher", _FakeGrapher([unrelated]))
                plug_unrel = CeciliaPlugin(Sig([0.0, 0.0]), [0.25, 0.50, 0.75, 1], knobs)
                self.assertIsInstance(plug_unrel.table_p1, LinTable)
                self.assertAlmostEqual(plug_unrel.table_p1.getTable()[0], 0.25, places=4)
                self.assertAlmostEqual(plug_unrel.table_p2.getTable()[0], 0.50, places=4)
                self.assertAlmostEqual(plug_unrel.table_p3.getTable()[0], 0.75, places=4)
            finally:
                CeciliaLib.setVar("grapher", prev_grapher)
                CeciliaLib.setVar("totalTime", prev_total)
        finally:
            if srv.getIsBooted():
                srv.shutdown()


if __name__ == "__main__":
    unittest.main()
