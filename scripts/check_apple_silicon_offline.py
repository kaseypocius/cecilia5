#!/usr/bin/env python3
"""Reproducible Apple Silicon (arm64) build & offline verification runner.

Targets Cecilia5 PR #8 (pinned commit) with Pyo PR #8 and PR #9 cherry-picked
on top of Pyo master, explicitly excluding Pyo PR #11 (study/sfplayer-results).
No Cecilia5 runtime/DSP files or system Python installations are modified.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]

# Pinned reviewed revisions
CECILIA5_PR8_SHA = "9d5b2762f9653265da621a0e2e28ebe45ae3812b"
PYO_REPO_URL = "https://github.com/kaseypocius/pyo.git"
PYO_BASE_SHA = "24bf433cfd35d7ac71d2388623e6664e9ba59bfa"
PYO_PR8_SHA = "08a8f3fb18e31395c5624ff2cde305e80e046161"
PYO_PR9_SHA = "fa427414124dbfbe046789cb073d32c542f3dac7"
EXCLUDED_PYO_PR11_SHA = "67c98c275452ed1c74cd0eb7b9dc539b9a553dd0"

REPORT_BEGIN = "=== APPLE_SILICON_REVIEW_REPORT_BEGIN ==="
REPORT_END = "=== APPLE_SILICON_REVIEW_REPORT_END ==="

SOURCE_HASH_FILES = (
    "Resources/audio.py",
    "Resources/OfflineRender.py",
    "Resources/AudioFileIO.py",
    "tests/test_master_plugins.py",
)

PYO_PYTEST_FILES = (
    "tests/pytests/test_phasevoc_bounds.py",
    "tests/pytests/test_sfplayer_pan_table_waveguide_bounds.py",
)

CECILIA_PR8_SUITES = (
    "tests.test_master_plugins",
)

CECILIA_OFFLINE_SUITES = (
    "tests.test_audio_file_io",
    "tests.test_offline_multichannel_input",
    "tests.test_offline_correctness",
    "tests.test_offline_replay_regressions",
    "tests.test_offline_peak_reporting",
)

CHANNEL_COUNTS = (36, 50, 64)

# Inline helper executed inside each precision environment so all unittest
# counts, skips, failures, and errors are recorded strictly as JSON.
UNITTEST_RUNNER_CODE = r"""
import json, sys, time, unittest

module_name = sys.argv[1]
out_path = sys.argv[2]

class RecordingResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = []

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed.append(test.id())

start = time.monotonic()
suite = unittest.defaultTestLoader.loadTestsFromName(module_name)
result = unittest.TextTestRunner(verbosity=2, resultclass=RecordingResult).run(suite)
elapsed = round(time.monotonic() - start, 3)

payload = {
    "module": module_name,
    "tests_run": result.testsRun,
    "passed": len(result.passed),
    "passed_ids": result.passed,
    "skipped": [[t.id(), reason] for t, reason in result.skipped],
    "failures": [[t.id(), detail] for t, detail in result.failures],
    "errors": [[t.id(), detail] for t, detail in result.errors],
    "elapsed_seconds": elapsed,
}
payload["ok"] = (
    result.testsRun > 0
    and result.wasSuccessful()
    and len(result.skipped) == 0
)
with open(out_path, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, indent=2)
sys.exit(0 if payload["ok"] else 1)
"""

# Inline helper to verify precision inside parent and worker-style child process.
PRECISION_PROBE_CODE = r"""
import json, os, platform, subprocess, sys
import pyo

expected = int(sys.argv[1])
pyo_src = os.path.realpath(sys.argv[2])
project_root = os.path.realpath(sys.argv[3])
is_child = len(sys.argv) > 4 and sys.argv[4] == "--child"

prec = pyo.getPrecision()
has_pyo64 = "pyo._pyo64" in sys.modules
ext_mod = sys.modules["pyo._pyo64" if expected == 64 else "pyo._pyo"]
ext_path = os.path.realpath(ext_mod.__file__)

info = {
    "machine": platform.machine(),
    "precision": prec,
    "expected_precision": expected,
    "has_pyo64": has_pyo64,
    "pyo_version": pyo.getVersion(),
    "ext_module": ext_mod.__name__,
    "ext_path": ext_path,
    "ext_inside_pyo_src": ext_path.startswith(pyo_src + os.sep),
}

if not is_child:
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["CECILIA_OFFLINE_WORKER"] = "1"
    env["PYO_GUI_WX"] = "0"
    existing_pp = env.get("PYTHONPATH", "")
    # Exact composition used by _SubprocessWorkerHandle._build_cmd()
    env["PYTHONPATH"] = project_root + (os.pathsep + existing_pp if existing_pp else "")
    proc = subprocess.run(
        [sys.executable, "-c", sys.argv[5], str(expected), pyo_src, project_root, "--child"],
        cwd=project_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Worker-style precision probe failed: {proc.stdout}\n{proc.stderr}")
    info["worker_probe"] = json.loads(proc.stdout.strip().splitlines()[-1])

print(json.dumps(info))
"""

# Inline helper executed inside each precision environment to test 36/50/64ch
# routing, Distortion, stateful feedback delay, UltimateGrainer expansion,
# and direct pyo PR #9 SfPlayer multichannel playback.
MULTICHANNEL_ROUTING_CODE = r"""
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time

import numpy as np
import pyo

from Resources.AudioFileIO import AudioReader
from Resources.OfflineRender import (
    OfflineRenderManager,
    RenderJob,
    RenderSettings,
    _write_wav_float32,
    amp_to_db,
    apply_sound_to_snapshot,
)

root = Path(sys.argv[1]).resolve()
expected_precision = int(sys.argv[2])
channel_counts = [int(x) for x in sys.argv[3].split(",")]
out_path = Path(sys.argv[4])

assert pyo.getPrecision() == expected_precision, (
    f"Expected pyo precision {expected_precision}, got {pyo.getPrecision()}"
)


def make_passthrough_snapshot(mod_path, wav_path, nchnls, total_time):
    snap = {
        "source_id": "m1",
        "source_ids": ["m1"],
        "connections": [],
        "output_connections": ["m1"],
        "positions": {"m1": [40, 40]},
        "muted_ids": [],
        "selected_id": "m1",
        "view": "graph",
        "modules": [
            {
                "id": "m1",
                "module_path": str(mod_path),
                "builtin": False,
                "preset": "init",
                "settings": {
                    "userInputs": {
                        "snd": {"type": "csampler", "mode": 0, "loopMode": 0}
                    },
                    "userSliders": {},
                    "userTogglePopups": {},
                    "userGraph": {},
                },
            }
        ],
        "output": {
            "totalTime": total_time,
            "nchnls": nchnls,
            "gainSlider": 0.0,
            "audioFileType": "wav",
            "sampSize": 3,
            "output_path": "",
            "startOffset": 0.0,
            "plugins": {},
            "userGraph": {},
        },
    }
    return apply_sound_to_snapshot(snap, str(wav_path))


def make_builtin_snapshot(mod_rel, input_name, wav_path, in_chnls, out_chnls, total_time, start_offset=0.0):
    return {
        "source_id": "m1",
        "source_ids": ["m1"],
        "connections": [],
        "output_connections": ["m1"],
        "positions": {"m1": [40, 40]},
        "muted_ids": [],
        "selected_id": "m1",
        "view": "graph",
        "modules": [
            {
                "id": "m1",
                "module_path": str(root / mod_rel),
                "builtin": True,
                "preset": "init",
                "settings": {
                    "userInputs": {
                        input_name: {
                            "path": str(wav_path),
                            "off" + input_name: 0,
                            "nchnls" + input_name: in_chnls,
                        }
                    },
                    "userSliders": {},
                    "userTogglePopups": {},
                    "userGraph": {},
                },
            }
        ],
        "output": {
            "totalTime": total_time,
            "nchnls": out_chnls,
            "gainSlider": 0.0,
            "audioFileType": "wav",
            "sampSize": 3,
            "output_path": "",
            "startOffset": start_offset,
            "plugins": {},
            "userGraph": {},
        },
    }


def read_frames(path):
    with AudioReader(str(path)) as reader:
        data = reader.read(reader.info.frames)
        return data, reader.info


def detect_peak_freqs(arr_fc, sr):
    # arr_fc shape: (frames, channels)
    window = np.hanning(arr_fc.shape[0])[:, None]
    spec = np.abs(np.fft.rfft(arr_fc * window, axis=0))
    freqs = np.fft.rfftfreq(arr_fc.shape[0], d=1.0 / sr)
    peak_bins = np.argmax(spec[1:, :], axis=0) + 1
    return freqs[peak_bins]


def sha256_and_peaks(path, expected_frames, expected_channels):
    digest = hashlib.sha256()
    with AudioReader(str(path)) as reader:
        assert (reader.info.frames, reader.info.channels) == (expected_frames, expected_channels), (
            f"Unexpected shape in {path}: {(reader.info.frames, reader.info.channels)}"
        )
        peaks = np.zeros(expected_channels, dtype=np.float64)
        for block in reader.blocks(reuse_buffer=True):
            assert np.isfinite(block).all(), f"Non-finite samples in {path}"
            peaks = np.maximum(peaks, np.max(np.abs(block), axis=0))
            digest.update(block.tobytes())
    return digest.hexdigest(), peaks


def run_sfplayer_probe(wav_path, nchnls, sr, out_wav):
    srv = pyo.Server(sr=sr, nchnls=nchnls, buffersize=256, duplex=0, audio="offline")
    srv.boot()
    srv.verbosity = 0
    try:
        player = pyo.SfPlayer(str(wav_path), speed=1.0, loop=False).out()
        srv.recordOptions(dur=0.25, filename=str(out_wav), fileformat=0, sampletype=3)
        srv.start()
    finally:
        if srv.getIsBooted():
            srv.shutdown()
    arr, info = read_frames(out_wav)
    return arr, info


report = {
    "precision": pyo.getPrecision(),
    "channel_counts": channel_counts,
    "results": {},
    "ok": True,
}

with tempfile.TemporaryDirectory(prefix="cecilia-arm64-routing-") as tmp:
    folder = Path(tmp)
    sr = 48000
    frames = 48017
    dur = frames / sr
    t = np.arange(frames, dtype=np.float64) / sr

    # Shared stereo fixture for UltimateGrainer 2 -> N expansion
    stereo_frames = int(0.5 * sr)
    ts = np.arange(stereo_frames, dtype=np.float64) / sr
    stereo_wav = folder / "stereo_input.wav"
    stereo_arr = np.vstack([
        0.5 * np.sin(2.0 * np.pi * 300.0 * ts),
        0.5 * np.sin(2.0 * np.pi * 500.0 * ts),
    ])
    _write_wav_float32(stereo_arr, str(stereo_wav), sr)

    passthrough_mod = folder / "passthrough.c5"
    passthrough_mod.write_text(
        "class Module(BaseModule):\n"
        "    def __init__(self):\n"
        "        BaseModule.__init__(self)\n"
        "        self.snd = self.addSampler('snd')\n"
        "        self.out = self.snd\n"
        "Interface = [csampler(name='snd')]\n",
        encoding="utf-8",
    )

    for nchnls in channel_counts:
        ch_start = time.monotonic()
        ch_report = {"nchnls": nchnls, "ok": True}
        try:
            expected_freqs = np.array([130.0 + 30.0 * ch for ch in range(nchnls)], dtype=np.float64)
            in_cf = np.array(
                [0.25 * np.sin(2.0 * np.pi * expected_freqs[ch] * t) for ch in range(nchnls)],
                dtype=np.float64,
            )
            in_wav = folder / f"in_{nchnls}ch.wav"
            _write_wav_float32(in_cf, str(in_wav), sr)
            in_fc_ref, in_info = read_frames(in_wav)
            assert (in_info.frames, in_info.channels, in_info.sample_rate) == (frames, nchnls, sr)

            # 1a. Passthrough 1:1 channel routing (single & chunks, master + stem)
            pt_snap = make_passthrough_snapshot(passthrough_mod, in_wav, nchnls, dur)
            pt_data = {}
            for mode in ("single", "chunks"):
                master = folder / f"pt_{nchnls}_{mode}.wav"
                tap = folder / f"pt_{nchnls}_{mode}_tap.wav"
                job = RenderJob(f"pt_{nchnls}_{mode}", "pt", str(master), pt_snap, module_outputs={"m1": str(tap)})
                mgr = OfflineRenderManager(RenderSettings(
                    sr=sr, nchnls=nchnls, buffersize=256, num_threads=2,
                    accel_mode=mode, global_fade=0.0, samp_size=3,
                ))
                summary = mgr.run_blocking([job])
                assert summary.completed == 1 and summary.failed == 0, job.error
                m_arr, m_info = read_frames(master)
                t_arr, t_info = read_frames(tap)
                assert (m_info.frames, m_info.channels, m_info.sample_rate) == (frames, nchnls, sr)
                assert (t_info.frames, t_info.channels, t_info.sample_rate) == (frames, nchnls, sr)
                assert np.isfinite(m_arr).all() and np.isfinite(t_arr).all()

                seg = slice(256, frames)
                err_vs_input = float(np.max(np.abs(m_arr[seg] - in_fc_ref[seg])))
                err_master_stem = float(np.max(np.abs(m_arr[seg] - t_arr[seg])))
                detected = detect_peak_freqs(m_arr[seg], sr)
                max_freq_err = float(np.max(np.abs(detected - expected_freqs)))
                assert err_vs_input <= 1e-5, f"pt {nchnls}ch {mode} err_vs_input={err_vs_input}"
                assert err_master_stem <= 1e-5, f"pt {nchnls}ch {mode} err_master_stem={err_master_stem}"
                assert max_freq_err <= 1.5, f"pt {nchnls}ch {mode} max_freq_err={max_freq_err}"
                pt_data[mode] = {
                    "arr": m_arr,
                    "max_err_vs_input": err_vs_input,
                    "max_err_master_vs_stem": err_master_stem,
                    "max_freq_error_hz": max_freq_err,
                }

            pt_single_vs_chunks = float(np.max(np.abs(pt_data["single"]["arr"] - pt_data["chunks"]["arr"])))
            assert pt_single_vs_chunks <= 1e-5, f"pt {nchnls}ch single_vs_chunks={pt_single_vs_chunks}"
            ch_report["passthrough"] = {
                "frames": frames,
                "sr": sr,
                "single": {k: v for k, v in pt_data["single"].items() if k != "arr"},
                "chunks": {k: v for k, v in pt_data["chunks"].items() if k != "arr"},
                "single_vs_chunks_max_diff": pt_single_vs_chunks,
                "ok": True,
            }

            # 1b. Shipped Distortion.c5 (single & chunks, master + stem, peak_db check)
            disto_snap = make_builtin_snapshot(
                "Resources/modules/Dynamics/Distortion.c5", "snd", in_wav, nchnls, nchnls, dur
            )
            disto_data = {}
            for mode in ("single", "chunks"):
                master = folder / f"disto_{nchnls}_{mode}.wav"
                tap = folder / f"disto_{nchnls}_{mode}_tap.wav"
                job = RenderJob(f"disto_{nchnls}_{mode}", "disto", str(master), disto_snap, module_outputs={"m1": str(tap)})
                mgr = OfflineRenderManager(RenderSettings(
                    sr=sr, nchnls=nchnls, buffersize=256, num_threads=2,
                    accel_mode=mode, global_fade=0.0, samp_size=3,
                ))
                summary = mgr.run_blocking([job])
                assert summary.completed == 1 and summary.failed == 0, job.error
                m_arr, m_info = read_frames(master)
                t_arr, t_info = read_frames(tap)
                assert (m_info.frames, m_info.channels, m_info.sample_rate) == (frames, nchnls, sr)
                assert (t_info.frames, t_info.channels, t_info.sample_rate) == (frames, nchnls, sr)
                assert np.isfinite(m_arr).all() and np.isfinite(t_arr).all()

                rms = np.sqrt(np.mean(m_arr ** 2, axis=0))
                min_rms = float(np.min(rms))
                assert min_rms > 0.01, f"disto {nchnls}ch {mode} min_rms={min_rms}"
                detected = detect_peak_freqs(m_arr[256:], sr)
                max_freq_err = float(np.max(np.abs(detected - expected_freqs)))
                assert max_freq_err <= 1.5, f"disto {nchnls}ch {mode} max_freq_err={max_freq_err}"

                actual_peak_db = round(amp_to_db(float(np.max(np.abs(m_arr)))), 2)
                peak_db_err = abs(float(job.peak_db) - actual_peak_db)
                assert peak_db_err <= 0.01, f"disto {nchnls}ch {mode} peak_db {job.peak_db} vs {actual_peak_db}"
                disto_data[mode] = {
                    "arr": m_arr,
                    "min_rms": round(min_rms, 6),
                    "max_freq_error_hz": max_freq_err,
                    "reported_peak_db": float(job.peak_db),
                    "actual_peak_db": actual_peak_db,
                    "peak_db_error": round(peak_db_err, 6),
                }

            disto_single_vs_chunks = float(np.max(np.abs(disto_data["single"]["arr"] - disto_data["chunks"]["arr"])))
            assert disto_single_vs_chunks <= 1e-5, f"disto {nchnls}ch single_vs_chunks={disto_single_vs_chunks}"
            ch_report["distortion"] = {
                "frames": frames,
                "sr": sr,
                "single": {k: v for k, v in disto_data["single"].items() if k != "arr"},
                "chunks": {k: v for k, v in disto_data["chunks"].items() if k != "arr"},
                "single_vs_chunks_max_diff": disto_single_vs_chunks,
                "ok": True,
            }

            # 2. Stateful feedback delay Single vs Auto vs Chunks (4s + 37 frames, offset 0.0317)
            fb_frames = sr * 4 + 37
            fb_mod = folder / f"feedback_{nchnls}.c5"
            fb_mod.write_text(
                "class Module(BaseModule):\n"
                "    def __init__(self):\n"
                "        BaseModule.__init__(self)\n"
                "        self.src = Sine(233, mul=[(i+1)*0.002 for i in range(self.nchnls)])\n"
                "        self.out = Delay(self.src, delay=0.013, feedback=0.6, maxdelay=0.02)\n"
                "Interface = []\n",
                encoding="utf-8",
            )
            fb_snap = {
                "source_id": "a",
                "source_ids": ["a"],
                "connections": [],
                "output_connections": ["a"],
                "positions": {"a": [0, 0]},
                "muted_ids": [],
                "selected_id": "a",
                "view": "graph",
                "modules": [
                    {
                        "id": "a",
                        "module_path": str(fb_mod),
                        "builtin": False,
                        "preset": "init",
                        "settings": {"userInputs": {}, "userSliders": {}, "userTogglePopups": {}, "userGraph": {}},
                    }
                ],
                "output": {
                    "nchnls": nchnls,
                    "totalTime": fb_frames / sr,
                    "startOffset": 0.0317,
                    "gainSlider": 0.0,
                    "audioFileType": "wav",
                    "sampSize": 3,
                    "output_path": "",
                    "plugins": {},
                    "userGraph": {},
                },
            }
            fb_hashes = {}
            for mode in ("single", "auto", "chunks"):
                master = folder / f"fb_{nchnls}_{mode}.wav"
                tap = folder / f"fb_{nchnls}_{mode}_tap.wav"
                job = RenderJob(f"fb_{nchnls}_{mode}", "fb", str(master), fb_snap, module_outputs={"a": str(tap)})
                mgr = OfflineRenderManager(RenderSettings(
                    sr=sr, nchnls=nchnls, buffersize=256, num_threads=2,
                    chunk_min_dur=4, accel_mode=mode, crossfade=0.081,
                    global_fade=0.005, samp_size=3,
                ))
                expected_plan = 1 if mode == "single" else 2
                actual_plan = mgr._render_plan(job, 1)[1]
                assert actual_plan == expected_plan, f"fb {nchnls}ch {mode} plan={actual_plan} != {expected_plan}"
                summary = mgr.run_blocking([job])
                assert summary.completed == 1 and summary.failed == 0, job.error
                m_hash, m_peaks = sha256_and_peaks(master, fb_frames, nchnls)
                t_hash, t_peaks = sha256_and_peaks(tap, fb_frames, nchnls)
                assert np.all(np.diff(m_peaks) > 0), f"fb {nchnls}ch {mode} master peaks not strictly increasing"
                assert np.all(np.diff(t_peaks) > 0), f"fb {nchnls}ch {mode} stem peaks not strictly increasing"
                fb_hashes[mode] = {"master_sha256": m_hash, "stem_sha256": t_hash}
                master.unlink()
                tap.unlink()

            assert fb_hashes["auto"] == fb_hashes["single"], f"fb {nchnls}ch auto != single"
            assert fb_hashes["chunks"] == fb_hashes["single"], f"fb {nchnls}ch chunks != single"
            ch_report["stateful_feedback_replay"] = {
                "frames": fb_frames,
                "sr": sr,
                "bit_exact_single_auto_chunks": True,
                "strictly_increasing_channel_peaks": True,
                "master_sha256": fb_hashes["single"]["master_sha256"],
                "stem_sha256": fb_hashes["single"]["stem_sha256"],
                "ok": True,
            }

            # 3. Stereo -> N expansion via UltimateGrainer.c5
            ug_snap = make_builtin_snapshot(
                "Resources/modules/Time/UltimateGrainer.c5", "sndtable", stereo_wav, 2, nchnls, 0.5
            )
            ug_out = folder / f"ug_2_to_{nchnls}.wav"
            ug_job = RenderJob(f"ug_{nchnls}", "ug", str(ug_out), ug_snap)
            ug_mgr = OfflineRenderManager(RenderSettings(
                sr=sr, nchnls=nchnls, buffersize=256, num_threads=1,
                accel_mode="single", samp_size=3,
            ))
            ug_summary = ug_mgr.run_blocking([ug_job])
            assert ug_summary.completed == 1 and ug_summary.failed == 0, ug_job.error
            ug_arr, ug_info = read_frames(ug_out)
            assert (ug_info.frames, ug_info.channels, ug_info.sample_rate) == (stereo_frames, nchnls, sr)
            assert np.isfinite(ug_arr).all()
            ug_peak = float(np.max(np.abs(ug_arr)))
            assert ug_peak > 1e-4, f"ug 2->{nchnls}ch silent peak={ug_peak}"
            ch_report["ultimategrainer_2_to_n"] = {
                "frames": stereo_frames,
                "sr": sr,
                "peak": ug_peak,
                "ok": True,
            }

            # 4. Direct Pyo PR #9 SfPlayer multichannel playback
            sf_out = folder / f"sfplayer_{nchnls}ch.wav"
            sf_arr, sf_info = run_sfplayer_probe(in_wav, nchnls, sr, sf_out)
            assert sf_info.channels == nchnls and sf_info.sample_rate == sr and sf_info.frames > 512
            assert np.isfinite(sf_arr).all()
            sf_freqs = detect_peak_freqs(sf_arr[256:], sr)
            sf_max_freq_err = float(np.max(np.abs(sf_freqs - expected_freqs)))
            assert sf_max_freq_err <= 5.0, f"sfplayer {nchnls}ch max_freq_err={sf_max_freq_err}"
            ch_report["pyo_sfplayer_multichannel"] = {
                "frames": sf_info.frames,
                "sr": sr,
                "channels": sf_info.channels,
                "max_freq_error_hz": sf_max_freq_err,
                "ok": True,
            }
        except Exception as exc:
            ch_report["ok"] = False
            ch_report["error"] = f"{type(exc).__name__}: {exc}"
            report["ok"] = False
        finally:
            ch_report["elapsed_seconds"] = round(time.monotonic() - ch_start, 3)
            report["results"][f"{nchnls}ch"] = ch_report

out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
sys.exit(0 if report["ok"] else 1)
"""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def run_cmd(cmd, *, cwd=None, env=None, timeout=600, check=True):
    return subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=check,
    )


def detect_brew_prefix() -> str:
    try:
        proc = run_cmd(["brew", "--prefix"], timeout=15, check=True)
        val = proc.stdout.strip()
        if val and os.path.isdir(val):
            return val
    except Exception:
        pass
    return "/opt/homebrew"


def build_base_env(brew_prefix: str) -> dict:
    env = os.environ.copy()
    env["BREW_OPT_ROOT"] = os.path.join(brew_prefix, "opt")
    env.setdefault("MACOSX_DEPLOYMENT_TARGET", "14.0")
    env["ARCHFLAGS"] = "-arch arm64"
    fallback_dirs = [os.path.join(brew_prefix, "lib"), "/usr/local/lib"]
    existing_dyld = env.get("DYLD_FALLBACK_LIBRARY_PATH", "")
    if existing_dyld:
        fallback_dirs.append(existing_dyld)
    env["DYLD_FALLBACK_LIBRARY_PATH"] = ":".join(fallback_dirs)
    env["PYO_GUI_WX"] = "0"
    env["CECILIA_DSP_TESTS"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def precision_env(base_env: dict, pyo_src: Path, hook_dir: Path, precision: int) -> dict:
    env = base_env.copy()
    parts = []
    if precision == 64:
        parts.append(str(hook_dir))
    parts.extend([str(pyo_src), str(ROOT), str(ROOT / "tests")])
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env["CECILIA_REVIEW_PYO_PRECISION"] = str(precision)
    return env


def write_pyo64_hook(hook_dir: Path) -> None:
    hook_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hook_dir / "sitecustomize.py"
    hook_path.write_text(
        "import builtins, os\n"
        "if os.environ.get('CECILIA_REVIEW_PYO_PRECISION') == '64':\n"
        "    builtins.pyo_use_double = True\n",
        encoding="utf-8",
    )


def checkout_and_build_pyo(workdir: Path, base_env: dict) -> dict:
    pyo_src = workdir / "pyo-src"
    if pyo_src.exists():
        shutil.rmtree(pyo_src)
    pyo_src.mkdir(parents=True, exist_ok=True)

    run_cmd(["git", "init"], cwd=pyo_src, timeout=30)
    run_cmd(["git", "remote", "add", "origin", PYO_REPO_URL], cwd=pyo_src, timeout=30)
    run_cmd(
        ["git", "fetch", "--depth=2", "origin", PYO_BASE_SHA, PYO_PR8_SHA, PYO_PR9_SHA],
        cwd=pyo_src,
        timeout=180,
    )
    run_cmd(["git", "checkout", "--detach", PYO_BASE_SHA], cwd=pyo_src, timeout=30)
    run_cmd(
        [
            "git",
            "-c",
            "user.name=cecilia5-review",
            "-c",
            "user.email=review@local",
            "cherry-pick",
            PYO_PR8_SHA,
            PYO_PR9_SHA,
        ],
        cwd=pyo_src,
        timeout=60,
    )

    log_hashes = run_cmd(["git", "log", "--format=%H"], cwd=pyo_src, timeout=30).stdout.splitlines()
    if EXCLUDED_PYO_PR11_SHA in log_hashes:
        raise RuntimeError(f"Excluded Pyo PR #11 commit {EXCLUDED_PYO_PR11_SHA} was found in pyo-src!")

    phasevoc_expected = hashlib.sha256(
        subprocess.run(
            ["git", "show", f"{PYO_PR8_SHA}:src/objects/phasevocmodule.c"],
            cwd=str(pyo_src),
            capture_output=True,
            check=True,
            timeout=30,
        ).stdout
    ).hexdigest()
    phasevoc_actual = sha256_file(pyo_src / "src/objects/phasevocmodule.c")
    if phasevoc_actual != phasevoc_expected:
        raise RuntimeError("phasevocmodule.c SHA-256 mismatch vs pinned Pyo PR #8")

    sfplayer_expected = hashlib.sha256(
        subprocess.run(
            ["git", "show", f"{PYO_PR9_SHA}:src/objects/sfplayermodule.c"],
            cwd=str(pyo_src),
            capture_output=True,
            check=True,
            timeout=30,
        ).stdout
    ).hexdigest()
    sfplayer_actual = sha256_file(pyo_src / "src/objects/sfplayermodule.c")
    if sfplayer_actual != sfplayer_expected:
        raise RuntimeError("sfplayermodule.c SHA-256 mismatch vs pinned Pyo PR #9")

    git_log_oneline = run_cmd(["git", "log", "--oneline", "-n", "5"], cwd=pyo_src, timeout=30).stdout.strip().splitlines()

    build_start = time.monotonic()
    build_proc = run_cmd(
        [sys.executable, "setup.py", "build_ext", "--inplace", "--use-double", "--force"],
        cwd=pyo_src,
        env=base_env,
        timeout=900,
        check=False,
    )
    build_elapsed = round(time.monotonic() - build_start, 2)
    if build_proc.returncode != 0:
        tail = (build_proc.stdout + "\n" + build_proc.stderr)[-6000:]
        raise RuntimeError(f"pyo build_ext failed (rc={build_proc.returncode}):\n{tail}")

    return {
        "pyo_src": str(pyo_src),
        "base_sha": PYO_BASE_SHA,
        "cherry_picked_prs": {"pr8": PYO_PR8_SHA, "pr9": PYO_PR9_SHA},
        "excluded_pr11_sha": EXCLUDED_PYO_PR11_SHA,
        "excluded_pr11_absent": True,
        "phasevocmodule_c_sha256": phasevoc_actual,
        "sfplayermodule_c_sha256": sfplayer_actual,
        "git_log": git_log_oneline,
        "build_command": f"ARCHFLAGS='-arch arm64' {sys.executable} setup.py build_ext --inplace --use-double --force",
        "build_elapsed_seconds": build_elapsed,
    }


def verify_binary_arch_and_libs(ext_path: str) -> dict:
    info = {}
    file_proc = run_cmd(["file", ext_path], timeout=15, check=False)
    info["file"] = (file_proc.stdout + file_proc.stderr).strip()
    info["is_arm64"] = "arm64" in info["file"]
    otool_proc = run_cmd(["otool", "-L", ext_path], timeout=15, check=False)
    info["otool_L"] = otool_proc.stdout.strip().splitlines()
    return info


def run_precision_probe(env: dict, pyo_src: Path, precision: int) -> dict:
    proc = run_cmd(
        [sys.executable, "-c", PRECISION_PROBE_CODE, str(precision), str(pyo_src), str(ROOT), "--parent", PRECISION_PROBE_CODE],
        cwd=ROOT,
        env=env,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Precision probe failed for {precision}-bit:\n{proc.stdout}\n{proc.stderr}")
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    if data["precision"] != precision or not data["ext_inside_pyo_src"]:
        raise RuntimeError(f"Invalid parent precision probe result: {data}")
    if data["has_pyo64"] != (precision == 64):
        raise RuntimeError(f"Unexpected _pyo64 load state in parent: {data}")
    worker = data["worker_probe"]
    if worker["precision"] != precision or not worker["ext_inside_pyo_src"]:
        raise RuntimeError(f"Invalid worker precision probe result: {worker}")
    if worker["has_pyo64"] != (precision == 64):
        raise RuntimeError(f"Unexpected _pyo64 load state in worker: {worker}")
    data["binary_info"] = verify_binary_arch_and_libs(data["ext_path"])
    if not data["binary_info"]["is_arm64"]:
        raise RuntimeError(f"Built extension is not arm64: {data['binary_info']['file']}")
    return data


def run_pyo_pytests(env: dict, pyo_src: Path) -> dict:
    start = time.monotonic()
    proc = run_cmd(
        [sys.executable, "-m", "pytest", "-v", "--tb=short", *PYO_PYTEST_FILES],
        cwd=pyo_src,
        env=env,
        timeout=300,
        check=False,
    )
    elapsed = round(time.monotonic() - start, 3)
    output = proc.stdout + ("\n" + proc.stderr if proc.stderr else "")
    summary_line = ""
    for line in reversed(output.splitlines()):
        stripped = line.strip()
        if "passed" in stripped or "failed" in stripped or "error" in stripped:
            summary_line = stripped
            break
    ok = proc.returncode == 0 and "passed" in output
    return {
        "ok": ok,
        "returncode": proc.returncode,
        "summary": summary_line,
        "elapsed_seconds": elapsed,
        "tail": output[-3000:],
    }


def run_unittest_module(env: dict, module_name: str, temp_dir: Path, timeout: int = 600) -> dict:
    out_file = temp_dir / f"{module_name}.json"
    proc = run_cmd(
        [sys.executable, "-c", UNITTEST_RUNNER_CODE, module_name, str(out_file)],
        cwd=ROOT,
        env=env,
        timeout=timeout,
        check=False,
    )
    if out_file.exists():
        payload = json.loads(out_file.read_text(encoding="utf-8"))
        payload["returncode"] = proc.returncode
        return payload
    return {
        "module": module_name,
        "ok": False,
        "returncode": proc.returncode,
        "tests_run": 0,
        "passed": 0,
        "skipped": [],
        "failures": [],
        "errors": [["subprocess", (proc.stdout + "\n" + proc.stderr)[-4000:]]],
    }


def run_multichannel_routing(env: dict, precision: int, temp_dir: Path) -> dict:
    out_file = temp_dir / f"routing_{precision}bit.json"
    ch_arg = ",".join(str(c) for c in CHANNEL_COUNTS)
    proc = run_cmd(
        [sys.executable, "-c", MULTICHANNEL_ROUTING_CODE, str(ROOT), str(precision), ch_arg, str(out_file)],
        cwd=ROOT,
        env=env,
        timeout=600,
        check=False,
    )
    if out_file.exists():
        payload = json.loads(out_file.read_text(encoding="utf-8"))
        payload["returncode"] = proc.returncode
        return payload
    return {
        "precision": precision,
        "ok": False,
        "returncode": proc.returncode,
        "error": (proc.stdout + "\n" + proc.stderr)[-4000:],
    }


def collect_versions(brew_prefix: str) -> dict:
    versions = {
        "python": sys.version,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "sys_platform": sys.platform,
        "brew_prefix": brew_prefix,
    }
    for label, cmd in (
        ("clang", ["clang", "--version"]),
        ("wx", [sys.executable, "-c", "import wx; print(wx.version())"]),
        ("numpy", [sys.executable, "-c", "import numpy; print(numpy.__version__)"]),
        ("pytest", [sys.executable, "-m", "pytest", "--version"]),
    ):
        try:
            p = run_cmd(cmd, timeout=15, check=False)
            versions[label] = (p.stdout.strip().splitlines() or [p.stderr.strip()])[0] if (p.stdout or p.stderr) else ""
        except Exception as exc:
            versions[label] = f"unavailable: {exc}"
    try:
        p = run_cmd(["brew", "list", "--versions", "portaudio", "portmidi", "libsndfile", "liblo"], timeout=20, check=False)
        versions["brew_packages"] = p.stdout.strip().splitlines()
    except Exception:
        versions["brew_packages"] = []
    return versions


def render_markdown_summary(report: dict) -> str:
    lines = [
        "## Apple Silicon offline review (Cecilia5 PR #8 + Pyo PR #8/#9)",
        "",
        f"- **Status**: `{report['status']}`",
        f"- **Host**: `{report['environment']['machine']}` / `{report['environment']['platform']}`",
        f"- **Cecilia5 HEAD**: `{report['cecilia5']['head_sha']}` (ancestor PR #8 `{CECILIA5_PR8_SHA}` verified: `{report['cecilia5']['pr8_is_ancestor']}`)",
    ]
    if report.get("pyo_build"):
        pb = report["pyo_build"]
        lines.append(
            f"- **Pyo build**: base `{pb['base_sha']}` + PR #8 `{PYO_PR8_SHA}` + PR #9 `{PYO_PR9_SHA}` "
            f"(PR #11 `{EXCLUDED_PYO_PR11_SHA}` excluded: `{pb['excluded_pr11_absent']}`, "
            f"elapsed `{pb['build_elapsed_seconds']}s`)"
        )
    lines.append("")
    if report.get("precisions"):
        lines.extend([
            "| Precision | Binary | Pyo pytests | PR #8 (`test_master_plugins`) | Offline suites | 36/50/64ch routing |",
            "| --- | --- | --- | --- | --- | --- |",
        ])
        for label in ("32bit", "64bit"):
            entry = report["precisions"].get(label)
            if not entry:
                continue
            probe_ok = entry.get("probe", {}).get("binary_info", {}).get("is_arm64", False)
            pytest_s = f"{'PASS' if entry['pyo_pytests']['ok'] else 'FAIL'} ({entry['pyo_pytests']['summary']})"
            pr8_list = entry.get("pr8_suites", [])
            pr8_ok = all(s["ok"] for s in pr8_list)
            pr8_passed = sum(s["passed"] for s in pr8_list)
            pr8_run = sum(s["tests_run"] for s in pr8_list)
            pr8_skip = sum(len(s["skipped"]) for s in pr8_list)
            off_list = entry.get("offline_suites", [])
            off_ok = all(s["ok"] for s in off_list)
            off_passed = sum(s["passed"] for s in off_list)
            off_run = sum(s["tests_run"] for s in off_list)
            off_skip = sum(len(s["skipped"]) for s in off_list)
            rt = entry.get("multichannel_routing", {})
            rt_s = "PASS" if rt.get("ok") else "FAIL"
            lines.append(
                f"| `{label}` | `{'arm64' if probe_ok else 'FAIL'}` | {pytest_s} | "
                f"{'PASS' if pr8_ok else 'FAIL'} ({pr8_passed}/{pr8_run}, {pr8_skip} skip) | "
                f"{'PASS' if off_ok else 'FAIL'} ({off_passed}/{off_run}, {off_skip} skip) | {rt_s} |"
            )
    lines.extend([
        "",
        "### Pending manual checks",
        "- **Physical CoreAudio**: PENDING (requires Mac hardware, physical audio interface/loopback, and operator coordination; see `tests/COREAUDIO_VALIDATION.md`).",
        "- **macOS GUI**: PENDING (interactive wxPython GUI, menus, undo/OSC event ordering, and visual inspection not run in headless CI).",
    ])
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workdir", type=Path, default=None, help="Isolated directory for pyo clone/build.")
    parser.add_argument("--report", type=Path, required=True, help="Output JSON report path.")
    parser.add_argument(
        "--allow-non-arm64",
        action="store_true",
        help="Bypass darwin/arm64 host guard (never pass in CI).",
    )
    args = parser.parse_args()

    brew_prefix = detect_brew_prefix()
    report = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "run_url": (
            f"{os.environ.get('GITHUB_SERVER_URL')}/"
            f"{os.environ.get('GITHUB_REPOSITORY')}/actions/runs/"
            f"{os.environ.get('GITHUB_RUN_ID')}"
        ) if os.environ.get("GITHUB_RUN_ID") else None,
        "status": "failed",
        "environment": collect_versions(brew_prefix),
        "cecilia5": {
            "expected_pr8_sha": CECILIA5_PR8_SHA,
            "head_sha": None,
            "pr8_is_ancestor": False,
            "source_sha256": {},
        },
        "pyo_build": None,
        "precisions": {},
        "pending_manual_checks": {
            "physical_coreaudio": {
                "status": "PENDING",
                "reason": (
                    "Requires physical macOS CoreAudio hardware, audio interface/loopback, "
                    "and operator coordination (see tests/COREAUDIO_VALIDATION.md)."
                ),
            },
            "macos_gui": {
                "status": "PENDING",
                "reason": (
                    "Interactive wxPython macOS GUI, menu behavior, undo/OSC event ordering, "
                    "and visual rendering checks are not executed in headless offline CI."
                ),
            },
        },
    }

    temp_ctx = None
    if args.workdir is None:
        temp_ctx = tempfile.TemporaryDirectory(prefix="cecilia5-arm64-review-")
        workdir = Path(temp_ctx.name)
    else:
        workdir = args.workdir.resolve()
        workdir.mkdir(parents=True, exist_ok=True)

    try:
        if not args.allow_non_arm64:
            if sys.platform != "darwin" or platform.machine() != "arm64":
                raise RuntimeError(
                    f"macOS arm64 host required (got sys.platform={sys.platform!r}, machine={platform.machine()!r})."
                )

        # Verify Cecilia5 commit and record source hashes
        head_sha = run_cmd(["git", "rev-parse", "HEAD"], cwd=ROOT, timeout=15).stdout.strip()
        ancestor_proc = run_cmd(
            ["git", "merge-base", "--is-ancestor", CECILIA5_PR8_SHA, "HEAD"],
            cwd=ROOT,
            timeout=15,
            check=False,
        )
        pr8_ok = ancestor_proc.returncode == 0
        report["cecilia5"]["head_sha"] = head_sha
        report["cecilia5"]["pr8_is_ancestor"] = pr8_ok
        report["cecilia5"]["source_sha256"] = {
            rel: sha256_file(ROOT / rel) for rel in SOURCE_HASH_FILES
        }
        if not pr8_ok:
            raise RuntimeError(f"HEAD ({head_sha}) is not descended from pinned Cecilia5 PR #8 ({CECILIA5_PR8_SHA}).")

        # Build isolated pinned Pyo (master + PR #8 + PR #9; excluding PR #11)
        base_env = build_base_env(brew_prefix)
        build_info = checkout_and_build_pyo(workdir, base_env)
        report["pyo_build"] = build_info
        pyo_src = Path(build_info["pyo_src"])

        hook_dir = workdir / "pyo64_hook"
        write_pyo64_hook(hook_dir)

        all_ok = True
        with tempfile.TemporaryDirectory(prefix="cecilia5-arm64-results-") as res_tmp:
            res_dir = Path(res_tmp)
            for prec in (32, 64):
                label = f"{prec}bit"
                prec_res_dir = res_dir / label
                prec_res_dir.mkdir(parents=True, exist_ok=True)
                print(f"\n--- Running Apple Silicon offline checks ({label}) ---", flush=True)
                env = precision_env(base_env, pyo_src, hook_dir, prec)
                probe = run_precision_probe(env, pyo_src, prec)
                print(
                    f"  Probe OK: {probe['ext_module']} @ {probe['ext_path']} "
                    f"(precision={probe['precision']}, worker={probe['worker_probe']['precision']})",
                    flush=True,
                )

                pyo_tests = run_pyo_pytests(env, pyo_src)
                print(f"  Pyo PR #8/#9 pytests: {'PASS' if pyo_tests['ok'] else 'FAIL'} — {pyo_tests['summary']}", flush=True)

                pr8_results = []
                for mod in CECILIA_PR8_SUITES:
                    r = run_unittest_module(env, mod, prec_res_dir, timeout=300)
                    pr8_results.append(r)
                    print(
                        f"  PR #8 {mod}: {'PASS' if r['ok'] else 'FAIL'} "
                        f"({r['passed']}/{r['tests_run']} passed, {len(r['skipped'])} skipped)",
                        flush=True,
                    )

                offline_results = []
                for mod in CECILIA_OFFLINE_SUITES:
                    r = run_unittest_module(env, mod, prec_res_dir, timeout=900)
                    offline_results.append(r)
                    print(
                        f"  Offline {mod}: {'PASS' if r['ok'] else 'FAIL'} "
                        f"({r['passed']}/{r['tests_run']} passed, {len(r['skipped'])} skipped)",
                        flush=True,
                    )

                routing = run_multichannel_routing(env, prec, prec_res_dir)
                print(f"  36/50/64ch routing: {'PASS' if routing.get('ok') else 'FAIL'}", flush=True)

                prec_ok = (
                    pyo_tests["ok"]
                    and all(r["ok"] for r in pr8_results)
                    and all(r["ok"] for r in offline_results)
                    and bool(routing.get("ok"))
                )
                if not prec_ok:
                    all_ok = False
                report["precisions"][label] = {
                    "ok": prec_ok,
                    "probe": probe,
                    "pyo_pytests": pyo_tests,
                    "pr8_suites": pr8_results,
                    "offline_suites": offline_results,
                    "multichannel_routing": routing,
                }

        report["status"] = "passed" if all_ok else "failed"
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["status"] = "failed"
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()
        args.report.parent.mkdir(parents=True, exist_ok=True)
        rendered = json.dumps(report, indent=2)
        args.report.write_text(rendered + "\n", encoding="utf-8")
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
                summary.write(render_markdown_summary(report))
        print(REPORT_BEGIN, flush=True)
        print(rendered, flush=True)
        print(REPORT_END, flush=True)

    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
