"""Direct unit and DSP tests for MosaiqueSource, MosaiqueMemory, concat_banks, corpus_cycles, and Mosaique module modes."""

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ["HOME"] = "/tmp"
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

import numpy as np

from Resources import MosaiqueCorpus, MosaiqueGranular, MosaiqueMemory, MosaiqueSource, Wavetable
from Resources.AudioFileIO import AudioReader, AudioWriter
from Resources.OfflineRender import (
    OfflineRenderManager,
    RenderJob,
    RenderSettings,
    _read_wav_float64,
    _write_wav_float32,
    apply_sound_to_snapshot,
)


def _dsp_available():
    if os.environ.get("CECILIA_DSP_TESTS") != "1":
        return False
    try:
        import pyo  # noqa: F401
        return True
    except Exception:
        return False


DSP_AVAILABLE = _dsp_available()
MOSAIQUE_MODULES = ROOT / "Resources/modules/Mosaique"


def _make_corpus_fixture(folder, *, sr=44100, frames_per_slice=4096):
    t = np.arange(frames_per_slice, dtype=np.float64) / sr
    seg_a = np.column_stack((0.3 * np.sin(2 * np.pi * 220 * t), 0.3 * np.sin(2 * np.pi * 225 * t)))
    seg_b = np.column_stack((0.3 * np.sin(2 * np.pi * 660 * t), 0.3 * np.sin(2 * np.pi * 665 * t)))
    wav_a = folder / "slice_a.wav"
    wav_b = folder / "slice_b.wav"
    with AudioWriter(wav_a, sr, 2, frames_per_slice) as writer:
        writer.write(seg_a)
    with AudioWriter(wav_b, sr, 2, frames_per_slice) as writer:
        writer.write(seg_b)
    dur_ms = 1000.0 * frames_per_slice / sr
    manifest = folder / "corpus.json"
    manifest.write_text(json.dumps({
        "Corpus3D": {"data": {"1 1": [-1.0, 0.0, 0.0], "1 2": [1.0, 0.0, 0.0]}},
        "CorpusInfos": {"data": {
            "1 1": [2, sr, dur_ms, 0, frames_per_slice - 1, 1],
            "1 2": [2, sr, dur_ms, 0, frames_per_slice - 1, 1],
        }},
        "CorpusPath": {"data": {"1 1": str(wav_a), "1 2": str(wav_b)}},
        "1Corpus": {"audioSourcePath": "absolute"},
    }), encoding="utf-8")
    return manifest, wav_a, wav_b


def _make_sparse_packed_corpus(folder, *, sr=44100, slice_frames=8192, gap_frames=40000):
    """One recording with a large unused gap so concat_banks() packs only the active slices."""
    folder.mkdir(parents=True, exist_ok=True)
    t = np.arange(slice_frames, dtype=np.float64) / sr
    low = np.column_stack((0.35 * np.sin(2 * np.pi * 220 * t), 0.35 * np.sin(2 * np.pi * 220 * t)))
    high = np.column_stack((0.35 * np.sin(2 * np.pi * 660 * t), 0.35 * np.sin(2 * np.pi * 660 * t)))
    gap = np.zeros((gap_frames, 2), dtype=np.float64)
    full = np.concatenate((low, gap, high))
    wav = folder / "sparse_bank.wav"
    with AudioWriter(wav, sr, 2, len(full)) as writer:
        writer.write(full)
    start_b = slice_frames + gap_frames
    dur_ms = 1000.0 * slice_frames / sr
    manifest = folder / "sparse_corpus.json"
    manifest.write_text(json.dumps({
        "Corpus3D": {"data": {"1 1": [-1.0, 0.0, 0.0], "1 2": [1.0, 0.0, 0.0]}},
        "CorpusInfos": {"data": {
            "1 1": [2, sr, dur_ms, 0, slice_frames - 1, 1],
            "1 2": [2, sr, dur_ms, start_b, start_b + slice_frames - 1, 1],
        }},
        "CeciliaAudioBanks": {"1": wav.name},
    }), encoding="utf-8")
    return manifest, wav, len(full)


class _WidgetStub:
    def __init__(self, name, value):
        self._name = name
        self._value = value

    def getName(self):
        return self._name

    def getValue(self):
        return self._value

    def setValue(self, value):
        self._value = value


class MosaiqueSourceTests(unittest.TestCase):
    def test_corpus_input_and_controls_schemas(self):
        slot = MosaiqueSource.corpus_input()
        self.assertEqual(slot["type"], "cfilein")
        self.assertEqual(slot["name"], "manifest")
        self.assertEqual(slot["file_type"], "json")
        self.assertTrue(slot["corpus"])
        self.assertFalse(slot.get("optional"))
        self.assertTrue(slot["file_only"])

        opt_slot = MosaiqueSource.corpus_input(optional=True)
        self.assertTrue(opt_slot["optional"])

        fixed = MosaiqueSource.controls(live=False)
        fixed_by_name = {ctrl["name"]: ctrl for ctrl in fixed}
        self.assertEqual(set(fixed_by_name), {"x", "y", "z", "warpx", "warpy", "warpz"})
        for axis in ("x", "y", "z"):
            self.assertEqual(fixed_by_name["warp" + axis]["rate"], "i")
            self.assertTrue(fixed_by_name[axis]["up"])
            self.assertEqual(fixed_by_name[axis]["col"], "grey")
            self.assertFalse(fixed_by_name[axis]["half"])
            self.assertEqual(fixed_by_name[axis]["unit"], "")

        live_pair = MosaiqueSource.controls(live=True, pair=True, neighbors=4)
        live_by_name = {ctrl["name"]: ctrl for ctrl in live_pair}
        self.assertIn("corpusinput", live_by_name)
        self.assertEqual(live_by_name["corpusinput"]["value"], ["First", "Second", "Both"])
        self.assertEqual(live_by_name["corpusinput"]["init"], "Both")
        self.assertEqual(live_by_name["neighbors"]["init"], 4)
        for name in ("matchrate", "neighbormode", "hold", "matchsource", "bridgeports"):
            self.assertIn(name, live_by_name)
        for axis in ("x", "y", "z"):
            self.assertEqual(live_by_name["warp" + axis]["rate"], "k")

    def test_paired_inputs_clamps_indices(self):
        self.assertEqual(MosaiqueSource.paired_inputs(-3), ("snd1",))
        self.assertEqual(MosaiqueSource.paired_inputs(0), ("snd1",))
        self.assertEqual(MosaiqueSource.paired_inputs(1), ("snd2",))
        self.assertEqual(MosaiqueSource.paired_inputs(2), ("snd1", "snd2"))
        self.assertEqual(MosaiqueSource.paired_inputs(99), ("snd1", "snd2"))

    def test_corpus_variant_base_recognizes_mosaique_paths_only(self):
        self.assertEqual(
            MosaiqueSource.corpus_variant_base("Resources/modules/Mosaique/MosaiqueBinWarper.c5"),
            "BinWarper",
        )
        self.assertEqual(
            MosaiqueSource.corpus_variant_base(r"C:\Cecilia\modules\Mosaique\MosaiqueCrossSynth2.c5"),
            "CrossSynth2",
        )
        self.assertEqual(
            MosaiqueSource.corpus_variant_base("Mosaique/MosaiqueSpectralPad.c5"),
            "SpectralPad",
        )
        self.assertEqual(MosaiqueSource.corpus_variant_base("Resources/modules/Spectral/BinWarper.c5"), "")
        self.assertEqual(MosaiqueSource.corpus_variant_base("Resources/modules/Synthesis/SpectralPad.c5"), "")

    def test_replaced_inputs_for_all_variant_types(self):
        def mod(rel_path, *, builtin=True, manifest="/tmp/c.json", popups=None):
            inputs = {"manifest": {"path": manifest}} if manifest is not None else {}
            return {
                "builtin": builtin,
                "module_path": f"Resources/modules/{rel_path}",
                "settings": {"userInputs": inputs, "userTogglePopups": dict(popups or {})},
            }

        self.assertEqual(MosaiqueSource.replaced_inputs(mod("Mosaique/MosaiqueTranspose.c5", manifest=""), is_source=True), ())
        self.assertEqual(MosaiqueSource.replaced_inputs(mod("Mosaique/MosaiqueTranspose.c5", builtin=False), is_source=True), ())

        self.assertEqual(MosaiqueSource.replaced_inputs(mod("Mosaique/MosaiqueTranspose.c5"), is_source=True), ("snd",))
        self.assertEqual(MosaiqueSource.replaced_inputs(mod("Mosaique/MosaiqueTranspose.c5"), is_source=False), ())

        self.assertEqual(MosaiqueSource.replaced_inputs(mod("Mosaique/MosaiqueCrossSynth.c5"), is_source=False), ("snd1", "snd2"))
        self.assertEqual(
            MosaiqueSource.replaced_inputs(mod("Mosaique/MosaiqueCrossSynth.c5", popups={"corpusinput": 1}), is_source=False),
            ("snd2",),
        )
        self.assertEqual(
            MosaiqueSource.replaced_inputs(mod("Mosaique/MosaiqueCrossSynth.c5", popups={"corpusinput": 0}), is_source=True),
            ("snd1",),
        )
        self.assertEqual(
            MosaiqueSource.replaced_inputs(mod("Mosaique/MosaiqueMorphing.c5", popups={"corpusinput": 2}), is_source=False),
            ("snd1", "snd2"),
        )

        self.assertEqual(MosaiqueSource.replaced_inputs(mod("Mosaique/MosaiqueWaveScanSynth.c5"), is_source=True), ("table",))
        self.assertEqual(MosaiqueSource.replaced_inputs(mod("Mosaique/MosaiqueSinusoidalNoiseResynth.c5"), is_source=True), ("recording",))
        self.assertEqual(MosaiqueSource.replaced_inputs(mod("Mosaique/MosaiqueWavetableMorph.c5"), is_source=True), ())

    def test_initial_matches_prepared_corpus_and_prepare_spectral_slice(self):
        with tempfile.TemporaryDirectory(prefix="cec_msrc_") as tmp:
            manifest, _, _ = _make_corpus_fixture(Path(tmp))
            corpus = MosaiqueCorpus.load_corpus(manifest)

            state = {
                "userInputs": {"manifest": {"path": str(manifest)}},
                "userSliders": [_WidgetStub("x", 0.9), _WidgetStub("y", 0.0), _WidgetStub("z", 0.0)],
                "userTogglePopups": [_WidgetStub("warpx", False), _WidgetStub("warpy", False), _WidgetStub("warpz", False)],
            }
            matches = MosaiqueSource.initial_matches(corpus, state, 2)
            self.assertEqual([s.slice_id for s in matches], [2, 1])

            state["_prepared_corpus"] = (str(manifest), corpus)
            self.assertIs(MosaiqueSource.prepared_corpus(state, str(manifest)), corpus)
            self.assertNotIn("_prepared_corpus", state)

            state["_prepared_corpus"] = ("/other/path.json", object())
            loaded = MosaiqueSource.prepared_corpus(state, str(manifest))
            self.assertEqual(len(loaded.slices), 2)

            non_spectral = SimpleNamespace(state=dict(state), module_class=type("Plain", (), {}))
            self.assertIsNone(MosaiqueSource.prepare_spectral_slice(non_spectral))

            reports = []
            spectral_inst = SimpleNamespace(
                state=dict(state),
                module_class=type("Spec", (), {"uses_corpus_spectrum": True}),
            )
            chosen = MosaiqueSource.prepare_spectral_slice(spectral_inst, report=reports.append)
            self.assertEqual(chosen.slice_id, 2)
            self.assertEqual(reports, ["Reading corpus index"])

    def test_guard_fft_resize_allows_within_budget_and_blocks_over_budget(self):
        calls = []

        class FakeModule:
            sr = 44100
            snd = [0, 0]
            fftsize_index = 2
            fin = SimpleNamespace(size=1024, overlaps=4)

            @MosaiqueSource.guard_fft_resize
            def fftsize(self, index, value):
                calls.append((index, value))
                self.fin.size = int(value)

        widget = _WidgetStub("fftsize", 2)
        mod = FakeModule()
        mod._cecilia_owner = SimpleNamespace(
            path="Resources/modules/Mosaique/MosaiqueTranspose.c5",
            state={"userTogglePopups": [widget]},
        )
        engine = SimpleNamespace(_live_corpus_memory=None)
        fake_lib = SimpleNamespace(getVar=lambda name: engine, showErrorDialog=Mock())

        with patch("Resources.audio.CeciliaLib", fake_lib), \
             patch("Resources.RenderMemory.process_rss", return_value=100 * 1024**2), \
             patch("Resources.RenderMemory.sample_width", return_value=4):
            mod.fftsize(2, "1024")
            self.assertEqual(calls, [])

            mod.fftsize(3, "2048")
            self.assertEqual(calls, [(3, "2048")])
            self.assertEqual(mod.fin.size, 2048)

            mod.fftsize_index = 3
            prev_bytes = MosaiqueMemory.spectral_bytes("Transpose", 2048, 4, 2, 44100, 4)
            next_bytes = MosaiqueMemory.spectral_bytes("Transpose", 4096, 4, 2, 44100, 4)
            engine._live_corpus_memory = (512 * 1024**2, prev_bytes, 100 * 1024**2)
            mod.fftsize(4, "4096")
            self.assertEqual(calls[-1], (4, "4096"))
            self.assertEqual(mod.fftsize_index, 4)
            self.assertEqual(engine._live_corpus_memory[1], next_bytes)
            fake_lib.showErrorDialog.assert_not_called()

            widget.setValue(8)
            engine._live_corpus_memory = (1024, next_bytes, 100 * 1024**2)
            mod.fftsize(8, "65536")
            self.assertEqual(len(calls), 2)
            self.assertEqual(mod.fin.size, 4096)
            self.assertEqual(widget.getValue(), 4)
            fake_lib.showErrorDialog.assert_called_once()
            self.assertEqual(fake_lib.showErrorDialog.call_args[0][0], "Playback RAM budget")

    def test_start_cecilia_sound_skips_audio_prompt_for_corpus_replaced_inputs(self):
        from Resources import CeciliaLib
        from Resources.Session import ChainSession, ModuleInstance

        with tempfile.TemporaryDirectory(prefix="cec_play_val_") as tmp:
            manifest, _, _ = _make_corpus_fixture(Path(tmp))
            cases = [
                ("MosaiqueTranspose.c5", {"manifest": {"mode": 0, "path": str(manifest), "file_type": "json"}}, [], None),
                ("MosaiqueWaveScanSynth.c5", {"manifest": {"mode": 0, "path": str(manifest), "file_type": "json"}}, [], None),
                ("MosaiqueSinusoidalNoiseResynth.c5", {"manifest": {"mode": 0, "path": str(manifest), "file_type": "json"}}, [], None),
                ("MosaiqueCrossSynth.c5", {"snd1": {"mode": 0, "path": ""}, "snd2": {"mode": 0, "path": ""}, "manifest": {"mode": 0, "path": str(manifest), "file_type": "json"}}, [], None),
                ("MosaiqueCrossSynth.c5", {"snd1": {"mode": 0, "path": ""}, "snd2": {"mode": 0, "path": ""}, "manifest": {"mode": 0, "path": str(manifest), "file_type": "json"}}, [_WidgetStub("corpusinput", 1)], "snd1"),
                ("MosaiqueCrossSynth.c5", {"snd1": {"mode": 0, "path": ""}, "snd2": {"mode": 0, "path": ""}, "manifest": {"mode": 0, "path": str(manifest), "file_type": "json"}}, [_WidgetStub("corpusinput", 0)], "snd2"),
                ("MosaiqueTranspose.c5", {"manifest": {"mode": 0, "path": "", "file_type": "json"}}, [], "manifest"),
            ]
            for filename, user_inputs, popups, expected_prompt in cases:
                with self.subTest(module=filename, expected_prompt=expected_prompt):
                    inst = ModuleInstance(str(MOSAIQUE_MODULES / filename), object, [], builtin=True)
                    inst.state["userInputs"] = copy.deepcopy(user_inputs)
                    inst.state["userTogglePopups"] = list(popups)
                    inst.state["currentModuleName"] = Path(filename).stem
                    chain = ChainSession()
                    chain.append(inst)

                    prompted = []
                    fake_cp = SimpleNamespace(
                        getCfileinFromName=lambda k: SimpleNamespace(label=k, onLoadFile=lambda: False),
                        resetMeter=Mock(),
                    )
                    fake_srv = SimpleNamespace(
                        isAudioServerRunning=lambda: False,
                        cleanup_module=Mock(),
                        shutdown=Mock(),
                        reinit=Mock(),
                        boot=Mock(),
                        loadModule=Mock(return_value=False),
                    )
                    with patch.object(CeciliaLib, "session", chain), \
                         patch.object(CeciliaLib, "getControlPanel", return_value=fake_cp), \
                         patch.object(CeciliaLib, "resetControls", Mock()), \
                         patch.object(CeciliaLib, "showErrorDialog", side_effect=lambda title, msg: prompted.append((title, msg))), \
                         patch.object(CeciliaLib, "getVar", side_effect=lambda name: {
                             "audioServer": fake_srv,
                             "userInputs": inst.state["userInputs"],
                             "currentModuleRef": object(),
                         }.get(name)):
                        CeciliaLib.startCeciliaSound()

                    if expected_prompt is None:
                        self.assertEqual(prompted, [], f"{filename} unexpectedly prompted for audio input: {prompted}")
                        fake_srv.loadModule.assert_called_once()
                    else:
                        self.assertEqual(len(prompted), 1)
                        self.assertIn(expected_prompt, prompted[0][1])
                        fake_srv.loadModule.assert_not_called()


class MosaiquePackingAndBudgetTests(unittest.TestCase):
    def test_live_parallel_warp_matches_lazy_and_offline_ranks_bit_for_bit(self):
        xyz = [(0, 0, 0), (0, 1, 0), (0, 1, 0), (-1, 0, 0), (1, -1, 0)]
        entries = [MosaiqueCorpus.Slice(1, i, 'bank.wav', i, 1, 44100, 1, point)
                   for i, point in enumerate(xyz)]
        lazy, offline, live = (MosaiqueCorpus.Corpus(entries, {}) for _ in range(3))
        warped = (True, True, True)
        with patch.object(MosaiqueCorpus, 'PARALLEL_WARP_MIN_SLICES', len(entries)), \
             patch.object(os, 'process_cpu_count', return_value=3, create=True), \
             patch.object(MosaiqueCorpus, 'ThreadPoolExecutor', wraps=MosaiqueCorpus.ThreadPoolExecutor) as pools:
            expected = lazy.nearest((0, 0, 0), len(entries), warp_axes=warped)
            with patch.dict(os.environ, {'CECILIA_OFFLINE_WORKER': '1'}):
                MosaiqueSource.prepare_warp_for_playback(offline, warped)
            pools.assert_not_called()
            with patch.dict(os.environ, {'CECILIA_OFFLINE_WORKER': '0'}):
                MosaiqueSource.prepare_warp_for_playback(live, warped)
            pools.assert_called_once()
            self.assertEqual(live.nearest((0, 0, 0), len(entries), warp_axes=warped), expected)
        self.assertEqual(lazy._warped_xyz.tobytes(), offline._warped_xyz.tobytes())
        self.assertEqual(lazy._warped_xyz.tobytes(), live._warped_xyz.tobytes())

    def test_load_corpus_enforces_memory_limit(self):
        with tempfile.TemporaryDirectory(prefix="cec_mlimit_") as tmp:
            manifest, _, _ = _make_corpus_fixture(Path(tmp))
            with self.assertRaises(MemoryError):
                MosaiqueCorpus.load_corpus(manifest, memory_limit=64)
            corpus = MosaiqueCorpus.load_corpus(manifest, memory_limit=10 * 1024**2)
            self.assertEqual(len(corpus.slices), 2)

    def test_corpus_lazy_warp_bisect_get_and_argpartition_tie_parity(self):
        # Verify lazy _warped_xyz, O(log N) bisect get(), duplicate rejection, and exact tie-breaking
        pts = [
            (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (1.0, 0.0, 0.0),
            (1.0, 0.0, 0.0), (1.0, 0.0, 0.0), (2.0, 0.0, 0.0),
            (1.0, 0.0, 0.0), (-1.0, 0.0, 0.0),
        ]
        entries = [
            MosaiqueCorpus.Slice(group, idx, "bank.wav", idx * 10, 10, 44100, 1, pt)
            for group in (1, 2) for idx, pt in enumerate(pts, 1)
        ]
        corpus = MosaiqueCorpus.Corpus(entries, {})
        self.assertIsNone(corpus._warped_xyz)

        # Unwarped query must NOT build _warped_xyz
        unwarped = corpus.nearest((0.0, 0.0, 0.0), 5, warp_axes=(False, False, False))
        self.assertIsNone(corpus._warped_xyz)
        self.assertEqual([(s.corpus_id, s.slice_id) for s, _ in unwarped], [(1, 1), (1, 2), (2, 1), (2, 2), (1, 3)])

        # Blockwise argpartition must match full-corpus scan identically even with boundary ties
        with patch.object(MosaiqueCorpus, "MATCH_BLOCK_SIZE", 3):
            blocked = corpus.nearest((0.0, 0.0, 0.0), 5, warp_axes=(False, False, False))
            self.assertEqual(blocked, unwarped)
            single_group = corpus.nearest((0.0, 0.0, 0.0), 4, corpora=(2,))
            self.assertEqual([(s.corpus_id, s.slice_id) for s, _ in single_group], [(2, 1), (2, 2), (2, 3), (2, 4)])

        # Warped query builds _warped_xyz lazily
        warped = corpus.nearest((0.0, 0.0, 0.0), 3, warp_axes=(True, False, False))
        self.assertIsNotNone(corpus._warped_xyz)
        self.assertEqual(len(warped), 3)

        # bisect-backed get() and duplicate ID guard
        self.assertEqual(corpus.get(1, 1).slice_id, 1)
        self.assertEqual(corpus.get(2, 8).slice_id, 8)
        self.assertIsNone(corpus.get(1, 99))
        self.assertIsNone(corpus.get(3, 1))
        with self.assertRaises(ValueError):
            MosaiqueCorpus.Corpus([entries[0], entries[0]], {})
        self.assertEqual(Wavetable.corpus_bank_bytes(0, 4), 0)

    def test_concat_banks_packs_sparse_and_skips_whole_or_dense_files(self):
        with tempfile.TemporaryDirectory(prefix="cec_cbank_") as tmp:
            folder = Path(tmp)
            # 1. Whole-file slices should NOT be packed
            whole_manifest, _, _ = _make_corpus_fixture(folder)
            whole_corpus = MosaiqueCorpus.load_corpus(whole_manifest)
            self.assertEqual(MosaiqueGranular.concat_banks(whole_corpus), {})

            # 2. Sparse recording with large gap SHOULD be packed
            sparse_manifest, sparse_wav, full_frames = _make_sparse_packed_corpus(folder)
            sparse_corpus = MosaiqueCorpus.load_corpus(sparse_manifest)
            banks = MosaiqueGranular.concat_banks(sparse_corpus)
            key = str(sparse_wav.resolve())
            self.assertIn(key, banks)
            self.assertLess(banks[key].frames, full_frames)
            self.assertEqual(banks[key].channels, 2)

            # 3. Dense recording where guard padding makes packed >= source should NOT be packed
            dense_manifest, _, _ = _make_sparse_packed_corpus(folder / "dense", slice_frames=100, gap_frames=2)
            dense_corpus = MosaiqueCorpus.load_corpus(dense_manifest)
            self.assertEqual(MosaiqueGranular.concat_banks(dense_corpus), {})

    def test_corpus_bank_multichannel_wrap_entries_subset_and_scratch_cleanup(self):
        with tempfile.TemporaryDirectory(prefix="cec_cbank_ch_") as tmp:
            folder = Path(tmp)
            manifest, wav_a, _ = _make_corpus_fixture(folder, frames_per_slice=128)
            corpus = MosaiqueCorpus.load_corpus(manifest)
            only_first = [corpus.get(1, 1)]
            bank = MosaiqueGranular.CorpusBank(corpus, channels=4, entries=only_first)
            self.assertEqual(bank.channels, 4)
            self.assertEqual(bank.frames, 128 + 8)

            out = folder / "packed_4ch.caf"
            block_sizes = []
            write = AudioWriter.write

            def record_block(writer, block):
                block_sizes.append(block.size)
                return write(writer, block)

            with patch.object(MosaiqueGranular, "BLOCK_SAMPLES", 12), patch.object(AudioWriter, "write", record_block):
                bank.write(out, 44100)
            self.assertLessEqual(max(block_sizes), 12)
            with AudioReader(out) as reader:
                self.assertEqual((reader.info.frames, reader.info.channels), (bank.frames, 4))
                data = reader.read(bank.frames)
            # Channels 2 and 3 wrap channels 0 and 1 via modulo indexing
            np.testing.assert_allclose(data[:, 2], data[:, 0], atol=1e-7)
            np.testing.assert_allclose(data[:, 3], data[:, 1], atol=1e-7)
            np.testing.assert_array_equal(data[:4], 0)
            np.testing.assert_array_equal(data[-4:], 0)

            # load_table cleans up its temporary scratch directory
            scratch = folder / "scratch"
            scratch.mkdir()
            loaded_paths = []
            bank.load_table(lambda p: (loaded_paths.append(p), p)[1], 44100, scratch_dir=str(scratch))
            self.assertEqual(len(loaded_paths), 1)
            self.assertFalse(Path(loaded_paths[0]).exists())
            self.assertEqual(list(scratch.iterdir()), [])

            # load_data_table matches bank.write() sample-for-sample without temp disk I/O
            class FakeTableBase:
                def __init__(self, size):
                    self._buf = np.zeros(size, dtype=np.float32)
                def getTableStream(self):
                    return self._buf

            class FakeDataTable:
                def __init__(self, size, chnls=1):
                    self._base_objs = [FakeTableBase(size) for _ in range(chnls)]

            progress_events = []
            dt4 = bank.load_data_table(FakeDataTable, progress=lambda *a: progress_events.append(a))
            dt4_arr = np.column_stack([b._buf for b in dt4._base_objs])
            np.testing.assert_allclose(dt4_arr, data, atol=1e-7)
            self.assertTrue(any(e[0] == "Packing corpus audio" for e in progress_events))
            self.assertEqual(progress_events[-1], ("Loading grain table",))

            mono_bank = MosaiqueGranular.CorpusBank(corpus, channels=1, entries=only_first)
            mono_out = folder / "packed_1ch.caf"
            mono_bank.write(mono_out, 44100)
            with AudioReader(mono_out) as reader:
                mono_ref = reader.read(mono_bank.frames)[:, 0]
            dt1 = mono_bank.load_data_table(FakeDataTable)
            np.testing.assert_allclose(dt1._base_objs[0]._buf, mono_ref, atol=1e-7)

            # load_audio_table matches AudioReader for exact sub-slices
            dt_slice = MosaiqueGranular.load_audio_table(FakeDataTable, str(wav_a), start=16, frames=64)
            with AudioReader(wav_a) as reader:
                slice_ref = np.concatenate(list(reader.blocks(16, 64)))
            dt_slice_arr = np.column_stack([b._buf for b in dt_slice._base_objs])
            np.testing.assert_allclose(dt_slice_arr, slice_ref, atol=1e-7)

    def test_batched_corpus_rows_match_scalar_fft_bytes_and_respect_block_limit(self):
        rng = np.random.default_rng(122)
        lengths = [2048] * 4 + [511] * 3 + [16384] * 4 + [1, 2, 65536, 65537]
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / 'bank.wav')
            keys = []
            start = 0
            for length in lengths:
                keys.append((path, start, length))
                start += length + (17 if length == 511 else 0)
            with AudioWriter(path, 48000, 6, start) as target:
                target.write(rng.normal(0, .1, (start, 6)))
            for dtype in (np.complex64, np.complex128):
                with self.subTest(dtype=dtype), AudioReader(path) as source:
                    expected = np.zeros((len(keys), Wavetable.HARMONIC_BANDS[-1] + 1), dtype=dtype)
                    for i, (_, first, length) in enumerate(keys):
                        cycle = Wavetable._read_cycle(source, first, length)
                        spectrum = Wavetable._cycle_harmonics(cycle, path)
                        expected[i, :len(spectrum)] = spectrum
                    actual = np.full_like(expected, np.nan)
                    with patch.object(source, 'read', wraps=source.read) as reads, \
                         patch.object(Wavetable, '_batch_harmonics', wraps=Wavetable._batch_harmonics) as batches:
                        Wavetable._read_corpus_harmonics(source, keys, actual)
                    self.assertEqual(actual.tobytes(), expected.tobytes())
                    self.assertEqual([c.args[0].shape for c in batches.call_args_list],
                                     [(4, 2048), (3, 511), (4, 16384)])
                    self.assertEqual(reads.call_args_list[0].args[0], 4 * 2048)
                    self.assertTrue(all(c.args[0] <= source.block_frames for c in reads.call_args_list))

    def test_corpus_cycles_deduplicates_and_bounded_fft_matches_full(self):
        with tempfile.TemporaryDirectory(prefix="cec_ccyc_") as tmp:
            folder = Path(tmp)
            manifest, wav_a, _ = _make_corpus_fixture(folder, frames_per_slice=4096)
            doc = json.loads(manifest.read_text(encoding="utf-8"))
            # Add slice 1 3 pointing to the exact same file/range as slice 1 1
            doc["Corpus3D"]["data"]["1 3"] = [0.0, 1.0, 0.0]
            doc["CorpusInfos"]["data"]["1 3"] = doc["CorpusInfos"]["data"]["1 1"][:]
            doc["CorpusPath"]["data"]["1 3"] = str(wav_a)
            manifest.write_text(json.dumps(doc), encoding="utf-8")

            corpus = MosaiqueCorpus.load_corpus(manifest)
            groups_2048 = Wavetable.corpus_cycles(corpus, "2048")
            self.assertEqual(len(groups_2048), 2)
            self.assertEqual(sum(len(v) for v in groups_2048.values()), 3)
            shared = next(v for v in groups_2048.values() if len(v) == 2)
            self.assertEqual({e.slice_id for e in shared}, {1, 3})

            groups_single = Wavetable.corpus_cycles(corpus, "Single Cycle")
            self.assertEqual(len(groups_single), 2)
            self.assertTrue(all(key[2] == 4096 for key in groups_single))

            # Verify _wave_blocks + _periodic_rows matches full irfft identically
            rng = np.random.default_rng(7)
            harmonics = (rng.normal(size=(5, 33)) + 1j * rng.normal(size=(5, 33)))
            harmonics[:, 0] = 0
            full = np.fft.irfft(harmonics, n=Wavetable.TABLE_SIZE, axis=1)
            peak = float(np.max(np.abs(full)))
            expected = Wavetable._periodic_rows(full, peak)
            blocked = []
            for block in Wavetable._wave_blocks(harmonics):
                blocked.extend(Wavetable._periodic_rows(block, peak))
            np.testing.assert_allclose(blocked, expected, atol=1e-12, rtol=0)


class MosaiqueMemoryTests(unittest.TestCase):
    def test_processor_name_and_has_corpus_modules(self):
        expected_20 = {
            "MosaiqueConcat.c5": "Concat",
            "MosaiqueUltimateGrainer.c5": "UltimateGrainer",
            "MosaiqueWavetableMorph.c5": "WavetableMorph",
            "MosaiqueUltimateWavetable.c5": "UltimateWavetable",
            "MosaiqueWaveScanSynth.c5": "WaveScanSynth",
            "MosaiqueSpectralPad.c5": "SpectralPad",
            "MosaiqueSinusoidalNoiseResynth.c5": "SinusoidalNoiseResynth",
            **{f"Mosaique{name}.c5": name for name in MosaiqueMemory.SPECTRAL},
        }
        self.assertEqual(len(expected_20), 20)
        for filename, expected in expected_20.items():
            self.assertEqual(MosaiqueMemory.processor_name(f"Resources/modules/Mosaique/{filename}"), expected)

        for stock in (
            "Resources/modules/Spectral/Transpose.c5",
            "Resources/modules/Synthesis/SpectralPad.c5",
            "Resources/modules/Dynamics/Distortion.c5",
            "Resources/modules/Mosaique/UnknownModule.c5",
        ):
            self.assertEqual(MosaiqueMemory.processor_name(stock), "")

        self.assertTrue(MosaiqueMemory.has_corpus_modules({
            "modules": [{"module_path": "Resources/modules/Mosaique/MosaiqueTranspose.c5"}]
        }))
        self.assertFalse(MosaiqueMemory.has_corpus_modules({
            "modules": [{"module_path": "Resources/modules/Spectral/Transpose.c5"}]
        }))

    def test_choice_and_slider_helpers(self):
        values = ("a", "b", "c")
        self.assertEqual(MosaiqueMemory.choice({}, "mode", values, "b"), "b")
        self.assertEqual(MosaiqueMemory.choice({"userTogglePopups": {"mode": -5}}, "mode", values, "b"), "a")
        self.assertEqual(MosaiqueMemory.choice({"userTogglePopups": {"mode": 99}}, "mode", values, "b"), "c")
        self.assertEqual(MosaiqueMemory.choice({"userTogglePopups": {"mode": 0}}, "mode", values, "b"), "a")

        self.assertEqual(MosaiqueMemory.slider({}, "maxd", 5.0), 5.0)
        self.assertEqual(MosaiqueMemory.slider({"userSliders": {"maxd": [12.5, 0]}}, "maxd", 5.0), 12.5)

    def test_spectral_bytes_scales_with_parameters_and_stages(self):
        base = MosaiqueMemory.spectral_bytes("Transpose", 1024, 4, 2, 44100, 4)
        bigger_fft = MosaiqueMemory.spectral_bytes("Transpose", 4096, 4, 2, 44100, 4)
        more_overlaps = MosaiqueMemory.spectral_bytes("Transpose", 1024, 8, 2, 44100, 4)
        more_channels = MosaiqueMemory.spectral_bytes("Transpose", 1024, 4, 4, 44100, 4)
        double_prec = MosaiqueMemory.spectral_bytes("Transpose", 1024, 4, 2, 44100, 8)
        with_history = MosaiqueMemory.spectral_bytes("BinWarper", 1024, 4, 2, 44100, 4, history=2.0)
        with_delay = MosaiqueMemory.spectral_bytes("SpectralDelay", 1024, 4, 2, 44100, 4, delay=2.0)
        pair_stages = MosaiqueMemory.spectral_bytes("CrossSynth", 1024, 4, 2, 44100, 4)

        self.assertGreater(bigger_fft, base)
        self.assertGreater(more_overlaps, base)
        self.assertEqual(more_channels, 2 * base)
        self.assertEqual(double_prec, 2 * base)
        self.assertGreater(with_history, base)
        self.assertEqual(with_history, with_delay)
        self.assertGreater(pair_stages, base)

    def test_estimate_module_memory_across_families_and_index_reuse(self):
        with tempfile.TemporaryDirectory(prefix="cec_mmem_") as tmp:
            manifest, wav_a, _ = _make_corpus_fixture(Path(tmp))

            def make_module(name, *, with_manifest=True, sliders=None, popups=None, extra_inputs=None):
                inputs = {"manifest": {"path": str(manifest)}} if with_manifest else {}
                if extra_inputs:
                    inputs.update(extra_inputs)
                return {
                    "builtin": True,
                    "module_path": f"Resources/modules/Mosaique/Mosaique{name}.c5",
                    "settings": {
                        "userInputs": inputs,
                        "userSliders": dict(sliders or {}),
                        "userTogglePopups": dict(popups or {}),
                    },
                }

            indexes = {}
            concat_bytes, concat_slots = MosaiqueMemory.estimate_module_memory(
                make_module("Concat"), "Concat", 2, 44100, 4, 4.0, 256,
                routed=False, budget=None, indexes=indexes,
            )
            self.assertGreater(concat_bytes, 0)
            self.assertIn("manifest", concat_slots)
            self.assertIn(str(manifest), indexes)
            cached_corpus = indexes[str(manifest)]

            grainer_bytes, grainer_slots = MosaiqueMemory.estimate_module_memory(
                make_module("UltimateGrainer"), "UltimateGrainer", 2, 44100, 4, 4.0, 256,
                routed=False, budget=None, indexes=indexes,
            )
            self.assertIs(indexes[str(manifest)], cached_corpus)
            self.assertGreater(grainer_bytes, MosaiqueMemory.PACK_SCRATCH)
            self.assertIn("manifest", grainer_slots)

            wt_builtin, wt_slots = MosaiqueMemory.estimate_module_memory(
                make_module("WavetableMorph", with_manifest=False), "WavetableMorph", 2, 44100, 4, 4.0, 256,
                routed=False, budget=None, indexes=indexes,
            )
            wt_corpus, _ = MosaiqueMemory.estimate_module_memory(
                make_module("WavetableMorph", with_manifest=True), "WavetableMorph", 2, 44100, 4, 4.0, 256,
                routed=False, budget=None, indexes=indexes,
            )
            wt_corpus_poly, _ = MosaiqueMemory.estimate_module_memory(
                make_module("WavetableMorph", with_manifest=True, popups={"polynum": 3}),
                "WavetableMorph", 2, 44100, 4, 4.0, 256, routed=False, budget=None, indexes=indexes,
            )
            self.assertGreater(wt_builtin, MosaiqueMemory.PACK_SCRATCH)
            self.assertGreater(wt_corpus, MosaiqueMemory.PACK_SCRATCH)
            self.assertGreater(wt_corpus_poly, wt_corpus)
            self.assertTrue({"manifest", "tablea", "tableb", "pitchtable", "amptable"} <= wt_slots)

            uwt_bytes, _ = MosaiqueMemory.estimate_module_memory(
                make_module("UltimateWavetable", with_manifest=True, popups={"polynum": 3}),
                "UltimateWavetable", 2, 44100, 4, 4.0, 256, routed=False, budget=None, indexes=indexes,
            )
            self.assertGreater(uwt_bytes, wt_corpus_poly)

            pad_stock_idx = {}
            pad_stock, pad_slots = MosaiqueMemory.estimate_module_memory(
                make_module("SpectralPad", popups={"timbre_a": 0, "timbre_b": 0}),
                "SpectralPad", 4, 44100, 4, 4.0, 256, routed=False, budget=None, indexes=pad_stock_idx,
            )
            self.assertEqual(pad_stock_idx, {})
            self.assertTrue({"manifest", "tablea", "tableb"} <= pad_slots)

            pad_corpus_idx = {}
            pad_corpus, _ = MosaiqueMemory.estimate_module_memory(
                make_module("SpectralPad"),
                "SpectralPad", 4, 44100, 4, 4.0, 256, routed=False, budget=None, indexes=pad_corpus_idx,
            )
            self.assertIn(str(manifest), pad_corpus_idx)
            self.assertGreater(pad_corpus, pad_stock)

            sin_small, sin_slots = MosaiqueMemory.estimate_module_memory(
                make_module("SinusoidalNoiseResynth", popups={"fftsize": 2, "tracks": 0}),
                "SinusoidalNoiseResynth", 2, 44100, 4, 4.0, 256, routed=False, budget=None, indexes=indexes,
            )
            sin_big, _ = MosaiqueMemory.estimate_module_memory(
                make_module("SinusoidalNoiseResynth", popups={"fftsize": 2, "tracks": 2}),
                "SinusoidalNoiseResynth", 2, 44100, 4, 4.0, 256, routed=False, budget=None, indexes=indexes,
            )
            self.assertIn("recording", sin_slots)
            self.assertGreater(sin_big, sin_small)

            bw_corpus, bw_slots = MosaiqueMemory.estimate_module_memory(
                make_module("BinWarper"), "BinWarper", 2, 44100, 4, 4.0, 256,
                routed=False, budget=None, indexes=indexes,
            )
            self.assertIn("snd", bw_slots)
            self.assertGreater(bw_corpus, 0)

            bw_routed_long, _ = MosaiqueMemory.estimate_module_memory(
                make_module("BinWarper", with_manifest=False, extra_inputs={"snd": {"path": str(wav_a), "mode": 0}}),
                "BinWarper", 2, 44100, 4, 10.0, 256, routed=True, budget=None, indexes=indexes,
            )
            bw_routed_short, _ = MosaiqueMemory.estimate_module_memory(
                make_module("BinWarper", with_manifest=False, extra_inputs={"snd": {"path": str(wav_a), "mode": 0}}),
                "BinWarper", 2, 44100, 4, 1.0, 256, routed=True, budget=None, indexes=indexes,
            )
            self.assertGreater(bw_routed_long, bw_routed_short)

            sd_short, _ = MosaiqueMemory.estimate_module_memory(
                make_module("SpectralDelay", sliders={"maxd": [1.0, 0]}),
                "SpectralDelay", 2, 44100, 4, 4.0, 256, routed=False, budget=None, indexes=indexes,
            )
            sd_long, _ = MosaiqueMemory.estimate_module_memory(
                make_module("SpectralDelay", sliders={"maxd": [10.0, 0]}),
                "SpectralDelay", 2, 44100, 4, 4.0, 256, routed=False, budget=None, indexes=indexes,
            )
            self.assertGreater(sd_long, sd_short)

            ws_bytes, ws_slots = MosaiqueMemory.estimate_module_memory(
                make_module("WaveScanSynth"), "WaveScanSynth", 2, 44100, 4, 4.0, 256,
                routed=False, budget=None, indexes=indexes,
            )
            self.assertGreater(ws_bytes, MosaiqueMemory.PACK_SCRATCH)
            self.assertIn("table", ws_slots)

            _, cs_slots = MosaiqueMemory.estimate_module_memory(
                make_module("CrossSynth", popups={"corpusinput": 2}),
                "CrossSynth", 2, 44100, 4, 4.0, 256, routed=False, budget=None, indexes=indexes,
            )
            self.assertTrue({"snd1", "snd2", "manifest"} <= cs_slots)

    def test_format_memory_breakdown_describes_allocations_and_suggestions(self):
        with tempfile.TemporaryDirectory(prefix="cec_mbreak_") as tmp:
            manifest, _, _ = _make_corpus_fixture(Path(tmp))
            snap = {
                "modules": [
                    {
                        "id": "a",
                        "builtin": True,
                        "module_path": "Resources/modules/Mosaique/MosaiqueSpectralDelay.c5",
                        "settings": {
                            "userInputs": {"manifest": {"path": str(manifest)}},
                            "userSliders": {"maxd": [20.0, 0]},
                            "userTogglePopups": {"fftsize": 8, "overlaps": 4},
                        },
                    },
                ],
                "connections": [],
                "output": {"totalTime": 4.0, "bufferSize": 256},
            }
            text = MosaiqueMemory.format_memory_breakdown(snap, 2, 44100)
            self.assertIn("Estimated usage:", text)
            self.assertIn("MosaiqueSpectralDelay", text)
            self.assertIn("packed corpus audio bank", text)
            self.assertIn("FFT buffers", text)
            self.assertIn("Suggestions:", text)
            self.assertIn("RAM Budget", text)
            with patch.object(MosaiqueCorpus, "load_corpus", side_effect=AssertionError("Unexpected corpus load")):
                text = MosaiqueMemory.format_memory_breakdown(snap, 2, 44100, corpus_indexes={})
            self.assertIn("FFT buffers", text)


@unittest.skipUnless(DSP_AVAILABLE, "Requires CECILIA_DSP_TESTS=1 and pyo")
class MosaiqueComprehensiveDSPTests(unittest.TestCase):
    """End-to-end DSP tests for Mosaique sparse packing, XYZ corpus selection, pair modes, downstream routing, wavetable teardown, and RAM guards."""

    SR = 44100
    CHANNELS = 2
    FRAMES = int(0.8 * SR) + 17
    TOLERANCE = 2e-6

    def _render(self, snap, folder, label, *, mode="single", taps=None, stems=False, extra_env=None):
        out = str(folder / f"{label}_{mode}.wav")
        settings = RenderSettings(
            sr=self.SR, nchnls=self.CHANNELS, buffersize=256, num_threads=2,
            accel_mode=mode, global_fade=0.005, samp_size=3, crossfade=0.05,
        )
        job = RenderJob(label, label, out, snap, module_outputs=dict(taps or {}), export_stems=stems)
        if extra_env:
            with patch.dict(os.environ, extra_env):
                summary = OfflineRenderManager(settings).run_blocking([job])
        else:
            summary = OfflineRenderManager(settings).run_blocking([job])
        return summary, job, out

    def _assert_render_ok(self, snap, folder, label, *, mode="single", taps=None, stems=False):
        summary, job, out = self._render(snap, folder, label, mode=mode, taps=taps, stems=stems)
        self.assertEqual(summary.failed, 0, f"{label} ({mode}) failed: {job.error}")
        data = _read_wav_float64(out)
        self.assertIsNotNone(data)
        self.assertEqual(data.shape, (self.CHANNELS, self.FRAMES))
        self.assertTrue(np.isfinite(data).all())
        self.assertGreater(float(np.max(np.abs(data))), 1e-4, f"{label} ({mode}) was silent")
        return data, job

    def _dominant_freq(self, audio):
        seg = audio[0, int(0.15 * self.SR):int(0.65 * self.SR)]
        freqs = np.fft.rfftfreq(len(seg), 1 / self.SR)
        mag = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
        return float(freqs[int(np.argmax(mag))])

    def test_concat_sparse_packed_bank_plays_exact_slice_frequencies(self):
        from check_all_modules import snapshot

        with tempfile.TemporaryDirectory(prefix="cec_mconcat_sparse_") as tmp:
            folder = Path(tmp)
            manifest, _, _ = _make_sparse_packed_corpus(folder, sr=self.SR)
            self.assertTrue(MosaiqueGranular.concat_banks(MosaiqueCorpus.load_corpus(manifest)))

            def concat_snap(x_val):
                snap = snapshot(MOSAIQUE_MODULES / "MosaiqueConcat.c5", None)
                snap["output"].update(totalTime=self.FRAMES / self.SR, nchnls=self.CHANNELS)
                cfg = snap["modules"][0]["settings"]
                cfg["userInputs"]["manifest"]["path"] = str(manifest)
                cfg["userSliders"].update(x=[x_val, 0], density=[18.0, 0], length=[0.18, 0], pitch=[1.0, 0])
                return snap

            low_s, _ = self._assert_render_ok(concat_snap(-0.9), folder, "concat_low", mode="single")
            low_c, _ = self._assert_render_ok(concat_snap(-0.9), folder, "concat_low", mode="chunks")
            self.assertLessEqual(float(np.max(np.abs(low_s - low_c))), self.TOLERANCE)

            high_s, _ = self._assert_render_ok(concat_snap(0.9), folder, "concat_high", mode="single")
            self.assertAlmostEqual(self._dominant_freq(low_s), 220.0, delta=25.0)
            self.assertAlmostEqual(self._dominant_freq(high_s), 660.0, delta=35.0)

    def test_synthesis_corpus_variants_respond_to_xyz_and_match_chunks(self):
        from check_all_modules import snapshot

        with tempfile.TemporaryDirectory(prefix="cec_msynth_xyz_") as tmp:
            folder = Path(tmp)
            manifest, _, _ = _make_corpus_fixture(folder, sr=self.SR, frames_per_slice=16384)

            # 1. MosaiqueSinusoidalNoiseResynth: x=-0.9 resynthesizes 220 Hz, x=+0.9 resynthesizes 660 Hz
            def resynth_snap(x_val):
                snap = snapshot(MOSAIQUE_MODULES / "MosaiqueSinusoidalNoiseResynth.c5", None)
                snap["output"].update(totalTime=self.FRAMES / self.SR, nchnls=self.CHANNELS)
                cfg = snap["modules"][0]["settings"]
                cfg["userInputs"]["manifest"]["path"] = str(manifest)
                cfg["userSliders"]["x"] = [x_val, 0]
                return snap

            rs_low_s, _ = self._assert_render_ok(resynth_snap(-0.9), folder, "resynth_low", mode="single")
            rs_low_c, _ = self._assert_render_ok(resynth_snap(-0.9), folder, "resynth_low", mode="chunks")
            self.assertLessEqual(float(np.max(np.abs(rs_low_s - rs_low_c))), self.TOLERANCE)
            rs_high, _ = self._assert_render_ok(resynth_snap(0.9), folder, "resynth_high", mode="single")
            self.assertAlmostEqual(self._dominant_freq(rs_low_s), 220.0, delta=25.0)
            self.assertAlmostEqual(self._dominant_freq(rs_high), 660.0, delta=35.0)

            # 2. MosaiqueWaveScanSynth: different corpus slices at x=-0.9 vs x=+0.9 produce distinct waveforms + chunk parity
            def wscan_snap(x_val):
                snap = snapshot(MOSAIQUE_MODULES / "MosaiqueWaveScanSynth.c5", None)
                snap["output"].update(totalTime=self.FRAMES / self.SR, nchnls=self.CHANNELS)
                cfg = snap["modules"][0]["settings"]
                cfg["userInputs"]["manifest"]["path"] = str(manifest)
                cfg["userSliders"]["x"] = [x_val, 0]
                return snap

            ws_low_s, _ = self._assert_render_ok(wscan_snap(-0.9), folder, "wscan_low", mode="single")
            ws_low_c, _ = self._assert_render_ok(wscan_snap(-0.9), folder, "wscan_low", mode="chunks")
            self.assertLessEqual(float(np.max(np.abs(ws_low_s - ws_low_c))), self.TOLERANCE)
            ws_high, _ = self._assert_render_ok(wscan_snap(0.9), folder, "wscan_high", mode="single")
            self.assertGreater(float(np.linalg.norm(ws_low_s - ws_high)), 0.1 * float(np.linalg.norm(ws_low_s)))

            # 3. MosaiqueSpectralPad (default Corpus Slice timbres): distinct corpus slices + chunk parity
            def spad_snap(x_val):
                snap = snapshot(MOSAIQUE_MODULES / "MosaiqueSpectralPad.c5", None)
                snap["output"].update(totalTime=self.FRAMES / self.SR, nchnls=self.CHANNELS)
                cfg = snap["modules"][0]["settings"]
                cfg["userInputs"]["manifest"]["path"] = str(manifest)
                cfg["userSliders"]["x"] = [x_val, 0]
                return snap

            sp_low_s, _ = self._assert_render_ok(spad_snap(-0.9), folder, "spad_low", mode="single")
            sp_low_c, _ = self._assert_render_ok(spad_snap(-0.9), folder, "spad_low", mode="chunks")
            self.assertLessEqual(float(np.max(np.abs(sp_low_s - sp_low_c))), self.TOLERANCE)
            sp_high, _ = self._assert_render_ok(spad_snap(0.9), folder, "spad_high", mode="single")
            self.assertGreater(float(np.linalg.norm(sp_low_s - sp_high)), 0.05 * float(np.linalg.norm(sp_low_s)))

    def test_spectral_pair_all_corpusinput_modes_and_required_manifest_guard(self):
        from check_all_modules import snapshot

        with tempfile.TemporaryDirectory(prefix="cec_mpair_guard_") as tmp:
            folder = Path(tmp)
            manifest, _, _ = _make_corpus_fixture(folder, sr=self.SR, frames_per_slice=16384)
            t = np.arange(self.SR, dtype=np.float64) / self.SR
            ext_wav = folder / "external.wav"
            _write_wav_float32(np.tile(0.3 * np.sin(2 * np.pi * 440 * t), (2, 1)), str(ext_wav), self.SR)

            # All three corpusinput modes on MosaiqueCrossSynth (0=First, 1=Second, 2=Both, plus default=Both)
            for mode_idx, label in ((0, "first"), (1, "second"), (2, "both"), (None, "default_both")):
                with self.subTest(corpusinput=label):
                    snap = snapshot(MOSAIQUE_MODULES / "MosaiqueCrossSynth.c5", ext_wav if mode_idx in (0, 1) else None)
                    snap["output"].update(totalTime=self.FRAMES / self.SR, nchnls=self.CHANNELS)
                    cfg = snap["modules"][0]["settings"]
                    cfg["userInputs"]["manifest"]["path"] = str(manifest)
                    if mode_idx is not None:
                        cfg["userTogglePopups"]["corpusinput"] = mode_idx
                    s_out, _ = self._assert_render_ok(snap, folder, f"xsynth_{label}", mode="single")
                    c_out, _ = self._assert_render_ok(snap, folder, f"xsynth_{label}", mode="chunks")
                    self.assertLessEqual(float(np.max(np.abs(s_out - c_out))), self.TOLERANCE)

            # Pure corpus modules reject missing manifest cleanly
            for mod_name in ("MosaiqueTranspose.c5", "MosaiqueWaveScanSynth.c5", "MosaiqueSinusoidalNoiseResynth.c5"):
                with self.subTest(missing_manifest=mod_name):
                    snap = snapshot(MOSAIQUE_MODULES / mod_name, None)
                    snap["output"].update(totalTime=self.FRAMES / self.SR, nchnls=self.CHANNELS)
                    summary, job, _ = self._render(snap, folder, f"missing_{Path(mod_name).stem}", mode="single")
                    self.assertEqual(summary.failed, 1)
                    self.assertIn("Corpus JSON", job.error or "")

    def test_wavetable_variants_deduped_corpus_taps_and_branches(self):
        from check_all_modules import snapshot

        with tempfile.TemporaryDirectory(prefix="cec_mwt_teardown_") as tmp:
            folder = Path(tmp)
            manifest, wav_a, _ = _make_corpus_fixture(folder, sr=self.SR, frames_per_slice=8192)
            doc = json.loads(manifest.read_text(encoding="utf-8"))
            # Add duplicate-range slice to exercise corpus_cycles deduplication in live/offline DSP
            doc["Corpus3D"]["data"]["1 3"] = [0.0, 1.0, 0.0]
            doc["CorpusInfos"]["data"]["1 3"] = doc["CorpusInfos"]["data"]["1 1"][:]
            doc["CorpusPath"]["data"]["1 3"] = str(wav_a)
            manifest.write_text(json.dumps(doc), encoding="utf-8")

            for name in ("MosaiqueWavetableMorph", "MosaiqueUltimateWavetable"):
                with self.subTest(module=name):
                    snap = snapshot(MOSAIQUE_MODULES / f"{name}.c5", None)
                    snap["output"].update(totalTime=self.FRAMES / self.SR, nchnls=self.CHANNELS)
                    snap["modules"][0]["settings"]["userInputs"]["manifest"]["path"] = str(manifest)

                    tap_s = str(folder / f"{name}_tap_s.wav")
                    tap_c = str(folder / f"{name}_tap_c.wav")
                    s_out, _ = self._assert_render_ok(snap, folder, name, mode="single", taps={"a": tap_s})
                    c_out, _ = self._assert_render_ok(snap, folder, name, mode="chunks", taps={"a": tap_c})
                    self.assertLessEqual(float(np.max(np.abs(s_out - c_out))), self.TOLERANCE)
                    self.assertLessEqual(float(np.max(np.abs(_read_wav_float64(tap_s) - _read_wav_float64(tap_c)))), self.TOLERANCE)

                    # Two disjoint branches: serial single-pass vs parallel branches + stems
                    branch = copy.deepcopy(snap)
                    branch["modules"].append(dict(copy.deepcopy(branch["modules"][0]), id="b"))
                    branch["source_ids"].append("b")
                    branch["output_connections"].append("b")
                    branch["positions"]["b"] = [0, 100]
                    sb_out, _ = self._assert_render_ok(branch, folder, f"{name}_sb", mode="single")
                    pb_out, pb_job = self._assert_render_ok(branch, folder, f"{name}_pb", mode="branches", stems=True)
                    self.assertEqual(len(pb_job.stem_paths), 2)
                    self.assertLessEqual(float(np.max(np.abs(sb_out - pb_out))), self.TOLERANCE)

    def test_offline_and_live_corpus_memory_budget_enforcement(self):
        from check_all_modules import snapshot

        with tempfile.TemporaryDirectory(prefix="cec_mbudget_") as tmp:
            folder = Path(tmp)
            manifest, _, _ = _make_corpus_fixture(folder, sr=self.SR, frames_per_slice=8192)
            snap = snapshot(MOSAIQUE_MODULES / "MosaiqueTranspose.c5", None)
            snap["output"].update(totalTime=self.FRAMES / self.SR, nchnls=self.CHANNELS)
            snap["modules"][0]["settings"]["userInputs"]["manifest"]["path"] = str(manifest)

            # 1a. Coordinator catches MemoryError from corpus index check before spawning workers
            with patch("Resources.RenderMemory.render_memory_budget", return_value=1024):
                summary_coord, job_coord, _ = self._render(snap, folder, "coord_over_budget", mode="single")
            self.assertEqual(summary_coord.failed, 1)
            self.assertIn("budget", (job_coord.error or "").lower())

            # 1b. Real worker _check_corpus_memory rejects two 65536-FFT 16x-overlap 20s SpectralDelays under 256 MiB
            huge = snapshot(MOSAIQUE_MODULES / "MosaiqueSpectralDelay.c5", None)
            huge["output"].update(totalTime=self.FRAMES / self.SR, nchnls=self.CHANNELS)
            huge_cfg = huge["modules"][0]["settings"]
            huge_cfg["userInputs"]["manifest"]["path"] = str(manifest)
            huge_cfg["userTogglePopups"].update(fftsize=8, overlaps=4)
            huge_cfg["userSliders"]["maxd"] = [20.0, 0]
            huge["modules"].append(dict(copy.deepcopy(huge["modules"][0]), id="b"))
            huge["source_ids"].append("b")
            huge["output_connections"].append("b")
            huge["positions"]["b"] = [0, 100]
            summary, job, _ = self._render(
                huge, folder, "worker_over_budget", mode="single",
                extra_env={"CECILIA_RAM_BUDGET_MB": "256"},
            )
            self.assertEqual(summary.failed, 1)
            self.assertTrue(
                "memory" in (job.error or "").lower() or "budget" in (job.error or "").lower(),
                f"Expected memory/budget error, got: {job.error!r}",
            )
            self.assertNotIn("Traceback (most recent call last)", job.error or "")
            self.assertIsNone(job.error_details)
            self.assertIn("Estimated usage:", job.error or "")
            self.assertIn("MosaiqueSpectralDelay", job.error or "")
            self.assertIn("Suggestions:", job.error or "")

            # 2. Live render populates _live_corpus_memory and real @guard_fft_resize blocks over-budget resize
            # Run live_render in a subprocess so headless CeciliaLib/CeciliaVar globals are not mutated in-process.
            import subprocess

            live_script = (
                "import os, sys, json\n"
                "from pathlib import Path\n"
                "os.environ['HOME'] = '/tmp'\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                f"sys.path.insert(0, {str(ROOT / 'tests')!r})\n"
                "from check_spectral_audio import live_render\n"
                "from Resources import CeciliaLib\n"
                f"snap = json.loads({json.dumps(snap)!r})\n"
                f"folder = Path({str(folder)!r})\n"
                "shown = []\n"
                "def check(shell, chain, index):\n"
                "    if index == 2:\n"
                "        module = shell.runtimeModules[0]\n"
                "        assert shell._live_corpus_memory is not None\n"
                "        shell._live_corpus_memory = (1024, shell._live_corpus_memory[1], shell._live_corpus_memory[2])\n"
                "        orig_size = int(module.fin.size)\n"
                "        orig_dialog = CeciliaLib.showErrorDialog\n"
                "        CeciliaLib.showErrorDialog = lambda title, msg: shown.append((title, msg))\n"
                "        try:\n"
                "            module.fftsize(10, '65536')\n"
                "        finally:\n"
                "            CeciliaLib.showErrorDialog = orig_dialog\n"
                "        assert int(module.fin.size) == orig_size\n"
                f"live_render(snap, folder, 'live_fft_guard', channels={self.CHANNELS}, before_buffer=check)\n"
                "assert len(shown) == 1 and shown[0][0] == 'Playback RAM budget', shown\n"
            )
            proc = subprocess.run([sys.executable, "-B", "-c", live_script], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_real_built_corpus_causally_drives_all_20_mosaique_modules(self):
        """Build a real corpus with MosaiqueAnalysis.build_corpus and verify all 20 modules genuinely use it with zero audio files loaded."""
        from Resources import MosaiqueAnalysis
        from check_all_modules import snapshot

        with tempfile.TemporaryDirectory(prefix="cec_m20_proof_") as tmp:
            folder = Path(tmp)
            n = int(0.5 * self.SR)
            t = np.arange(n, dtype=np.float64) / self.SR
            specs = [
                ("a_low.wav", 0.4 * np.sin(2 * np.pi * 220 * t)),
                ("b_mid.wav", 0.3 * np.sin(2 * np.pi * 880 * t) + 0.15 * np.sin(2 * np.pi * 1760 * t)),
                ("c_high.wav", 0.25 * np.sin(2 * np.pi * 3520 * t) + 0.15 * np.sin(2 * np.pi * 5280 * t)),
            ]
            tonal_dir, silent_dir = folder / "tonal_src", folder / "silent_src"
            tonal_dir.mkdir()
            silent_dir.mkdir()
            for name, mono in specs:
                with AudioWriter(tonal_dir / name, self.SR, 2, n) as w:
                    w.write(np.column_stack((mono, mono)))
                with AudioWriter(silent_dir / name, self.SR, 2, n) as w:
                    w.write(np.zeros((n, 2)))

            manifest = folder / "real_corpus.json"
            silent_manifest = folder / "silent_corpus.json"
            MosaiqueAnalysis.build_corpus([tonal_dir], manifest)
            MosaiqueAnalysis.build_corpus([silent_dir], silent_manifest)
            corpus = MosaiqueCorpus.load_corpus(manifest)
            pts = [(s, np.array(s.xyz)) for s in corpus.slices]
            slice_a, slice_b, _ = max(
                ((a, b, float(np.linalg.norm(pa - pb))) for i, (a, pa) in enumerate(pts) for b, pb in pts[i + 1:]),
                key=lambda item: item[2],
            )

            modules = sorted(MOSAIQUE_MODULES.glob("*.c5"))
            self.assertEqual(len(modules), 20)
            for mod in modules:
                with self.subTest(module=mod.stem):
                    def make_snap(man_path, xyz):
                        snap = snapshot(mod, None)
                        snap["output"].update(totalTime=self.FRAMES / self.SR, nchnls=self.CHANNELS)
                        cfg = snap["modules"][0]["settings"]
                        cfg["userInputs"]["manifest"]["path"] = str(man_path)
                        cfg["userSliders"]["x"] = [float(xyz[0]), 0]
                        cfg["userSliders"]["y"] = [float(xyz[1]), 0]
                        cfg["userSliders"]["z"] = [float(xyz[2]), 0]
                        return snap

                    a_out, _ = self._assert_render_ok(make_snap(manifest, slice_a.xyz), folder, f"{mod.stem}_a")
                    b_out, _ = self._assert_render_ok(make_snap(manifest, slice_b.xyz), folder, f"{mod.stem}_b")
                    s_sum, s_job, s_path = self._render(make_snap(silent_manifest, slice_a.xyz), folder, f"{mod.stem}_s")
                    self.assertEqual(s_sum.failed, 0, f"{mod.stem} silent corpus failed: {s_job.error}")
                    s_out = _read_wav_float64(s_path)

                    # 1. Silent corpus must yield silence (proving audio comes from the corpus, not a fallback oscillator)
                    self.assertLess(float(np.max(np.abs(s_out))), 1e-6, f"{mod.stem} was audible on silent corpus!")
                    # 2. Moving XYZ from Slice A to Slice B must materially alter the rendered output
                    rel_diff = float(np.linalg.norm(a_out - b_out)) / float(np.linalg.norm(a_out))
                    self.assertGreater(rel_diff, 0.25, f"{mod.stem} did not respond to XYZ corpus coordinates")

    def test_streaming_corpus_wavetable_page_gains_and_batch_index_reuse(self):
        from check_all_modules import snapshot

        with tempfile.TemporaryDirectory(prefix="cec_wt_pages_") as tmp:
            folder = Path(tmp)
            page_rows = Wavetable.CORPUS_PAGE_ROWS
            cycle_len = 2048
            phase = 2 * np.pi * np.arange(cycle_len) / cycle_len
            quiet = 0.15 * np.sin(phase)
            loud = 0.60 * np.sin(phase)
            filler = np.zeros(64)
            parts = [quiet] + [filler] * (page_rows - 1) + [loud]
            bank_audio = np.concatenate(parts).astype(np.float32)
            bank_path = folder / "pages.wav"
            with AudioWriter(bank_path, self.SR, 1, len(bank_audio)) as writer:
                writer.write(bank_audio[:, None])

            points = {}
            infos = {}
            offset = 0
            for idx, seg in enumerate(parts, 1):
                key = f"1 {idx}"
                if idx == 1:
                    points[key] = [-1.0, 0.0, 0.0]
                elif idx == len(parts):
                    points[key] = [1.0, 0.0, 0.0]
                else:
                    points[key] = [0.0, 1.0, 0.0]
                infos[key] = [1, self.SR, len(seg) * 1000.0 / self.SR, offset, offset + len(seg) - 1, 1]
                offset += len(seg)

            manifest = folder / "pages.json"
            manifest.write_text(json.dumps({
                "Corpus3D": {"data": points},
                "CorpusInfos": {"data": infos},
                "CeciliaAudioBanks": {"1": "pages.wav"},
            }), encoding="utf-8")

            def wt_snap(x_val, corpus_path=manifest):
                snap = snapshot(MOSAIQUE_MODULES / "MosaiqueWavetableMorph.c5", None)
                snap["output"].update(totalTime=self.FRAMES / self.SR, nchnls=self.CHANNELS)
                cfg = snap["modules"][0]["settings"]
                cfg["userInputs"]["manifest"]["path"] = str(corpus_path)
                cfg["userSliders"].update(x=[x_val, 0], y=[0.0, 0], z=[0.0, 0],
                                          frequency=[220.0, 0], position=[0.0, 0], scandepth=[0.0, 0])
                return snap

            out_quiet = str(folder / "wt_quiet.wav")
            out_loud = str(folder / "wt_loud.wav")
            second = folder / "second.json"
            second.write_bytes(manifest.read_bytes())
            jobs = [
                RenderJob("quiet", "quiet", out_quiet, wt_snap(-1.0)),
                RenderJob("loud", "loud", out_loud, wt_snap(1.0)),
                RenderJob("other", "other", str(folder / "other.wav"), wt_snap(1.0, second)),
                RenderJob("back", "back", str(folder / "back.wav"), wt_snap(1.0)),
            ]
            settings = RenderSettings(
                sr=self.SR, nchnls=self.CHANNELS, buffersize=256, num_threads=2,
                accel_mode="single", global_fade=0.005, samp_size=3, crossfade=0.05,
            )
            orig_load = MosaiqueCorpus.load_corpus
            load_calls = []

            def spy_load(path, *args, **kwargs):
                load_calls.append(str(path))
                return orig_load(path, *args, **kwargs)

            with patch.object(MosaiqueCorpus, "load_corpus", side_effect=spy_load):
                summary = OfflineRenderManager(settings).run_blocking(jobs)
            self.assertEqual(summary.failed, 0, [j.error for j in jobs])
            # Reuse the same index on consecutive jobs and evict it for an unrelated corpus.
            self.assertEqual(load_calls, [str(manifest), str(second), str(manifest)])

            q_audio = _read_wav_float64(out_quiet)
            l_audio = _read_wav_float64(out_loud)
            q_rms = float(np.sqrt(np.mean(q_audio[:, int(0.1 * self.SR):-int(0.1 * self.SR)] ** 2)))
            l_rms = float(np.sqrt(np.mean(l_audio[:, int(0.1 * self.SR):-int(0.1 * self.SR)] ** 2)))
            self.assertGreater(q_rms, 1e-3)
            # Page 1 (0.60) must remain 4x louder than Page 0 (0.15) across independent per-page banks.
            self.assertAlmostEqual(l_rms / q_rms, 4.0, delta=0.15)

    def test_corpus_wavetable_bank_parallel_matches_sequential_bit_for_bit(self):
        import subprocess
        from Resources.AudioFileIO import AudioWriter

        sr = 44100
        rng = np.random.default_rng(11)
        with tempfile.TemporaryDirectory(prefix="cec_wt_par_") as tmp:
            path = Path(tmp) / "cycles.wav"
            sig = (0.3 * np.sin(2 * np.pi * 220.0 * np.arange(sr * 6) / sr)
                   + 0.08 * rng.standard_normal(sr * 6)).astype(np.float32)
            with AudioWriter(path, sr, 1, len(sig), 0, 3) as writer:
                writer.write(sig[:, None])

            code = (
                "import gc\n"
                "import os\n"
                "from types import SimpleNamespace\n"
                "from unittest.mock import patch\n"
                "import numpy as np\n"
                "from Resources import MosaiqueCorpus, Wavetable, audio\n"
                f"sr = {sr}\n"
                f"path = {str(path)!r}\n"
                "slices = [MosaiqueCorpus.Slice(1, i + 1, path, i * 2048, 2048, sr, 1, (0.0, 0.0, 0.0)) for i in range(80)]\n"
                "corpus = SimpleNamespace(slices=slices)\n"
                "mod = SimpleNamespace(sr=sr, reportPreparation=lambda *a, **k: None, live_slices=lambda c: None)\n"
                "srv = audio.Server(sr=sr, nchnls=2, audio='offline').boot()\n"
                "try:\n"
                "    with patch.object(os, 'cpu_count', return_value=1):\n"
                "        seq = Wavetable.CorpusWavetableBank(mod, corpus, 2048)\n"
                "    with patch.object(os, 'cpu_count', return_value=4):\n"
                "        par = Wavetable.CorpusWavetableBank(mod, corpus, 2048)\n"
                "    assert par.page_peaks == seq.page_peaks\n"
                "    assert par.page_gains == seq.page_gains\n"
                "    assert len(par.pages) == len(seq.pages)\n"
                "    for p1, p2 in zip(par.pages, seq.pages):\n"
                "        for (c1, t1), (c2, t2) in zip(p1.tables, p2.tables):\n"
                "            assert c1 == c2\n"
                "            a1 = np.asarray(t1._base_objs[0].getTableStream())\n"
                "            a2 = np.asarray(t2._base_objs[0].getTableStream())\n"
                "            assert a1.tobytes() == a2.tobytes()\n"
                "    del a1, a2, t1, t2, p1, p2, seq, par\n"
                "finally:\n"
                "    gc.collect()\n"
                "    srv.shutdown()\n"
            )
            env = dict(os.environ, CECILIA_OFFLINE_WORKER="1", PYO_GUI_WX="0")
            proc = subprocess.run([sys.executable, "-B", "-c", code], cwd=str(ROOT), env=env,
                                  capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")

    def test_corpus_bank_and_concat_parallel_decode_matches_sequential_bit_for_bit(self):
        import subprocess
        from Resources.AudioFileIO import AudioWriter

        sr = 44100
        rng = np.random.default_rng(23)
        with tempfile.TemporaryDirectory(prefix="cec_bank_par_") as tmp:
            paths = []
            for idx in range(4):
                p = Path(tmp) / f"f{idx}.wav"
                sig = (0.3 * np.sin(2 * np.pi * (160 + idx * 55) * np.arange(sr) / sr)
                       + 0.05 * rng.standard_normal(sr)).astype(np.float32)
                stereo = np.column_stack((sig, sig * 0.5))
                with AudioWriter(p, sr, 2, len(sig), 0, 3) as writer:
                    writer.write(stereo)
                paths.append(str(p))

            code = (
                "import gc\n"
                "import os\n"
                "from unittest.mock import patch\n"
                "import numpy as np\n"
                "from Resources import MosaiqueCorpus, MosaiqueGranular, audio\n"
                "from Resources.AudioFileIO import AudioReader\n"
                f"sr = {sr}\n"
                f"paths = {paths!r}\n"
                "info_map = {}\n"
                "slices = []\n"
                "for idx, p in enumerate(paths, 1):\n"
                "    with AudioReader(p) as r: info_map[p] = r.info\n"
                "    for k in range(3):\n"
                "        slices.append(MosaiqueCorpus.Slice(idx, k + 1, p, k * 8000, 8000, sr, 2, (0.0, 0.0, 0.0)))\n"
                "corpus = MosaiqueCorpus.Corpus(slices, info_map)\n"
                "bank = MosaiqueGranular.CorpusBank(corpus, channels=4)\n"
                "cbanks = MosaiqueGranular.concat_banks(corpus)\n"
                "srv = audio.Server(sr=sr, nchnls=4, audio='offline').boot()\n"
                "try:\n"
                "    with patch.object(os, 'cpu_count', return_value=1):\n"
                "        t_seq = bank.load_data_table(audio.DataTable)\n"
                "        c_seq = MosaiqueGranular.load_concat_tables(audio.DataTable, corpus, cbanks)\n"
                "    with patch.object(os, 'cpu_count', return_value=4):\n"
                "        t_par = bank.load_data_table(audio.DataTable)\n"
                "        c_par = MosaiqueGranular.load_concat_tables(audio.DataTable, corpus, cbanks)\n"
                "    for a, b in zip(t_seq._base_objs, t_par._base_objs):\n"
                "        assert np.asarray(a.getTableStream()).tobytes() == np.asarray(b.getTableStream()).tobytes()\n"
                "    for p in paths:\n"
                "        for a, b in zip(c_seq[p]._base_objs, c_par[p]._base_objs):\n"
                "            assert np.asarray(a.getTableStream()).tobytes() == np.asarray(b.getTableStream()).tobytes()\n"
                "    del a, b, t_seq, t_par, c_seq, c_par\n"
                "finally:\n"
                "    gc.collect()\n"
                "    srv.shutdown()\n"
            )
            env = dict(os.environ, CECILIA_OFFLINE_WORKER="1", PYO_GUI_WX="0")
            proc = subprocess.run([sys.executable, "-B", "-c", code], cwd=str(ROOT), env=env,
                                  capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")

    def test_load_corpus_parallel_header_probe_and_wavetable_ab_are_bit_exact(self):
        from Resources import Wavetable
        from Resources.AudioFileIO import AudioWriter

        sr = 44100
        rng = np.random.default_rng(31)
        with tempfile.TemporaryDirectory(prefix="cec_probe_wt_") as tmp:
            folder = Path(tmp)
            sig = (0.3 * np.sin(2 * np.pi * 220.0 * np.arange(sr // 2) / sr)
                   + 0.04 * rng.standard_normal(sr // 2)).astype(np.float32)
            points, infos, banks = {}, {}, {}
            for i in range(1, 70):
                fname = f"c{i:03d}.wav"
                with AudioWriter(folder / fname, sr, 1, len(sig), 0, 3) as writer:
                    writer.write(sig[:, None])
                banks[str(i)] = "./" + fname
                points[f"{i} 1"] = [float(i) / 70.0, 0.0, 0.0]
                infos[f"{i} 1"] = [1, sr, 500.0, 0, len(sig) - 1, i]
            manifest = folder / "corpus.json"
            manifest.write_text(json.dumps({
                "Corpus3D": {"cols": 3, "data": points},
                "CorpusInfos": {"cols": 6, "data": infos},
                "CeciliaAudioBanks": banks,
                "CeciliaCorpus": {"version": 1},
            }), encoding="utf-8")

            with patch.object(os, "cpu_count", return_value=1):
                c_seq = MosaiqueCorpus.load_corpus(manifest)
            with patch.object(os, "cpu_count", return_value=4):
                c_par = MosaiqueCorpus.load_corpus(manifest)
            self.assertEqual(c_seq.slices, c_par.slices)
            self.assertEqual(c_seq.audio_files, c_par.audio_files)

            # Verify Wavetable.load_wavetable parallel A+B + batched read_bank parity
            mod = SimpleNamespace(
                bank_value="Auto", framesizea_value="1024", framesizeb_value="1024",
                getFileinSource=lambda name: (str(folder / ("c001.wav" if name == "tablea" else "c002.wav")), 0.0),
                reportPreparation=lambda *a, **k: None,
            )
            with patch.object(os, "cpu_count", return_value=1):
                wt_seq = Wavetable.load_wavetable(mod)
            with patch.object(os, "cpu_count", return_value=4):
                wt_par = Wavetable.load_wavetable(mod)
            self.assertEqual(wt_seq.tobytes(), wt_par.tobytes())


if __name__ == "__main__":
    unittest.main()
