"""
This file is part of Cecilia 5.

Cecilia 5 is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

Cecilia 5 is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with Cecilia 5.  If not, see <http://www.gnu.org/licenses/>.

Multithreaded Offline Render Engine & Headless Worker Pool for Cecilia 5.
"""

import concurrent.futures
import copy
import gc
import json
import math
import os
import queue
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unicodedata
import uuid
import xmlrpc.client as xmlrpclib
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from .PrepCache import prep_cache_scope
from .RenderMemory import preparation_workers, preparation_worker_scope

EVENT_PREFIX = "\x02CEC_OFFLINE:"


def _path_keys(path):
    """Compare normalized names as well as existing files linked under other names."""
    keys = {unicodedata.normalize('NFC', os.path.realpath(path)).casefold()}
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return keys
    keys.add((info.st_dev, info.st_ino))
    return keys


def _disjoint_path_groups(groups):
    """Check for aliases between jobs, including their input and output paths."""
    seen = set()
    for paths in groups:
        keys = set()
        for path in paths:
            if not path:
                return False
            try:
                keys.update(_path_keys(path))
            except OSError:
                return False
        if seen & keys:
            return False
        seen.update(keys)
    return True


def _check_intermediate_audio(path, info, sr, channels, required_frames):
    """A worker recording must cover the entire requested window in the session layout."""
    if info.sample_rate != sr or info.channels != channels:
        raise RuntimeError(f"Invalid render layout: {path} (expected {channels} channels at {sr} Hz, "
                           f"got {info.channels} at {info.sample_rate} Hz)")
    if info.frames < required_frames:
        raise RuntimeError(f"Incomplete render: {path} (expected {required_frames} frames, got {info.frames})")


def _publish_outputs(staged):
    """Replace completed files, rolling back earlier replacements on failure."""
    backups = {}
    published = []
    try:
        for path, source in staged.items():
            if not os.path.isfile(source):
                raise RuntimeError(f"Incomplete staged audio output: {path}")
            if os.path.lexists(path):
                backup = os.path.join(os.path.dirname(os.path.abspath(path)), f".cec_{uuid.uuid4().hex}.bak")
                try:
                    os.link(path, backup, follow_symlinks=False)
                except OSError:
                    # Some external filesystems do not support hard links.
                    try:
                        shutil.copy2(path, backup, follow_symlinks=False)
                    except Exception:
                        if os.path.lexists(backup):
                            os.unlink(backup)
                        raise
                backups[path] = backup
        for path, source in staged.items():
            os.replace(source, path)
            published.append(path)
    except Exception as error:
        failures = []
        for path in reversed(published):
            backup = backups.pop(path, None)
            try:
                if backup is None:
                    os.unlink(path)
                else:
                    os.replace(backup, path)
            except OSError as exc:
                failures.append(f"{path} (backup {backup}): {exc}")
        if failures:
            raise RuntimeError("Failed to restore " + ", ".join(failures)) from error
        raise
    finally:
        for backup in backups.values():
            try:
                os.unlink(backup)
            except OSError:
                pass


def _distinct_outputs(paths):
    return _disjoint_path_groups((path,) for path in paths)

# Exact parameter specifications matching Resources/Plugins.py:
# plugin_name -> list of (knob_name_template, mini, maxi, init, log)
PLUGIN_SPECS: Dict[str, List[Tuple[str, float, float, float, bool]]] = {
    "Reverb": [
        ("plugin_%d_reverb_mix", 0.0, 1.0, 0.25, False),
        ("plugin_%d_reverb_time", 0.01, 10.0, 1.0, False),
        ("plugin_%d_reverb_damp", 0.0, 1.0, 0.5, False),
    ],
    "WGVerb": [
        ("plugin_%d_wgreverb_mix", 0.0, 1.0, 0.25, False),
        ("plugin_%d_wgreverb_feed", 0.0, 1.0, 0.7, False),
        ("plugin_%d_wgreverb_lp", 100.0, 15000.0, 5000.0, True),
    ],
    "Filter": [
        ("plugin_%d_filter_level", 0.0, 2.0, 1.0, False),
        ("plugin_%d_filter_freq", 20.0, 18000.0, 1000.0, True),
        ("plugin_%d_filter_q", 0.5, 10.0, 1.0, False),
    ],
    "Para EQ": [
        ("plugin_%d_eq_freq", 20.0, 18000.0, 1000.0, True),
        ("plugin_%d_eq_q", 0.5, 10.0, 1.0, False),
        ("plugin_%d_eq_gain", -48.0, 18.0, -3.0, False),
    ],
    "3 Bands EQ": [
        ("plugin_%d_eq3b_low", -60.0, 18.0, 0.0, False),
        ("plugin_%d_eq3b_mid", -60.0, 18.0, 0.0, False),
        ("plugin_%d_eq3b_high", -60.0, 18.0, 0.0, False),
    ],
    "Chorus": [
        ("plugin_%d_chorus_mix", 0.0, 1.0, 0.5, False),
        ("plugin_%d_chorus_depth", 0.001, 5.0, 0.2, False),
        ("plugin_%d_chorus_feed", 0.0, 1.0, 0.5, False),
    ],
    "Compress": [
        ("plugin_%d_comp_thresh", -80.0, 0.0, -20.0, False),
        ("plugin_%d_comp_ratio", 0.125, 20.0, 3.0, False),
        ("plugin_%d_comp_gain", -36.0, 36.0, 0.0, False),
    ],
    "Gate": [
        ("plugin_%d_gate_thresh", -120.0, 0.0, -70.0, False),
        ("plugin_%d_gate_rise", 0.0005, 0.5, 0.005, True),
        ("plugin_%d_gate_fall", 0.0005, 0.5, 0.01, True),
    ],
    "Disto": [
        ("plugin_%d_disto_drive", 0.0, 1.0, 0.7, False),
        ("plugin_%d_disto_slope", 0.0, 1.0, 0.7, False),
        ("plugin_%d_disto_gain", -60.0, 0.0, -12.0, False),
    ],
    "AmpMod": [
        ("plugin_%d_ampmod_freq", 0.01, 1000.0, 8.0, True),
        ("plugin_%d_ampmod_amp", 0.0, 1.0, 1.0, False),
        ("plugin_%d_ampmod_stereo", 0.0, 0.5, 0.0, False),
    ],
    "Phaser": [
        ("plugin_%d_phaser_freq", 20.0, 1000.0, 100.0, True),
        ("plugin_%d_phaser_q", 1.0, 20.0, 5.0, False),
        ("plugin_%d_phaser_spread", 0.5, 2.0, 1.1, False),
    ],
    "Delay": [
        ("plugin_%d_delay_delay", 0.01, 1.0, 0.1, False),
        ("plugin_%d_delay_feed", 0.0, 0.999, 0.0, False),
        ("plugin_%d_delay_mix", 0.0, 1.0, 0.5, False),
    ],
    "Flange": [
        ("plugin_%d_flange_depth", 0.001, 0.99, 0.5, False),
        ("plugin_%d_flange_freq", 0.001, 20.0, 1.0, True),
        ("plugin_%d_flange_feed", 0.0, 0.999, 0.5, False),
    ],
    "Harmonizer": [
        ("plugin_%d_harmonizer_transpo", -24.0, 24.0, -7.0, False),
        ("plugin_%d_harmonizer_feed", 0.0, 0.999, 0.0, False),
        ("plugin_%d_harmonizer_mix", 0.0, 1.0, 0.5, False),
    ],
    "Resonators": [
        ("plugin_%d_resonators_freq", 20.0, 1000.0, 80.0, True),
        ("plugin_%d_resonators_spread", 0.25, 4.0, 2.01, False),
        ("plugin_%d_resonators_mix", 0.0, 1.0, 0.33, False),
    ],
    "DeadReson": [
        ("plugin_%d_deadresonators_freq", 20.0, 1000.0, 80.0, True),
        ("plugin_%d_deadresonators_detune", 0.0, 1.0, 0.5, False),
        ("plugin_%d_deadresonators_mix", 0.0, 1.0, 0.33, False),
    ],
    "ChaosMod": [
        ("plugin_%d_chaosmod_freq", 0.001, 1.0, 0.025, True),
        ("plugin_%d_chaosmod_amp", 0.0, 1.0, 0.5, False),
        ("plugin_%d_chaosmod_amp", 0.0, 1.0, 1.0, False),
    ],
}

ACCEL_MODES = ("auto", "single", "branches", "chunks")
CROSSFADE_SHAPES = ("cosine", "equal_power")
AUTO_SCRATCH_LIMIT = 64 * 1024**2  # 64 MiB per full-length float intermediate


@dataclass
class RenderSettings:
    sr: int = 44100
    nchnls: int = 2
    buffersize: int = 512
    audio_file_type: str = "wav"
    samp_size: int = 0
    global_fade: float = 0.005
    num_threads: int = 4
    accel_mode: str = "auto"  # 'auto' | 'single' | 'branches' | 'chunks'
    chunk_min_dur: float = 8.0
    preroll: float = 0.5  # Legacy preference; exact chunks replay from the origin.
    crossfade: float = 0.1
    crossfade_shape: str = "cosine"  # 'cosine' | 'equal_power'
    export_stems: bool = False
    normalize: bool = False
    normalize_target_db: float = -0.1


@dataclass
class RenderJob:
    job_id: str
    title: str
    output_path: str
    snapshot: Dict[str, Any]
    duration_override: Optional[float] = None
    export_stems: bool = False
    normalize: bool = False
    normalize_target_db: float = -0.1
    master_output: bool = True
    module_outputs: Dict[str, str] = field(default_factory=dict)
    status: str = "Queued"
    progress: float = 0.0
    peak_db: Optional[float] = None
    elapsed: float = 0.0
    rendered_duration: float = 0.0
    error: Optional[str] = None
    error_details: Optional[str] = None
    stem_paths: List[str] = field(default_factory=list)
    module_results: Dict[str, Dict[str, Any]] = field(default_factory=dict)


class _WorkerRenderError(RuntimeError):
    """Worker render failure keeping user-facing message separate from optional traceback."""
    def __init__(self, message: str, details: Optional[str] = None):
        super().__init__(message)
        self.details = details or None


@dataclass
class RenderSummary:
    completed: int = 0
    failed: int = 0
    cancelled: bool = False
    elapsed: float = 0.0
    total_audio_seconds: float = 0.0
    max_peak_db: Optional[float] = None
    jobs: List[RenderJob] = field(default_factory=list)

    @property
    def speedup(self) -> float:
        if self.elapsed <= 1e-6:
            return 0.0
        return self.total_audio_seconds / self.elapsed


# ============================================================================
# Pure Snapshot Manipulation Utilities (Safe to call on GUI or Worker threads)
# ============================================================================

def clamp_sampletype_for_format(fileformat: int, sampletype: int) -> int:
    """SD2 (4) and FLAC (5) only support 16-bit (0) or 24-bit (1) integer."""
    if fileformat in (4, 5) and sampletype > 1:
        return 1
    if fileformat == 7 and sampletype > 3:
        return 0
    return sampletype


def amp_to_db(peak_amp: float) -> float:
    if peak_amp <= 1e-9:
        return -90.0
    return 20.0 * math.log10(peak_amp)


def _read_wav_float64(path: str) -> Optional[np.ndarray]:
    """Fast pure-numpy RIFF WAVE reader returning `(nchnls, frames)` float64, or None if non-standard."""
    try:
        with open(path, "rb") as f:
            riff = f.read(12)
            if len(riff) < 12 or riff[:4] != b"RIFF" or riff[8:12] != b"WAVE":
                return None
            audio_fmt = None
            nchnls = 0
            bits = 0
            data_bytes = None
            while True:
                hdr = f.read(8)
                if len(hdr) < 8:
                    break
                cid, csize = hdr[:4], struct.unpack("<I", hdr[4:8])[0]
                if cid == b"fmt ":
                    fmt_buf = f.read(csize)
                    audio_fmt, nchnls, _sr, _br, _ba, bits = struct.unpack("<HHIIHH", fmt_buf[:16])
                    if audio_fmt == 0xFFFE and len(fmt_buf) >= 40:
                        audio_fmt = struct.unpack("<H", fmt_buf[24:26])[0]
                elif cid == b"data":
                    data_bytes = f.read(csize)
                    break
                else:
                    f.seek(csize, os.SEEK_CUR)
                if csize & 1:
                    f.seek(1, os.SEEK_CUR)
            if data_bytes is None or nchnls < 1:
                return None
            if audio_fmt == 3 and bits == 32:
                arr = np.frombuffer(data_bytes, dtype="<f4").astype(np.float64)
            elif audio_fmt == 3 and bits == 64:
                arr = np.frombuffer(data_bytes, dtype="<f8").copy()
            elif audio_fmt == 1 and bits == 16:
                arr = np.frombuffer(data_bytes, dtype="<i2").astype(np.float64) / 32768.0
            elif audio_fmt == 1 and bits == 32:
                arr = np.frombuffer(data_bytes, dtype="<i4").astype(np.float64) / 2147483648.0
            elif audio_fmt == 1 and bits == 24:
                raw = np.frombuffer(data_bytes, dtype=np.uint8)
                usable = (len(raw) // 3) * 3
                b = raw[:usable].reshape(-1, 3)
                signed = (
                    b[:, 0].astype(np.int32)
                    | (b[:, 1].astype(np.int32) << 8)
                    | (b[:, 2].astype(np.int8).astype(np.int32) << 16)
                )
                arr = signed.astype(np.float64) / 8388608.0
            else:
                return None
            frames = len(arr) // nchnls
            return arr[: frames * nchnls].reshape(frames, nchnls).T.copy()
    except Exception:
        return None


def _write_wav_float32(arr: np.ndarray, path: str, sr: int):
    _save_multichannel_audio(arr, path, sr, 0, 3)


def _write_wav_pcm(arr: np.ndarray, path: str, sr: int, bits: int):
    _save_multichannel_audio(arr, path, sr, 0, {16:0, 24:1, 32:2}[bits])


def _save_multichannel_audio(arr: np.ndarray, path: str, sr: int, fileformat: int, sampletype: int):
    """Encode channel-major samples without whole-file interleaving or lists."""
    from .AudioFileIO import AudioWriter, BLOCK_SAMPLES

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    channels, frames = arr.shape
    block_frames = max(1, BLOCK_SAMPLES // channels)
    with AudioWriter(path, sr, channels, frames, fileformat, sampletype) as destination:
        for start in range(0, frames, block_frames):
            destination.write(arr[:, start:start + block_frames].T)


def normalize_audio_file(
    path: str,
    target_db: float = -0.1,
    sr: Optional[int] = None,
    fileformat: Optional[int] = None,
    sampletype: Optional[int] = None,
    *, progress=None, known_peak: Optional[float] = None,
) -> float:
    """Normalize peak amplitude of an audio file to `target_db`.

    Returns the new peak dB level (or -90.0 if the file was pure silence).
    """
    from .AudioFileIO import AudioReader, AudioWriter, audio_peak

    if not os.path.isfile(path):
        return -90.0
    if known_peak is not None:
        peak = float(known_peak)
    else:
        peak = audio_peak(path, progress=partial(progress, "Measuring peak") if progress else None)
    silent = peak <= 1e-9
    if silent and fileformat is None and sampletype is None:
        return -90.0
    gain = 1.0 if silent else (10.0 ** (target_db / 20.0) / peak)
    fd, temporary = tempfile.mkstemp(prefix=".cec_normalize_", suffix=".tmp", dir=os.path.dirname(os.path.abspath(path)))
    os.close(fd)
    try:
        with AudioReader(path) as source:
            info = source.info
            target_ff = fileformat if fileformat is not None else 0
            target_st = sampletype if sampletype is not None else 3
            kwargs = {"native_format": info.format} if fileformat is None and sampletype is None else {}
            with AudioWriter(temporary, sr or info.sample_rate, info.channels, info.frames,
                             target_ff, target_st, **kwargs) as destination:
                if silent and destination.format == info.format and (sr is None or sr == info.sample_rate):
                    destination.close(check=False)
                    return -90.0
                if progress is not None:
                    progress("Encoding audio" if silent else "Applying gain", 0.0)
                for block in source.blocks(reuse_buffer=True):
                    if not silent:
                        block *= gain
                    destination.write(block)
                    if progress is not None:
                        progress("Encoding audio" if silent else "Applying gain",
                                 destination.written / info.frames)
        # PCM quantization and lossy encoding can both change the peak.
        # Measure the closed file before replacing the original.
        encoded_peak = destination.encoded_peak(
            temporary, progress=partial(progress, "Measuring encoded peak") if progress else None)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return round(amp_to_db(encoded_peak), 2)

def list_module_presets(module_name: str, include_init: bool = True) -> List[str]:
    from .constants import PRESETS_PATH
    names = ["init"] if include_init else []
    preset_dir = os.path.join(PRESETS_PATH, module_name)
    if os.path.isdir(preset_dir):
        for entry in sorted(os.listdir(preset_dir)):
            if not entry.startswith(".") and os.path.isfile(os.path.join(preset_dir, entry)):
                names.append(entry)
    return names


def load_preset_dict(module_name: str, preset_name: str,
                     init_preset: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    from .constants import PRESETS_PATH
    if preset_name == "init":
        return copy.deepcopy(init_preset) if init_preset is not None else {}
    preset_file = os.path.join(PRESETS_PATH, module_name, preset_name)
    if not os.path.isfile(preset_file):
        return None
    with open(preset_file, "r", encoding="utf-8") as stream:
        result, _ = xmlrpclib.loads(stream.read())
        return copy.deepcopy(result[0])


def apply_preset_to_snapshot(
    snapshot: Dict[str, Any],
    preset_data: Dict[str, Any],
    preset_name: str = "init",
    module_id: Optional[str] = None,
    restore_globals: bool = True,
    remember_sound: bool = True,
) -> Dict[str, Any]:
    """Return a new session snapshot with `preset_data` applied to target module."""
    snap = copy.deepcopy(snapshot)
    if not snap.get("modules"):
        return snap
    target_id = module_id or snap.get("selected_id") or snap["modules"][0]["id"]
    mod_entry = next((m for m in snap["modules"] if m["id"] == target_id), snap["modules"][0])
    mod_entry["preset"] = preset_name
    settings = mod_entry.setdefault("settings", {})

    if preset_data:
        if "userSliders" in preset_data:
            cur_sliders = settings.setdefault("userSliders", {})
            for k, v in preset_data["userSliders"].items():
                cur_sliders[k] = copy.deepcopy(v)

        if "userTogglePopups" in preset_data:
            cur_togs = settings.setdefault("userTogglePopups", {})
            for k, v in preset_data["userTogglePopups"].items():
                cur_togs[k] = copy.deepcopy(v)

        if "userInputs" in preset_data and preset_data["userInputs"]:
            cur_inputs = settings.setdefault("userInputs", {})
            for name, info in preset_data["userInputs"].items():
                existing = cur_inputs.get(name, {})
                existing_path = existing.get("path", "")
                new_path = info.get("path", "")
                if not remember_sound:
                    if new_path and os.path.isfile(new_path):
                        cur_inputs[name] = {**existing, **copy.deepcopy(info)}
                else:
                    if not existing_path and new_path and os.path.isfile(new_path):
                        cur_inputs[name] = {**existing, **copy.deepcopy(info)}
                    else:
                        # Keep current sound file path/info, apply loop/gain/transp settings
                        merged = copy.deepcopy(existing)
                        for k, val in info.items():
                            if k == "path" or k.startswith(("sr", "dur", "nchnls", "off")):
                                continue
                            merged[k] = copy.deepcopy(val)
                        cur_inputs[name] = merged

        if "userGraph" in preset_data:
            cur_graph = settings.setdefault("userGraph", {})
            out_graph = snap["output"].setdefault("userGraph", {})
            for line_name, line_state in preset_data["userGraph"].items():
                if line_name.startswith("plugin_"):
                    if restore_globals:
                        out_graph[line_name] = copy.deepcopy(line_state)
                else:
                    cur_graph[line_name] = copy.deepcopy(line_state)

        if restore_globals and len(snap["modules"]) <= 1:
            out = snap["output"]
            if "totalTime" in preset_data:
                out["totalTime"] = float(preset_data["totalTime"])
            if "nchnls" in preset_data:
                out["nchnls"] = int(preset_data["nchnls"])
            if "gainSlider" in preset_data:
                out["gainSlider"] = float(preset_data["gainSlider"])
            if "plugins" in preset_data:
                out["plugins"] = {str(k): copy.deepcopy(v) for k, v in preset_data["plugins"].items()}
    elif preset_name == "init":
        # Reset userGraph curves if no explicit init_preset dictionary was supplied
        settings["userGraph"] = {}

    return snap


def apply_sound_to_snapshot(
    snapshot: Dict[str, Any],
    sound_path: str,
    input_name: Optional[str] = None,
    module_id: Optional[str] = None,
    use_sound_dur: bool = False,
    *,
    share_unchanged: bool = False,
) -> Dict[str, Any]:
    """Apply a sound input. Folder jobs may share immutable session settings."""
    from pyo import sndinfo

    info = sndinfo(sound_path)
    if info is None:
        raise ValueError(f"Unsupported or unreadable audio file: {sound_path}")
    nsamps, dur, sr, chnls, _fmt, _bits = info

    snap = dict(snapshot) if share_unchanged else copy.deepcopy(snapshot)
    modules = snap.get("modules")
    if not modules:
        return snap

    source_ids = snap.get("source_ids") or [modules[0]["id"]]
    target_mod_id = module_id or snap.get("source_id") or source_ids[0]
    target_index = next((i for i, entry in enumerate(modules) if entry["id"] == target_mod_id), 0)
    mod_entry = modules[target_index]
    user_inputs = mod_entry.get("settings", {}).get("userInputs", {})
    if not user_inputs:
        raise ValueError(f"Module '{os.path.basename(mod_entry['module_path'])}' has no sound inputs.")

    audio_inputs = [name for name, slot in user_inputs.items() if slot.get('file_type') != 'json']
    if not audio_inputs or (input_name in user_inputs and input_name not in audio_inputs):
        raise ValueError(f"Module '{os.path.basename(mod_entry['module_path'])}' needs an audio input for this batch.")
    if share_unchanged:
        user_inputs = dict(user_inputs)
        modules = list(modules)
        modules[target_index] = dict(mod_entry, settings=dict(mod_entry["settings"], userInputs=user_inputs))
        snap["modules"] = modules
    target_inputs = [input_name] if input_name in audio_inputs else audio_inputs[:1]
    for name in target_inputs:
        slot = user_inputs[name].copy() if share_unchanged else user_inputs[name]
        user_inputs[name] = slot
        prev_off = float(slot.get("off" + name, 0.0) or 0.0)
        slot["path"] = os.path.abspath(sound_path)
        slot["mode"] = 0
        slot["sr" + name] = sr
        slot["dur" + name] = dur
        slot["nchnls" + name] = chnls
        slot["off" + name] = min(max(0.0, prev_off), max(0.0, dur))
        if slot.get("type") == "csampler":
            loop_in = list(slot.get("loopIn", [0.0, 0, 0, False, None, 1, 0.0, dur, None, None]))
            loop_out = list(slot.get("loopOut", [dur, 0, 0, False, None, 1, 0.0, dur, None, None]))
            loop_in[0] = 0.0
            if len(loop_in) >= 8:
                loop_in[6], loop_in[7] = 0.0, dur
            loop_out[0] = dur
            if len(loop_out) >= 8:
                loop_out[6], loop_out[7] = 0.0, dur
            slot["loopIn"] = loop_in
            slot["loopOut"] = loop_out

    if use_sound_dur and dur > 0:
        snap["output"] = dict(snap["output"], totalTime=float(dur))

    return snap


def _eval_normalized_curve(points: List[List[float]], u: float, curved: bool) -> float:
    if not points:
        return 0.0
    if u <= points[0][0]:
        return float(points[0][1])
    if u >= points[-1][0]:
        return float(points[-1][1])
    for i in range(len(points) - 1):
        x0, y0 = float(points[i][0]), float(points[i][1])
        x1, y1 = float(points[i + 1][0]), float(points[i + 1][1])
        if x0 <= u <= x1:
            dx = x1 - x0
            if dx <= 1e-12:
                return y1
            frac = (u - x0) / dx
            if curved:
                frac = (1.0 - math.cos(math.pi * frac)) * 0.5
            return y0 + (y1 - y0) * frac
    return float(points[-1][1])


def _slice_graph_entry(entry: Optional[Dict[str, Any]], u0: float, u1: float) -> Optional[Dict[str, Any]]:
    if not entry or "data" not in entry or not entry["data"]:
        return copy.deepcopy(entry)
    pts = sorted(([float(p[0]), float(p[1])] for p in entry["data"]), key=lambda p: p[0])
    curved = bool(entry.get("curved", False))
    span = max(1e-9, u1 - u0)

    if curved:
        # Sample curved segments densely so mid-segment cosine derivatives are preserved exactly.
        num_samples = 128
        sampled = []
        for i in range(num_samples + 1):
            frac = i / num_samples
            u = u0 + frac * span
            sampled.append([frac, _eval_normalized_curve(pts, u, True)])
        return {"data": sampled, "curved": False}

    y_start = _eval_normalized_curve(pts, u0, False)
    y_end = _eval_normalized_curve(pts, u1, False)
    sliced = [[0.0, y_start]]
    for x, y in pts:
        if u0 + 1e-9 < x < u1 - 1e-9:
            sliced.append([(x - u0) / span, y])
    sliced.append([1.0, y_end])
    return {"data": sliced, "curved": False}


def slice_snapshot_time_window(
    snapshot: Dict[str, Any],
    win_start: float,
    win_end: float,
    full_duration: float,
) -> Dict[str, Any]:
    """Create a self-contained snapshot covering `[win_start, win_end]` of `[0, full_duration]`."""
    snap = copy.deepcopy(snapshot)
    win_dur = max(0.001, win_end - win_start)
    u0 = max(0.0, min(1.0, win_start / max(1e-6, full_duration)))
    u1 = max(u0 + 1e-6, min(1.0, win_end / max(1e-6, full_duration)))

    out = snap["output"]
    base_offset = float(out.get("startOffset", 0.0) or 0.0)
    out["startOffset"] = 0.0
    out["totalTime"] = win_dur

    if out.get("userGraph"):
        out["userGraph"] = {
            k: _slice_graph_entry(v, u0, u1)
            for k, v in out["userGraph"].items()
            if v is not None
        }

    abs_advance = base_offset + win_start
    for mod in snap.get("modules", []):
        settings = mod.get("settings", {})
        if settings.get("userGraph"):
            settings["userGraph"] = {
                k: _slice_graph_entry(v, u0, u1)
                for k, v in settings["userGraph"].items()
                if v is not None
            }
        # Advance non-looping file tables / samplers if needed
        for name, info in settings.get("userInputs", {}).items():
            if info.get("mode", 0) != 0:
                continue
            dur_file = float(info.get("dur" + name, 0.0) or 0.0)
            if info.get("type") == "csampler" and int(info.get("loopMode", 1)) == 0 and dur_file > 0:
                loop_in = list(info.get("loopIn", [0.0, 0, 0]))
                if not loop_in[1]:  # static start point, non-looping
                    loop_in[0] = min(dur_file, float(loop_in[0]) + abs_advance)
                    info["loopIn"] = loop_in

    return snap


def has_active_master_plugins(snapshot: Dict[str, Any]) -> bool:
    plugins = snapshot.get("output", {}).get("plugins") or {}
    for entry in plugins.values():
        if not entry or entry[0] == "None":
            continue
        params = entry[1] if len(entry) > 1 else [0, 0, 0, 0]
        if len(params) >= 4 and int(params[3]) != 0:
            return True
    return False


def disjoint_output_branches(snapshot):
    """Find independent output routes without copying module settings or automation."""
    modules = snapshot.get("modules") or []
    out_conns = list(snapshot.get("output_connections") or [])
    if len(modules) < 2 or len(out_conns) < 2:
        return None

    connections = [tuple(edge) for edge in (snapshot.get("connections") or [])]
    source_ids = set(snapshot.get("source_ids") or [])
    muted_ids = set(snapshot.get("muted_ids") or [])
    mod_by_id = {m["id"]: m for m in modules}

    # Reachable from sources
    reachable = set(source_ids)
    changed = True
    while changed:
        changed = False
        for a, b in connections:
            if a in reachable and b not in reachable:
                reachable.add(b)
                changed = True

    audible_outputs = [oid for oid in out_conns if oid in reachable and oid in mod_by_id]
    if len(audible_outputs) < 2:
        return None

    branch_sets: List[Tuple[str, set]] = []
    for oid in audible_outputs:
        anc = {oid}
        stack = [oid]
        while stack:
            cur = stack.pop()
            for a, b in connections:
                if b == cur and a in reachable and a not in anc:
                    anc.add(a)
                    stack.append(a)
        if not (anc & source_ids):
            continue
        branch_sets.append((oid, anc))

    if len(branch_sets) < 2:
        return None

    # Check pairwise disjointness of ancestor node sets
    seen_nodes: set = set()
    for _oid, anc in branch_sets:
        if seen_nodes & anc:
            return None
        seen_nodes |= anc

    branches = []
    for idx, (oid, anc) in enumerate(branch_sets):
        mod_name = os.path.splitext(os.path.basename(mod_by_id[oid]["module_path"]))[0]
        branches.append((f"branch_{idx + 1}_{mod_name}", oid, anc, oid in muted_ids))
    return branches


def _branch_stem_path(output_path, label):
    root, extension = os.path.splitext(output_path)
    return f"{root}_{label}{extension}"


def extract_disjoint_output_branches(snapshot: Dict[str, Any]) -> Optional[List[Tuple[str, Dict[str, Any], bool]]]:
    """Return `(label, isolated_snapshot, is_muted)` for independent output branches."""
    routes = disjoint_output_branches(snapshot)
    if routes is None:
        return None

    branches = []
    for label, oid, anc, branch_muted in routes:
        b_mods = [module for module in snapshot["modules"] if module["id"] in anc]
        b_sources = [i for i in snapshot.get("source_ids", []) if i in anc]
        b_conns = [[a, b] for a, b in (snapshot.get("connections") or []) if a in anc and b in anc]
        b_muted = [i for i in (snapshot.get("muted_ids") or []) if i in anc and i != oid]

        b_snap = copy.deepcopy(dict(
            snapshot, modules=b_mods, source_ids=b_sources, source_id=b_sources[0], selected_id=oid,
            connections=b_conns, output_connections=[oid], muted_ids=b_muted,
            positions={k: v for k, v in (snapshot.get("positions") or {}).items() if k in anc},
            output=dict(snapshot["output"], plugins={}, userGraph={}, gainSlider=0.0),
        ))
        branches.append((label, b_snap, branch_muted))

    return branches


# ============================================================================
# Headless Worker Subprocess Implementation (pyo offline DSP without wx GUI)
# ============================================================================

class _MockGraphLine:
    def __init__(self, name: str, label: str, yrange: Tuple[float, float],
                 log: bool, size: int, total_time: float,
                 init_points: List[Tuple[float, float]],
                 slider: Any = None, suffix: str = "", curved: bool = False):
        self.name = name
        self.label = label
        self.yrange = (float(yrange[0]), float(yrange[1]))
        self.log = bool(log)
        self.size = int(size)
        self.slider = slider
        self.suffix = suffix
        self.curved = bool(curved)
        self._total_time = float(total_time)
        self.data = [[float(x), float(y)] for x, y in init_points]

    def apply_state(self, state: Optional[Dict[str, Any]], total_time: float):
        self._total_time = float(total_time)
        if not state or "data" not in state:
            return
        y0, y1 = self.yrange
        pts = []
        if self.log and y0 > 0 and y1 > 0:
            ly0, ly1 = math.log10(y0), math.log10(y1)
            for p in state["data"]:
                x = float(p[0]) * total_time
                y = math.pow(10.0, float(p[1]) * (ly1 - ly0) + ly0)
                pts.append([x, y])
        else:
            span = y1 - y0
            for p in state["data"]:
                x = float(p[0]) * total_time
                y = float(p[1]) * span + y0
                pts.append([x, y])
        if pts:
            pts[0][0] = 0.0
            pts[-1][0] = total_time
            self.data = pts
        self.curved = bool(state.get("curved", False))

    def getData(self):
        return [list(p) for p in self.data]

    def getCurved(self):
        return self.curved

    def getName(self):
        return self.name

    def getLabel(self):
        return self.label

    def getYrange(self):
        return self.yrange

    def getLog(self):
        return self.log


class _MockPlotter:
    def __init__(self, lines: List[_MockGraphLine]):
        self._lines = lines

    def getData(self):
        return self._lines


class _MockCursorPanel:
    def setTime(self, t):
        pass


class _MockGrapher:
    def __init__(self, lines: List[_MockGraphLine]):
        self.plotter = _MockPlotter(lines)
        self.cursorPanel = _MockCursorPanel()

    def getPlotter(self):
        return self.plotter

    def setTotalTime(self, total_time: float):
        pass


class _MockSlider:
    def __init__(self, name: str, mini: float, maxi: float, init: Any,
                 log: bool, play: int = 0, widget_type: str = "slider",
                 cname: Optional[str] = None):
        self.name = name
        self.cname = cname or name
        self.mini = float(mini)
        self.maxi = float(maxi)
        self.value = copy.deepcopy(init)
        self.log = bool(log)
        self.play = int(bool(play))
        self.widget_type = widget_type
        self.openSndCtrl = None
        self.OSCOut = None

    def getName(self):
        return self.name

    def getCName(self):
        return self.cname

    def getValue(self):
        return copy.deepcopy(self.value)

    def setValue(self, val):
        self.value = copy.deepcopy(val)

    def setOneValue(self, val, which):
        if isinstance(self.value, list) and 0 <= which < len(self.value):
            self.value[which] = val

    def getMinValue(self):
        return self.mini

    def getMaxValue(self):
        return self.maxi

    def getLog(self):
        return self.log

    def getPlay(self):
        return self.play

    def getRec(self):
        return 0

    def getWithMidi(self):
        return False

    def getMidiCtl(self):
        return None

    def getMidiChannel(self):
        return 1

    def getWithOSC(self):
        return False

    def getOpenSndCtrl(self):
        return ()

    def getPath(self):
        return ""


class _MockTogglePopup:
    def __init__(self, typ: str, name: str, value: Any, values: Optional[List[str]] = None):
        self.type = typ
        self.name = name
        self.values = list(values) if values else []
        self.value = value

    def getName(self):
        return self.name

    def getValue(self):
        if self.type == "popup":
            idx = int(self.value)
            if self.values:
                idx = max(0, min(len(self.values) - 1, idx))
            return idx
        return copy.deepcopy(self.value)

    def getLabel(self):
        if self.type == "popup" and self.values:
            return self.values[self.getValue()]
        return str(self.value)

    def getFullValue(self):
        return self.getValue(), self.getLabel()


class _MockSamplerFrame:
    def __init__(self, sliders: List[_MockSlider]):
        self.loopInSlider = sliders[0]
        self.loopOutSlider = sliders[1]
        self.loopXSlider = sliders[2]
        self.gainSlider = sliders[3]
        self.transpSlider = sliders[4]
        self.sliderlist = sliders


class _MockInputWidget:
    def __init__(self, name: str, kind: str, info: Dict[str, Any]):
        self.name = name
        self.kind = kind  # 'cfilein' | 'csampler'
        self.mode = int(info.get("mode", 0) or 0)
        # Live mic modes (1, 2, 3) when not connected to upstream are coerced to silence table if offline
        self.offset = float(info.get("off" + name, 0.0) or 0.0)
        dur = float(info.get("dur" + name, 1.0) or 1.0)
        self.sampler_info = {
            "loopMode": int(info.get("loopMode", 1)),
            "startFromLoop": int(info.get("startFromLoop", 0)),
            "xfadeshape": int(info.get("xfadeshape", 0)),
            "loopIn": self._clean_sampler_param(info.get("loopIn"), 0.0, 0.0, dur, True),
            "loopOut": self._clean_sampler_param(info.get("loopOut"), dur, 0.0, dur, True),
            "loopX": self._clean_sampler_param(info.get("loopX"), 1.0, 0.0, 50.0, False),
            "gain": self._clean_sampler_param(info.get("gain"), 0.0, -48.0, 18.0, False),
            "transp": self._clean_sampler_param(info.get("transp"), 0.0, -48.0, 48.0, False),
        }
        self._sliders = [
            _MockSlider(name, 0.0, max(dur, 0.001), self.sampler_info["loopIn"][0], False,
                        self.sampler_info["loopIn"][1], cname=name + "start"),
            _MockSlider(name, 0.0, max(dur, 0.001), self.sampler_info["loopOut"][0], False,
                        self.sampler_info["loopOut"][1], cname=name + "end"),
            _MockSlider(name, 0.0, 50.0, self.sampler_info["loopX"][0], False,
                        self.sampler_info["loopX"][1], cname=name + "xfade"),
            _MockSlider(name, -48.0, 18.0, self.sampler_info["gain"][0], False,
                        self.sampler_info["gain"][1], cname=name + "gain"),
            _MockSlider(name, -48.0, 48.0, self.sampler_info["transp"][0], False,
                        self.sampler_info["transp"][1], cname=name + "trans"),
        ]
        self._frame = _MockSamplerFrame(self._sliders)

    @staticmethod
    def _clean_sampler_param(raw: Any, default_val: float, mini: float, maxi: float, has_range: bool) -> List[Any]:
        if not isinstance(raw, (list, tuple)) or len(raw) < 2:
            val, play = default_val, 0
        else:
            val, play = float(raw[0]), int(bool(raw[1]))
        # Disable rec, midi, and OSC in headless offline workers
        if has_range:
            return [val, play, 0, False, None, 1, mini, maxi, None, None]
        return [val, play, 0, False, None, 1, None, None]

    def getName(self):
        return self.name

    def getMode(self):
        return self.mode

    def getOffset(self):
        return self.offset

    def getSamplerInfo(self):
        return self.sampler_info

    def getSamplerSliders(self):
        return self._sliders

    def getSamplerFrame(self):
        return self._frame


class _MockModuleInputs:
    def __init__(self, cfilein_list: List[_MockInputWidget]):
        self.cfileinList = cfilein_list

    def getCfileinList(self):
        return self.cfileinList

    def getCfileinFromName(self, name: str):
        for item in self.cfileinList:
            if item.name == name:
                return item
        return None


class _MockPlugin:
    def __init__(self, name: str, order: int, params: List[Any], states: List[Any]):
        self.name = name
        self.order = order
        specs = PLUGIN_SPECS[name]
        self.params = [
            float(params[0]) if len(params) > 0 else specs[0][3],
            float(params[1]) if len(params) > 1 else specs[1][3],
            float(params[2]) if len(params) > 2 else specs[2][3],
            int(params[3]) if len(params) > 3 else 1,
        ]
        self.knobs: List[_MockSlider] = []
        for idx in range(3):
            tmpl, mini, maxi, init, log = specs[idx]
            st = states[idx] if idx < len(states) and isinstance(states[idx], (list, tuple)) else [self.params[idx], 0, None, 1]
            # In Plugins.py, play state == 2 means Play automation (1 means Rec)
            play = 1 if (len(st) > 1 and st[1] == 2) else 0
            val = float(st[0]) if len(st) > 0 else init
            self.params[idx] = val
            self.knobs.append(_MockSlider(tmpl % order, mini, maxi, val, log, play, widget_type="plugin_knob"))

    def getName(self):
        return self.name

    def getParams(self):
        return list(self.params)

    def getKnobs(self):
        return self.knobs


class _WorkerProgressReporter:
    """Receives pyo offline Server time & RMS callbacks and emits throttled JSON events."""
    def __init__(self, job_id: str, total_time: float, nchnls: int, emit_fn: Callable[[Dict[str, Any]], None],
                 analysis_warmup=0.0, *, start_offset=0.0, replay_seconds=0.0, audio_phase="rendering"):
        self.job_id = job_id
        self.total_time = max(0.001, float(total_time))
        self.nchnls = int(nchnls)
        self.emit_fn = emit_fn
        self.last_emit = 0.0
        self.current_time = 0.0
        self.analysis_warmup = analysis_warmup
        self.start_offset = max(0.0, start_offset)
        self.replay_seconds = replay_seconds
        self.audio_phase = audio_phase
        self._offset_phase = "mixing" if audio_phase == "mixing" else "preparing"
        self._offset_detail = "Replaying branch warmup" if audio_phase == "mixing" else "Replaying to start offset"
        self._raw_rms = ()
        self._last_rms: List[float] = [0.0] * self.nchnls
        self.max_peak_amp = 0.0
        self._phase = None
        self._last_phase_emit = 0.0
        self._lock = threading.Lock()

    def stage(self, phase, detail, fraction=None):
        with self._lock:
            now = time.monotonic()
            if self._phase == (phase, detail) and now - self._last_phase_emit < 0.1 and fraction not in (0.0, 1.0):
                return
            self._phase = (phase, detail)
            self._last_phase_emit = now
            self.emit_fn({"type": "progress", "job_id": self.job_id, "phase": phase,
                          "detail": detail, "phase_fraction": fraction})

    def prepare(self, detail, fraction=None):
        self.stage("preparing", detail, fraction)

    def _audio_detail(self):
        if self.audio_phase == "mixing":
            return "Rendering master mix"
        if self.current_time < self.replay_seconds:
            return "Replaying earlier audio"
        return "Rendering audio"

    def begin_audio(self):
        if self.analysis_warmup:
            self.prepare("Analyzing spectral input", 0.0)
        elif self.start_offset:
            self.stage(self._offset_phase, self._offset_detail, 0.0)
        else:
            self.stage(self.audio_phase, self._audio_detail())

    def setTime(self, *args):
        if len(args) >= 4:
            seconds = args[0] * 3600 + args[1] * 60 + args[2] + args[3] * 0.001
            if seconds < self.analysis_warmup:
                self.prepare("Analyzing spectral input", seconds / self.analysis_warmup)
                return
            seconds -= self.analysis_warmup
            if seconds < self.start_offset:
                self.stage(self._offset_phase, self._offset_detail, seconds / self.start_offset)
                return
            self.current_time = seconds - self.start_offset
            now = time.monotonic()
            if now - self.last_emit >= 0.04:
                self.last_emit = now
                frac = min(1.0, self.current_time / self.total_time)
                event = {
                    "type": "progress",
                    "job_id": self.job_id,
                    "phase": self.audio_phase,
                    "detail": self._audio_detail(),
                    "time": round(self.current_time, 4),
                    "fraction": round(frac, 4),
                    "rms": self.last_rms[:self.nchnls],
                    "peak_db": round(amp_to_db(self.max_peak_amp), 2),
                }
                if 0 < self.replay_seconds < self.total_time:
                    if self.current_time < self.replay_seconds:
                        event["phase_fraction"] = self.current_time / self.replay_seconds
                    else:
                        event["phase_fraction"] = min(1.0, (self.current_time - self.replay_seconds)
                                                      / (self.total_time - self.replay_seconds))
                self.emit_fn(event)

    @property
    def last_rms(self) -> List[float]:
        raw = self._raw_rms
        if raw:
            self._last_rms = [float(a) if a > 0.0 else 0.0 for a in raw[:self.nchnls]]
            self._raw_rms = ()
        return self._last_rms

    @last_rms.setter
    def last_rms(self, vals: List[float]):
        self._raw_rms = ()
        self._last_rms = vals

    def setRms(self, *args):
        if not args:
            return
        self._raw_rms = args
        peak = self.max_peak_amp
        n = self.nchnls
        for a in args[:n]:
            # NaN > peak is False in IEEE 754, avoiding per-sample math.isnan overhead.
            if a > peak:
                peak = float(a)
        self.max_peak_amp = peak


def _check_func_points(func: List[Any], total_time: float) -> List[Tuple[float, float]]:
    pts = [(float(p[0]) * total_time, float(p[1])) for p in func]
    if pts:
        pts[0] = (0.0, pts[0][1])
        pts[-1] = (total_time, pts[-1][1])
    return pts


def _convert_gen_list(val: Any) -> List[Any]:
    def _parse_num(x):
        try:
            f = float(x)
            return int(f) if f.is_integer() else f
        except Exception:
            return float(x)

    if isinstance(val, (list, tuple)):
        return [_parse_num(x) for x in val]
    if isinstance(val, str):
        parts = val.split(", ") if ", " in val else val.split(" ")
        return [_parse_num(eval(p)) for p in parts if p.strip()]
    return [1]


class _HeadlessRenderWorker:
    """Persistent headless pyo offline server inside a worker subprocess."""

    def __init__(self, emit_fn: Callable[[Dict[str, Any]], None]):
        self.emit_fn = emit_fn
        import Resources.CeciliaLib as CeciliaLib
        import Resources.audio as audio_mod
        from pyo import Server

        self.CeciliaLib = CeciliaLib
        self.audio_mod = audio_mod

        # Silence GUI dialogs / deferred wx callbacks inside headless worker
        CeciliaLib.callAfter = lambda *a, **kw: None
        self._last_error: Optional[str] = None
        self._corpus_cache = None  # (path, mtime_ns, size, Corpus)

        def _capture_err(title, msg):
            self._last_error = f"{title}: {msg}"

        CeciliaLib.showErrorDialog = _capture_err
        CeciliaLib.resetControls = lambda: None
        CeciliaLib.setVar("useMidi", 0)
        CeciliaLib.setVar("automaticMidiBinding", 0)
        CeciliaLib.setVar("showSpectrum", 0)
        CeciliaLib.setVar("interface", None)

        # Create lightweight AudioServer shell backed by an offline pyo Server
        srv_shell = audio_mod.AudioServer.__new__(audio_mod.AudioServer)
        srv_shell.amp = 1.0
        srv_shell.server = Server(sr=44100, nchnls=2, buffersize=512, duplex=0, audio="offline")
        srv_shell.server.verbosity = 0
        srv_shell.ampCallable = None
        srv_shell.timeOpened = False
        srv_shell.recording = False
        srv_shell.withTimer = False
        srv_shell.withSpectrum = False
        srv_shell.runtimeModules = []
        srv_shell.output = None
        srv_shell.pluginObjs = [None] * audio_mod.NUM_OF_PLUGINS
        srv_shell.out = None
        srv_shell.spectrum = None
        srv_shell.moduleMuteSignals = {}
        srv_shell.pluginDict = {
            "Reverb": audio_mod.CeciliaReverbPlugin,
            "WGVerb": audio_mod.CeciliaWGReverbPlugin,
            "Filter": audio_mod.CeciliaFilterPlugin,
            "Para EQ": audio_mod.CeciliaEQPlugin,
            "Chorus": audio_mod.CeciliaChorusPlugin,
            "3 Bands EQ": audio_mod.CeciliaEQ3BPlugin,
            "Compress": audio_mod.CeciliaCompressPlugin,
            "Gate": audio_mod.CeciliaGatePlugin,
            "Disto": audio_mod.CeciliaDistoPlugin,
            "AmpMod": audio_mod.CeciliaAmpModPlugin,
            "Phaser": audio_mod.CeciliaPhaserPlugin,
            "Delay": audio_mod.CeciliaDelayPlugin,
            "Flange": audio_mod.CeciliaFlangePlugin,
            "Harmonizer": audio_mod.CeciliaHarmonizerPlugin,
            "Resonators": audio_mod.CeciliaResonatorsPlugin,
            "DeadReson": audio_mod.CeciliaDeadResonPlugin,
            "ChaosMod": audio_mod.CeciliaChaosModPlugin,
        }
        CeciliaLib.setVar("audioServer", srv_shell)
        self.srv_shell = srv_shell

    def _populate_module_state(self, instance, mod_entry: Dict[str, Any],
                               total_time: float, is_first: bool,
                               output_cfg: Dict[str, Any]):
        from .constants import POLY_CHORD_CHOICES
        from .Polyphony import HASEGAWA_POPUPS

        settings = mod_entry.get("settings", {})
        user_inputs_cfg = copy.deepcopy(settings.get("userInputs", {}))
        user_sliders_cfg = settings.get("userSliders", {})
        user_togs_cfg = settings.get("userTogglePopups", {})
        user_graph_cfg = settings.get("userGraph", {})

        cfilein_list: List[_MockInputWidget] = []
        user_samplers: List[_MockInputWidget] = []
        sampler_sliders: List[_MockSlider] = []
        user_sliders: List[_MockSlider] = []
        user_togs: List[_MockTogglePopup] = []
        graph_lines: List[_MockGraphLine] = []

        # 1. Inputs (cfilein / csampler)
        for w in instance.interface:
            wtype = w.get("type")
            if wtype in ("cfilein", "csampler"):
                name = w["name"]
                info = user_inputs_cfg.setdefault(name, {"type": wtype, "mode": 0, "path": "", "off" + name: 0.0})
                info.setdefault("type", wtype)
                info.setdefault("off" + name, 0.0)
                if w.get("optional"):
                    info["optional"] = True
                if w.get("file_only") or w.get("optional"):
                    info["mode"] = 0
                if w.get("file_type") == "json":
                    info.update(file_type="json", mode=0)
                    info["off" + name] = 0.0
                mock_in = _MockInputWidget(name, wtype, info)
                cfilein_list.append(mock_in)
                if wtype == "csampler":
                    user_samplers.append(mock_in)
                    sampler_sliders.extend(mock_in.getSamplerSliders())

        # 2. Sliders / Ranges / Splitters
        for w in instance.interface:
            wtype = w.get("type")
            if wtype in ("cslider", "crange", "csplitter"):
                name = w["name"]
                mini, maxi = float(w["min"]), float(w["max"])
                init = copy.deepcopy(w["init"])
                up = bool(w.get("up", False))
                log = w.get("rel", "lin") == "log" and mini != 0 and maxi != 0
                func = w.get("func")
                if wtype == "cslider":
                    init_play = 1 if (func is not None and not up) else 0
                    st = user_sliders_cfg.get(name)
                    val = st[0] if st else init
                    play = int(bool(st[1])) if (st and len(st) > 1 and not up) else init_play
                    sl = _MockSlider(name, mini, maxi, val, log, play, widget_type="slider")
                    user_sliders.append(sl)
                    if not up:
                        pts = _check_func_points(func if func is not None else [(0, init), (1, init)], total_time)
                        line = _MockGraphLine(name, w.get("label", name), (mini, maxi), log, 8192, total_time, pts, slider=sl)
                        if name in user_graph_cfg:
                            line.apply_state(user_graph_cfg[name], total_time)
                        graph_lines.append(line)
                elif wtype == "crange":
                    init_play = 1 if (func and (func[0] is not None or func[1] is not None) and not up) else 0
                    st = user_sliders_cfg.get(name)
                    val = list(st[0]) if st else list(init)
                    play = int(bool(st[1])) if (st and len(st) > 1 and not up) else init_play
                    sl = _MockSlider(name, mini, maxi, val, log, play, widget_type="range")
                    user_sliders.append(sl)
                    if not up:
                        for j, end in enumerate(("min", "max")):
                            f_sub = func[j] if (func and j < len(func) and func[j] is not None) else [(0, init[j]), (1, init[j])]
                            pts = _check_func_points(f_sub, total_time)
                            lbl = f"{w.get('label', name)} {end}"
                            line = _MockGraphLine(name, lbl, (mini, maxi), log, 8192, total_time, pts, slider=sl, suffix=end)
                            gkey = name + end
                            if gkey in user_graph_cfg:
                                line.apply_state(user_graph_cfg[gkey], total_time)
                            elif name in user_graph_cfg and j == 0:
                                line.apply_state(user_graph_cfg[name], total_time)
                            graph_lines.append(line)
                elif wtype == "csplitter":
                    st = user_sliders_cfg.get(name)
                    val = list(st[0]) if st else list(init)
                    sl = _MockSlider(name, mini, maxi, val, log, 0, widget_type="splitter")
                    user_sliders.append(sl)

        # Include sampler sliders in grapher (not in userSliders, which BaseModule._setWidgetValues maps to self._sliders)
        for ssl in sampler_sliders:
            pts = _check_func_points([(0, ssl.getValue()), (1, ssl.getValue())], total_time)
            line = _MockGraphLine(
                ssl.getCName(), ssl.getCName(), (ssl.getMinValue(), ssl.getMaxValue()),
                False, 8192, total_time, pts, slider=ssl, suffix="sampler"
            )
            if ssl.getCName() in user_graph_cfg:
                line.apply_state(user_graph_cfg[ssl.getCName()], total_time)
            graph_lines.append(line)

        # 3. Standalone cgraph widgets
        for w in instance.interface:
            if w.get("type") == "cgraph":
                name = w["name"]
                mini, maxi = float(w["min"]), float(w["max"])
                log = w.get("rel", "lin") == "log" and mini != 0 and maxi != 0
                pts = _check_func_points(w.get("func", [(0, mini), (1, mini)]), total_time)
                line = _MockGraphLine(
                    name, w.get("label", name), (mini, maxi), log,
                    int(w.get("size", 8192)), total_time, pts, curved=bool(w.get("curved", False))
                )
                if name in user_graph_cfg:
                    line.apply_state(user_graph_cfg[name], total_time)
                graph_lines.append(line)

        # 4. Toggles, Popups, Buttons, Gens, Poly
        for w in instance.interface:
            wtype = w.get("type")
            name = w["name"]
            if wtype == "cpopup":
                values = list(w.get("value", [""]))
                init_lbl = w.get("init", values[0])
                init_idx = values.index(init_lbl) if init_lbl in values else 0
                val = int(user_togs_cfg.get(name, init_idx))
                user_togs.append(_MockTogglePopup("popup", name, val, values))
            elif wtype == "ctoggle":
                val = int(user_togs_cfg.get(name, w.get("init", 0)))
                user_togs.append(_MockTogglePopup("toggle", name, val))
            elif wtype == "cbutton":
                user_togs.append(_MockTogglePopup("button", name, 0))
            elif wtype == "cgen":
                raw_val = user_togs_cfg.get(name, w.get("init", [1]))
                user_togs.append(_MockTogglePopup("gen", name, _convert_gen_list(raw_val)))
            elif wtype == "cpoly":
                minv, maxv = int(w.get("min", 1)), int(w.get("max", 10))
                voices = [str(v) for v in range(minv, maxv + 1)]
                init_v = str(w.get("init", voices[0]))
                init_v_idx = voices.index(init_v) if init_v in voices else 0
                num_name = name + "num"
                user_togs.append(_MockTogglePopup("popup", num_name, int(user_togs_cfg.get(num_name, init_v_idx)), voices))
                user_togs.append(_MockTogglePopup("popup", name, int(user_togs_cfg.get(name, 0)), POLY_CHORD_CHOICES))
                for key, _, choices, default in HASEGAWA_POPUPS:
                    popup_name = f'{name}_hasegawa_{key}'
                    index = int(user_togs_cfg.get(popup_name, choices.index(default)))
                    user_togs.append(_MockTogglePopup('popup', popup_name, index, choices))

        # 5. Shared post-processing plugin lines on first module's grapher
        mock_plugins = [None] * self.audio_mod.NUM_OF_PLUGINS
        if is_first:
            plugins_cfg = output_cfg.get("plugins") or {}
            fx_graphs = output_cfg.get("userGraph") or {}
            for order in range(self.audio_mod.NUM_OF_PLUGINS):
                entry = plugins_cfg.get(str(order))
                if not entry or entry[0] == "None" or entry[0] not in PLUGIN_SPECS:
                    mock_plugins[order] = None
                    continue
                pl_name = entry[0]
                params = entry[1] if len(entry) > 1 else [0, 0, 0, 1]
                states = entry[2] if len(entry) > 2 else []
                mpl = _MockPlugin(pl_name, order, params, states)
                mock_plugins[order] = mpl
                for knob in mpl.getKnobs():
                    pts = _check_func_points([(0, knob.getValue()), (1, knob.getValue())], total_time)
                    kline = _MockGraphLine(
                        knob.getName(), knob.getName(),
                        (knob.getMinValue(), knob.getMaxValue()),
                        knob.getLog(), 8192, total_time, pts, slider=knob
                    )
                    if knob.getName() in fx_graphs and fx_graphs[knob.getName()] is not None:
                        kline.apply_state(fx_graphs[knob.getName()], total_time)
                    graph_lines.append(kline)
            self.CeciliaLib.setVar("plugins", mock_plugins)

        instance.inputs = _MockModuleInputs(cfilein_list)
        instance.state["userInputs"] = user_inputs_cfg
        instance.state["userSamplers"] = user_samplers
        instance.state["samplerSliders"] = sampler_sliders
        instance.state["userSliders"] = user_sliders
        instance.state["userTogglePopups"] = user_togs
        instance.state["grapher"] = _MockGrapher(graph_lines)

    def render_snapshot(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        from .constants import AUDIO_FILE_FORMATS
        from .Session import ChainSession, instance_context, mix_signals
        from pyo import Fader, Interp, Mix, Record, Server, Sig, SigTo, sndinfo

        t0 = time.perf_counter()
        job_id = spec["job_id"]
        snapshot = spec["snapshot"]
        output_path = spec["output_path"]
        sr = int(spec["sr"])
        buffersize = int(spec["buffersize"])
        file_type = spec["audio_file_type"]
        fileformat = AUDIO_FILE_FORMATS.get(file_type, 0)
        sampletype = clamp_sampletype_for_format(fileformat, int(spec["samp_size"]))
        global_fade = float(spec.get("global_fade", 0.005))
        force_mix_voices = bool(spec.get("force_mix_voices", False))
        seed_offset = int(spec.get("seed_offset", 1))
        # Replay jobs use the same Python and numpy randomness as the reference.
        # Workers are isolated processes, so this cannot perturb the GUI RNG.
        random.seed(seed_offset)
        np.random.seed(seed_offset)
        raw_output = bool(spec.get("raw_output", False))

        out_cfg = snapshot["output"]
        total_time = float(spec.get("duration_override") or out_cfg["totalTime"])
        render_time = float(spec.get("render_duration", total_time))
        nchnls = int(spec.get("nchnls_override") or out_cfg["nchnls"])
        gain_db = float(out_cfg.get("gainSlider", 0.0))
        start_offset = float(out_cfg.get("startOffset", 0.0) or 0.0)

        reporter = _WorkerProgressReporter(job_id, render_time, nchnls, self.emit_fn, start_offset=start_offset,
                                           replay_seconds=int(spec.get("discard_frames", 0)) / sr)
        reporter.prepare("Starting audio engine")
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

        CeciliaLib = self.CeciliaLib
        CeciliaLib.setVar("sr", sr)
        CeciliaLib.setVar("nchnls", nchnls)
        CeciliaLib.setVar("bufferSize", str(buffersize))
        CeciliaLib.setVar("totalTime", total_time)
        CeciliaLib.setVar("globalFade", global_fade)
        CeciliaLib.setVar("startOffset", start_offset)
        CeciliaLib.setVar("audioFileType", file_type)
        CeciliaLib.setVar("sampSize", sampletype)
        CeciliaLib.setVar("outputFile", output_path)
        CeciliaLib.setVar("toDac", False)
        CeciliaLib.setVar("plugins", [None] * self.audio_mod.NUM_OF_PLUGINS)

        srv = self.srv_shell.server
        if srv.getIsBooted():
            srv.shutdown()
        # A reinitialized server retains its previous amplitude-ramp state.
        # Fresh DSP state is required for identical startup samples on replay.
        srv = Server(sr=sr, nchnls=nchnls, buffersize=buffersize, duplex=0, audio="offline")
        self.srv_shell.server = srv
        srv.verbosity = 0
        srv.boot()
        srv.globalseed = seed_offset

        master_output = bool(spec.get("master_output", True))
        public_output_path = output_path
        public_module_outputs = dict(spec.get("module_outputs", {}))
        module_outputs = dict(public_module_outputs)
        encode_public = fileformat != 0 or sampletype != 3
        scratch_dir = spec.get("scratch_dir") or os.path.dirname(os.path.abspath(output_path))
        if encode_public:
            output_path = os.path.join(scratch_dir, f"cec_float_{uuid.uuid4().hex}.wav")
            module_outputs = {mid: os.path.join(scratch_dir, f"cec_float_{uuid.uuid4().hex}.wav")
                              for mid in public_module_outputs}
        temp_dummy_out = None
        record_dest = output_path
        if not master_output or raw_output:
            temp_dummy_out = os.path.join(spec.get("scratch_dir", tempfile.gettempdir()), f"cec_dummy_{uuid.uuid4().hex[:8]}.wav")
            record_dest = temp_dummy_out

        srv._server.setTimeCallable(reporter)
        srv._server.setAmpCallable(reporter)
        srv.recordOptions(dur=render_time, filename=record_dest, fileformat=0, sampletype=3)
        self.srv_shell.setAmp(gain_db)

        # Build headless ChainSession
        chain = ChainSession()
        compiled_instances = []
        reporter.prepare("Reading module settings")
        for idx, mod_entry in enumerate(snapshot["modules"]):
            mod_path = mod_entry["module_path"]
            inst = self.srv_shell.compileModule(mod_path, bool(mod_entry.get("builtin", False)), mod_entry["id"])
            self._populate_module_state(inst, mod_entry, total_time, is_first=(idx == 0), output_cfg=out_cfg)
            compiled_instances.append(inst)

        chain.modules = compiled_instances
        chain.restore_routing(snapshot)
        CeciliaLib.session = chain

        self._last_error = None
        module_recorders = []
        signals = None
        output_signals = None
        try:
            instances = chain.active_modules()
            if not instances:
                raise RuntimeError("No active module connected to Output.")
            output_ids = spec.get("output_ids", chain.output_connections)
            selected_outputs = set(output_ids)
            active_ids = {instance.id for instance in instances}
            active_output_count = sum(1 for i in chain.output_connections if i in active_ids)
            routed_sources = {source for source, destination in chain.connections if destination in active_ids}
            signals = {}
            self.srv_shell._corpus_scratch_dir = scratch_dir
            manifest_paths = {
                p for inst in instances
                if (p := inst.state.get("userInputs", {}).get("manifest", {}).get("path"))
            }
            worker_indexes = None
            if self._corpus_cache is not None:
                c_path, c_mtime, c_size, c_obj = self._corpus_cache
                if c_path in manifest_paths:
                    try:
                        st = os.stat(c_path)
                        if (st.st_mtime_ns, st.st_size) == (c_mtime, c_size):
                            worker_indexes = {c_path: c_obj}
                        else:
                            self._corpus_cache = None
                    except OSError:
                        self._corpus_cache = None
                else:
                    self._corpus_cache = None
                    gc.collect()
            self.srv_shell._check_corpus_memory(instances, offline=True, budget=spec.get("memory_budget_bytes"),
                                                report=reporter.prepare, cached_indexes=worker_indexes)
            if len(manifest_paths) == 1:
                for inst in instances:
                    prepared = inst.state.get("_prepared_corpus")
                    if prepared is not None:
                        c_path, c_obj = prepared
                        try:
                            st = os.stat(c_path)
                            self._corpus_cache = (c_path, st.st_mtime_ns, st.st_size, c_obj)
                        except OSError:
                            pass
                        break
            self.srv_shell._plan_spectral_analysis(instances, reporter.prepare)
            analysis = self.srv_shell.analysis_warmup
            # Build the fade before its consumers. Creating it after an output
            # Sig makes that Sig read the previous DSP buffer's envelope.
            if global_fade > 0:
                self.srv_shell.globalamp = Fader(fadein=global_fade, fadeout=global_fade,
                                                dur=total_time).play(delay=analysis)
            reporter.analysis_warmup = analysis
            output_signals = {}
            self.srv_shell.moduleMuteSignals = {}
            self.srv_shell.runtimeModules = []
            for instance in instances:
                upstream = [signals[a] for a, b in chain.connections if b == instance.id and a in signals]
                instance.upstream = mix_signals(upstream) if upstream else None
                with instance_context(instance):
                    self.srv_shell.analysis_control_start = (instance.state['_analysis_ready']
                        if getattr(instance.module_class, 'spectral_buffer_input', None) else analysis)
                    current_mod = instance.module_class.__new__(instance.module_class)
                    instance.state["currentModule"] = current_mod
                    self.srv_shell.runtimeModules.append(current_mod)
                    # Seed 0 means clock-based randomness in live mode. Offline
                    # replay must instead use the job seed; explicit seeds stay intact.
                    current_mod.setGlobalSeed = lambda value, _seed=seed_offset: setattr(
                        srv, "globalseed", int(value) or _seed)
                    reporter.prepare(f"Preparing {instance.state['currentModuleName']}")
                    current_mod.reportPreparation = reporter.prepare
                    instance.module_class.__init__(current_mod)
                    current_mod._setWidgetValues()
                    mod_out = current_mod.out
                    mod_out_len = len(mod_out) if hasattr(mod_out, "__len__") else 1
                    processed = (
                        mod_out
                        if (len(instances) == 1 and not force_mix_voices and mod_out_len == nchnls)
                        else Mix(mod_out, voices=nchnls)
                    )
                    bypass = instance.upstream if upstream else Sig([0] * nchnls)
                    muted = int(instance.id in chain.muted_ids)
                    fade = SigTo(value=muted, time=0.02, init=muted)
                    self.srv_shell.moduleMuteSignals[instance.id] = fade
                    if instance.id in routed_sources:
                        signals[instance.id] = Interp(processed, bypass, fade)
                    if instance.id in selected_outputs:
                        output_bypass = bypass if active_output_count == 1 else processed * 0
                        output_signals[instance.id] = Interp(processed, output_bypass, fade)

                    if instance.id in module_outputs:
                        mod_out_path = module_outputs[instance.id]
                        os.makedirs(os.path.dirname(os.path.abspath(mod_out_path)), exist_ok=True)
                        mod_sig = processed
                        sig_len = len(mod_sig) if hasattr(mod_sig, "__len__") else 1
                        if sig_len != nchnls:
                            mod_sig = Mix(mod_sig, voices=nchnls)
                        if global_fade > 0.0:
                            mod_sig = mod_sig * self.srv_shell.globalamp
                        mod_rec = Record(
                            mod_sig,
                            filename=mod_out_path,
                            chnls=nchnls,
                            fileformat=0,
                            sampletype=3,
                            buffering=1,
                        )
                        if analysis:
                            mod_rec.play(delay=analysis)
                        module_recorders.append((instance.id, mod_out_path, mod_rec))

            reporter.prepare("Setting up output")
            self.srv_shell.analysis_control_start = analysis
            self.srv_shell.out = Sig(
                mix_signals([output_signals[i] for i in output_ids if i in output_signals])
            )
            with instance_context(chain.modules[0]):
                self.srv_shell._loadOutputPlugins()

            if global_fade > 0.0:
                if len(chain.modules) > 1:
                    self.srv_shell.output.mul = self.srv_shell.globalamp
                else:
                    self.srv_shell.out.mul = self.srv_shell.globalamp

            if raw_output:
                # Branch intermediates must precede the server's startup gain
                # ramp. That ramp, master gain and fades run once in the mixer.
                raw_rec = Record(self.srv_shell.output, filename=output_path,
                                 chnls=nchnls, fileformat=0,
                                 sampletype=3, buffering=1)
                module_recorders.append(("__branch__", output_path, raw_rec))

            if analysis:
                srv.startoffset = analysis + start_offset
                self.srv_shell._schedule_spectral_start()
            elif start_offset > 0.0:
                srv.startoffset = start_offset

            reporter.begin_audio()
            srv.start()
            reporter.stage("finalizing", "Finishing audio")
        finally:
            # pyo's MatrixPointer_base does not INCREF its backing NewMatrix_base.
            # Keep matrices alive until every PyoObject/ArithmeticDummy consumer
            # has been destroyed, then release the matrices before srv.shutdown().
            retained_matrices = [
                obj for obj in gc.get_objects()
                if issubclass(type(obj), self.audio_mod.PyoMatrixObject)
            ]
            if srv.getIsStarted():
                srv.stop()
            for _mid, _mpath, rec in module_recorders:
                try:
                    rec.stop()
                except Exception:
                    pass
            rec = None
            mod_rec = None
            raw_rec = None
            mod_sig = None
            module_recorders.clear()
            self.srv_shell.cleanup_module()
            processed = None
            mod_out = None
            output_bypass = None
            bypass = None
            fade = None
            current_mod = None
            for mapping in (output_signals, signals):
                if isinstance(mapping, dict):
                    for key in reversed(list(mapping)):
                        del mapping[key]
            output_signals = None
            signals = None
            upstream = None
            gc.collect()
            retained_matrices.clear()
            retained_matrices = None
            gc.collect()
            if srv.getIsBooted():
                srv.shutdown()

        # pyo Record runs during server warmup; the server's own file writer
        # starts afterward. Derive the actual buffer-rounded prefix from the
        # two recordings instead of rounding a requested offset ourselves.
        recorded_info = sndinfo(record_dest)
        recorded_frames = recorded_info[0] if recorded_info else 0
        warmup_frames = 0
        tap_paths = list(module_outputs.values()) + ([output_path] if raw_output else [])
        for path in tap_paths:
            tap_info = sndinfo(path)
            if tap_info:
                warmup_frames = max(warmup_frames, tap_info[0] - recorded_frames)

        if temp_dummy_out and os.path.exists(temp_dummy_out):
            try:
                os.remove(temp_dummy_out)
            except OSError:
                pass

        # pyo records complete DSP buffers, including a padded final buffer.
        # Trim every destination before reporting metadata or stitching chunks,
        # unless this is a float32 chunk intermediate that stitch_time_chunks
        # will read directly at its exact frame window.
        expected_frames = max(1, int(round(render_time * sr)))
        format_label = file_type.upper()
        has_raw_export = bool(raw_output and spec.get("raw_export_path"))
        if spec.get("skip_trim") and not encode_public and not raw_output:
            if master_output:
                m_info = recorded_info or sndinfo(output_path)
                if not m_info or m_info[0] < expected_frames:
                    raise RuntimeError(f"Incomplete render: {output_path} (expected {expected_frames} frames)")
            stem_discards = {}
            for mid, path in module_outputs.items():
                tap_info = sndinfo(path)
                tap_discard = max(0, tap_info[0] - recorded_frames) if tap_info else warmup_frames
                if not tap_info or tap_info[0] < expected_frames + tap_discard:
                    raise RuntimeError(f"Incomplete render: {path} (expected {expected_frames + tap_discard} frames)")
                stem_discards[mid] = tap_discard
            elapsed = time.perf_counter() - t0
            return {
                "type": "done",
                "job_id": job_id,
                "output_path": output_path if master_output else next(iter(module_outputs.values()), ""),
                "frames": expected_frames,
                "duration": expected_frames / float(sr),
                "peak_db": round(amp_to_db(reporter.max_peak_amp), 2) if master_output else -90.0,
                "elapsed": round(elapsed, 4),
                "master_output": master_output,
                "module_results": {},
                "stem_discards": stem_discards,
                "warmup_frames": warmup_frames,
                "analysis_warmup_frames": round(analysis * sr),
            }

        trim_jobs = []
        if master_output and not has_raw_export:
            # Raw branch intermediates retain warmup so master effects, fades
            # and the gain ramp can replay the same history as the serial graph.
            trim_jobs.append((
                None, output_path, expected_frames + (warmup_frames if raw_output else 0),
                fileformat, sampletype, 0, encode_public, public_output_path, False,
                f"Encoding master as {format_label}" if encode_public else "Writing rendered audio",
            ))
        for mid, path in module_outputs.items():
            tap_info = sndinfo(path)
            tap_discard = max(0, tap_info[0] - recorded_frames) if tap_info else warmup_frames
            trim_jobs.append((
                mid, path, expected_frames, fileformat, sampletype, tap_discard,
                encode_public, public_module_outputs[mid], False,
                f"Encoding stem as {format_label}" if encode_public else "Writing module stem",
            ))

        stem_peaks = {}
        master_raw_peak = None
        cpu_count = preparation_workers()
        if (len(trim_jobs) >= 2 and cpu_count > 1
                and _disjoint_path_groups((item[1], item[7]) for item in trim_jobs)):
            workers = min(len(trim_jobs), 4, cpu_count)
            trim_fracs = [0.0] * len(trim_jobs)
            frac_lock = threading.Lock()
            batch_detail = (f"Encoding {len(trim_jobs)} outputs as {format_label}" if encode_public
                            else f"Writing {len(trim_jobs)} rendered outputs")

            def _run_trim(idx, item):
                mid_key, src_p, nframes, ffmt, stype, discard, reenc, dst_p, keep, _ = item

                def _prog(f):
                    with frac_lock:
                        trim_fracs[idx] = f
                        avg = sum(trim_fracs) / len(trim_fracs)
                    reporter.stage("finalizing", batch_detail, avg)

                return mid_key, self._trim_audio_file(
                    src_p, sr, nchnls, nframes, ffmt, stype, discard_frames=discard,
                    force_reencode=reenc, output_path=dst_p, keep_source=keep, progress=_prog)

            with concurrent.futures.ThreadPoolExecutor(max_workers=workers,
                                                       thread_name_prefix="Cecilia stem finalize") as pool:
                futures = [pool.submit(_run_trim, idx, item) for idx, item in enumerate(trim_jobs)]
                for future in futures:
                    mid_key, peak_val = future.result()
                    if mid_key is None:
                        master_raw_peak = peak_val
                    else:
                        stem_peaks[mid_key] = peak_val
        else:
            for item in trim_jobs:
                mid_key, src_p, nframes, ffmt, stype, discard, reenc, dst_p, keep, detail = item
                peak_val = self._trim_audio_file(
                    src_p, sr, nchnls, nframes, ffmt, stype, discard_frames=discard,
                    force_reencode=reenc, output_path=dst_p, keep_source=keep,
                    progress=partial(reporter.stage, "finalizing", detail))
                if mid_key is None:
                    master_raw_peak = peak_val
                else:
                    stem_peaks[mid_key] = peak_val

        if has_raw_export:
            public_format = AUDIO_FILE_FORMATS.get(spec["export_audio_file_type"], 0)
            public_sampletype = clamp_sampletype_for_format(public_format, spec["export_samp_size"])
            if master_output:
                # Single-pass read writing both the warmup-preserving intermediate
                # and the trimmed branch stem simultaneously.
                self._trim_and_export_branch(
                    output_path, sr, expected_frames, warmup_frames,
                    fileformat, sampletype, public_output_path,
                    public_format, public_sampletype, spec["raw_export_path"],
                    progress=partial(reporter.stage, "finalizing", "Writing branch stem"),
                )
            else:
                self._trim_audio_file(output_path, sr, nchnls, expected_frames, public_format,
                                      public_sampletype, discard_frames=warmup_frames,
                                      force_reencode=True, output_path=spec["raw_export_path"], keep_source=True,
                                      progress=partial(reporter.stage, "finalizing", "Writing branch stem"))

        output_path = public_output_path
        module_outputs = public_module_outputs
        lossless_format = file_type.lower() in {"wav", "wave", "aif", "aiff", "aifc", "au", "sd2", "caf", "flac"}
        need_peak_scan = []
        existing_stems = []
        for mid, mpath in module_outputs.items():
            if os.path.isfile(mpath):
                existing_stems.append((mid, mpath))
                if not (lossless_format and stem_peaks.get(mid) is not None):
                    need_peak_scan.append((mid, mpath))

        scanned_peaks = {}
        if len(need_peak_scan) >= 2 and cpu_count > 1:
            from .AudioFileIO import audio_peak
            p_workers = min(len(need_peak_scan), 4, cpu_count)
            with concurrent.futures.ThreadPoolExecutor(max_workers=p_workers,
                                                       thread_name_prefix="Cecilia stem peak") as ppool:
                pfuts = [(mid, ppool.submit(audio_peak, mpath)) for mid, mpath in need_peak_scan]
                for mid, fut in pfuts:
                    scanned_peaks[mid] = fut.result()
        elif need_peak_scan:
            from .AudioFileIO import audio_peak
            for mid, mpath in need_peak_scan:
                scanned_peaks[mid] = audio_peak(
                    mpath, progress=partial(reporter.stage, "finalizing", "Measuring stem peak"))

        module_results = {}
        for mid, mpath in existing_stems:
            minfo = sndinfo(mpath)
            mframes = minfo[0] if minfo else 0
            mdur = minfo[1] if minfo else total_time
            inline_peak = stem_peaks.get(mid) if lossless_format else None
            if inline_peak is not None:
                m_peak = round(amp_to_db(inline_peak), 2)
                if sampletype in (0, 1, 2):
                    m_peak = min(m_peak, 0.0)
            else:
                m_peak = round(amp_to_db(scanned_peaks[mid]), 2)
            module_results[mid] = {
                "path": mpath,
                "frames": mframes,
                "duration": mdur,
                "peak_db": m_peak,
                "raw_peak_amp": inline_peak if inline_peak is not None else scanned_peaks.get(mid),
            }

        info = sndinfo(output_path) if master_output else None
        frames = info[0] if info else 0
        actual_dur = info[1] if info else total_time
        master_peak = round(amp_to_db(reporter.max_peak_amp), 2) if master_output else (
            max((res["peak_db"] for res in module_results.values()), default=-90.0)
        )
        if master_output and sampletype in (0, 1, 2):
            master_peak = min(master_peak, 0.0)
        elapsed = time.perf_counter() - t0
        return {
            "type": "done",
            "job_id": job_id,
            "output_path": output_path if master_output else (
                next(iter(module_outputs.values()), "")
            ),
            "frames": frames,
            "duration": actual_dur,
            "peak_db": master_peak,
            "raw_peak_amp": master_raw_peak,
            "elapsed": round(elapsed, 4),
            "master_output": master_output,
            "module_results": module_results,
            "warmup_frames": warmup_frames,
            "analysis_warmup_frames": round(analysis*sr),
        }

    def _trim_and_export_branch(self, path, sr, expected_frames, warmup_frames,
                                master_format, master_sampletype, master_destination,
                                stem_format, stem_sampletype, stem_destination, progress=None):
        from .AudioFileIO import AudioReader, AudioWriter, encoding_temp_prefix

        total_master = expected_frames + warmup_frames
        with AudioReader(path) as source:
            info = source.info
            if info.frames < total_master:
                raise RuntimeError(f"Incomplete render: {path} (expected {total_master} frames)")
            if progress is not None:
                progress(0.0)
            m_fd, m_tmp = tempfile.mkstemp(prefix=encoding_temp_prefix(master_destination), suffix=".tmp",
                                           dir=os.path.dirname(os.path.abspath(master_destination)))
            os.close(m_fd)
            s_fd, s_tmp = tempfile.mkstemp(prefix=encoding_temp_prefix(stem_destination), suffix=".tmp",
                                           dir=os.path.dirname(os.path.abspath(stem_destination)))
            os.close(s_fd)
            try:
                with AudioWriter(m_tmp, sr, info.channels, total_master, master_format, master_sampletype) as m_out, \
                     AudioWriter(s_tmp, sr, info.channels, expected_frames, stem_format, stem_sampletype) as s_out:
                    pos = 0
                    for block in source.blocks(0, total_master, reuse_buffer=True):
                        n = len(block)
                        m_out.write(block)
                        end = pos + n
                        if end > warmup_frames:
                            lo = max(0, warmup_frames - pos)
                            s_out.write(block[lo:])
                        pos = end
                        if progress is not None:
                            progress(pos / total_master)
                os.replace(m_tmp, master_destination)
                os.replace(s_tmp, stem_destination)
            finally:
                for tmp in (m_tmp, s_tmp):
                    if os.path.exists(tmp):
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
        if os.path.abspath(master_destination) != os.path.abspath(path) and os.path.exists(path):
            os.remove(path)

    def _trim_audio_file(self, path, sr, nchnls, frames, fileformat, sampletype,
                         discard_frames=0, force_reencode=False, output_path=None, keep_source=False, progress=None):
        from .AudioFileIO import AudioReader, AudioWriter, encoding_temp_prefix

        destination = output_path or path
        with AudioReader(path) as source:
            info = source.info
            _check_intermediate_audio(path, info, sr, nchnls, frames + discard_frames)
            if info.frames == frames and not discard_frames and not force_reencode and destination == path:
                # Native float WAV can bypass AudioWriter. Check every sample
                # here too, including channels the server meter may miss.
                from .AudioFileIO import audio_peak
                return audio_peak(path, progress=progress)
            if progress is not None:
                progress(0.0)
            fd, temporary = tempfile.mkstemp(prefix=encoding_temp_prefix(destination), suffix=".tmp",
                                             dir=os.path.dirname(os.path.abspath(destination)))
            os.close(fd)
            peak_amp = 0.0
            try:
                with AudioWriter(temporary, sr, info.channels, frames, fileformat, sampletype) as target:
                    for block in source.blocks(discard_frames, frames, reuse_buffer=True):
                        if block.size:
                            blk_peak = max(abs(float(block.min())), abs(float(block.max())))
                            if blk_peak > peak_amp:
                                peak_amp = blk_peak
                        target.write(block)
                        if progress is not None:
                            progress(target.written / frames)
                os.replace(temporary, destination)
            finally:
                if os.path.exists(temporary):
                    os.remove(temporary)
        if destination != path and not keep_source:
            os.remove(path)
        return peak_amp

    def stitch_time_chunks(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        """Stitch overlap-crossfaded time chunks into final output file with exact sample alignment."""
        from .constants import AUDIO_FILE_FORMATS

        t0 = time.perf_counter()
        job_id = spec["job_id"]
        chunks = spec["chunks"]
        output_path = spec["output_path"]
        sr = int(spec["sr"])
        nchnls = int(spec["nchnls"])
        total_frames = int(spec["total_frames"])
        xfade_frames = int(spec["xfade_frames"])
        xfade_shape = spec.get("crossfade_shape", "cosine")
        global_fade = float(spec.get("global_fade", 0.005))
        file_type = spec["audio_file_type"]
        fileformat = AUDIO_FILE_FORMATS.get(file_type, 0)
        sampletype = clamp_sampletype_for_format(fileformat, int(spec["samp_size"]))

        from contextlib import ExitStack
        from .AudioFileIO import AudioReader, AudioWriter, BLOCK_SAMPLES, encoding_temp_prefix

        defer_replace = bool(spec.get("defer_replace", False))
        reporter = _WorkerProgressReporter(job_id, total_frames / sr, nchnls, self.emit_fn)
        detail = spec.get("progress_detail", "Stitching chunks")
        reporter.stage("stitching", detail, 0.0)
        peak_amp = 0.0
        fade_samps = min(total_frames // 2, int(round(global_fade * sr)))
        if xfade_frames > 0:
            u = np.arange(xfade_frames, dtype=np.float64) / max(1, xfade_frames - 1)
            if xfade_shape == "equal_power":
                w_out_raw, w_in_raw = np.cos(0.5 * np.pi * u), np.sin(0.5 * np.pi * u)
                denom = w_out_raw + w_in_raw
                xfade_in = (w_in_raw / denom)[:, None]
                xfade_out = (w_out_raw / denom)[:, None]
            else:
                cos_u = np.cos(np.pi * u)
                xfade_in = (0.5 * (1.0 - cos_u))[:, None]
                xfade_out = (0.5 * (1.0 + cos_u))[:, None]
        else:
            xfade_in = xfade_out = None
        parent = spec.get("staging_dir") or os.path.dirname(os.path.abspath(output_path))
        os.makedirs(parent, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=encoding_temp_prefix(output_path), suffix=".tmp", dir=parent)
        os.close(fd)
        committed = False
        try:
            with ExitStack() as stack:
                # Auto can point every window at the same full-length recording.
                readers = {path: stack.enter_context(AudioReader(path))
                           for path in dict.fromkeys(c["path"] for c in chunks)}
                for chunk in chunks:
                    path = chunk["path"]
                    required = int(chunk["discard_frames"]) + int(chunk["b_frame"]) - int(chunk["a_frame"])
                    _check_intermediate_audio(path, readers[path].info, sr, nchnls, required)
                writer = stack.enter_context(AudioWriter(temporary, sr, nchnls, total_frames,
                                                         fileformat, sampletype))
                block_frames = max(1, BLOCK_SAMPLES // nchnls)
                accum_buf = np.empty((block_frames, nchnls), dtype=np.float64)
                for start in range(0, total_frames, block_frames):
                    stop = min(total_frames, start + block_frames)
                    accum = accum_buf[:stop - start]
                    accum.fill(0.0)
                    for idx, cinfo in enumerate(chunks):
                        a, b = int(cinfo["a_frame"]), int(cinfo["b_frame"])
                        lo, hi = max(start, a), min(stop, b)
                        if lo >= hi:
                            continue
                        reader = readers[cinfo["path"]]
                        offset = int(cinfo["discard_frames"]) + lo-a
                        reader.seek(offset)
                        seg = reader.read(hi - lo)
                        if xfade_frames > 0 and b - a >= xfade_frames:
                            rel_lo = lo - a
                            rel_hi = hi - a
                            if idx > 0 and rel_lo < xfade_frames:
                                end_in = min(rel_hi, xfade_frames)
                                seg[:end_in - rel_lo] *= xfade_in[rel_lo:end_in]
                            if idx < len(chunks) - 1:
                                out_start = b - a - xfade_frames
                                if rel_hi > out_start:
                                    beg_out = max(rel_lo, out_start)
                                    seg[beg_out - rel_lo:rel_hi - rel_lo] *= xfade_out[beg_out - out_start:rel_hi - out_start]
                        accum[lo-start:hi-start] += seg
                    if fade_samps > 1 and (start < fade_samps or stop > total_frames - fade_samps):
                        positions = np.arange(start, stop)
                        weights = np.minimum(1.0, np.minimum(positions, total_frames-1-positions)/(fade_samps-1))
                        accum *= weights[:, None]
                    if accum.size:
                        blk_peak = max(abs(float(accum.min())), abs(float(accum.max())))
                        if blk_peak > peak_amp:
                            peak_amp = blk_peak
                    writer.write(accum)
                    reporter.stage("stitching", detail, writer.written / total_frames)
            if not defer_replace:
                os.replace(temporary, output_path)
            committed = True
        finally:
            if not committed and os.path.exists(temporary):
                try:
                    os.remove(temporary)
                except OSError:
                    pass

        elapsed = time.perf_counter() - t0
        result = {
            "type": "done",
            "job_id": job_id,
            "output_path": output_path,
            "frames": total_frames,
            "duration": total_frames / float(sr),
            "peak_db": round(amp_to_db(peak_amp), 2),
            "raw_peak_amp": peak_amp,
            "elapsed": round(elapsed, 4),
        }
        if defer_replace:
            result["staged_path"] = temporary
        return result

    def mix_and_master_branches(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        """Mix rendered parallel chain branches (0.707 multi-cable rule) and run optional master plugins."""
        from .constants import AUDIO_FILE_FORMATS
        from .Session import ChainSession, instance_context
        from pyo import Fader, Server, Sig, SfPlayer, sndinfo

        t0 = time.perf_counter()
        job_id = spec["job_id"]
        branch_files: List[Optional[str]] = spec["branch_files"]
        total_cables = int(spec["total_cables"])
        snapshot = spec["snapshot"]
        output_path = spec["output_path"]
        sr = int(spec["sr"])
        nchnls = int(spec["nchnls"])
        buffersize = int(spec["buffersize"])
        total_time = float(spec["total_time"])
        global_fade = float(spec.get("global_fade", 0.005))
        file_type = spec["audio_file_type"]
        fileformat = AUDIO_FILE_FORMATS.get(file_type, 0)
        sampletype = clamp_sampletype_for_format(fileformat, int(spec["samp_size"]))
        gain_db = float(snapshot["output"].get("gainSlider", 0.0))
        cable_gain = 0.707 if total_cables > 1 else 1.0

        total_frames = max(1, int(round(total_time * sr)))
        warmup_frames = int(spec.get("warmup_frames", 0))
        analysis = int(spec.get('analysis_warmup_frames', 0))/sr
        warmup_seconds = warmup_frames / sr
        reporter = _WorkerProgressReporter(job_id, total_time, nchnls, self.emit_fn,
                                           start_offset=warmup_seconds, audio_phase="mixing")
        self.srv_shell.analysis_warmup = self.srv_shell.analysis_control_start = analysis
        self.srv_shell.analysis_readers = []
        srv = self.srv_shell.server

        temp_mixed_wav = None
        rendered_path = None
        stem_reader = None
        master_ok = False
        try:
            from contextlib import ExitStack
            from .AudioFileIO import AudioReader, AudioWriter, BLOCK_SAMPLES
            os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
            fd, temp_mixed_wav = tempfile.mkstemp(prefix="cec_branch_mix_", suffix=".wav", dir=spec.get("scratch_dir"))
            os.close(fd)
            length = total_frames + warmup_frames
            reporter.stage("mixing", "Combining branches", 0.0)
            with ExitStack() as stack:
                readers = []
                for path in branch_files:
                    if path is None:  # Explicitly muted cable.
                        continue
                    reader = stack.enter_context(AudioReader(path))
                    _check_intermediate_audio(path, reader.info, sr, nchnls, length)
                    readers.append(reader)
                writer = stack.enter_context(AudioWriter(temp_mixed_wav, sr, nchnls, length))
                block_frames = max(1, BLOCK_SAMPLES // nchnls)
                mixed_buf = np.empty((block_frames, nchnls), dtype=np.float64)
                for start in range(0, length, block_frames):
                    count = min(length-start, block_frames)
                    mixed = mixed_buf[:count]
                    mixed.fill(0.0)
                    for reader in readers:
                        mixed += reader.read(count)
                    if cable_gain != 1.0:
                        mixed *= cable_gain
                    writer.write(mixed)
                    reporter.stage("mixing", "Combining branches", writer.written / length)

            reporter.stage("mixing", "Setting up master effects")
            CeciliaLib = self.CeciliaLib
            CeciliaLib.setVar("sr", sr)
            CeciliaLib.setVar("nchnls", nchnls)
            CeciliaLib.setVar("bufferSize", str(buffersize))
            CeciliaLib.setVar("totalTime", total_time)
            CeciliaLib.setVar("globalFade", global_fade)
            CeciliaLib.setVar("startOffset", 0.0)
            CeciliaLib.setVar("outputFile", output_path)
            CeciliaLib.setVar("toDac", False)

            if srv.getIsBooted():
                srv.shutdown()
            srv = Server(sr=sr, nchnls=nchnls, buffersize=buffersize, duplex=0, audio="offline")
            self.srv_shell.server = srv
            srv.verbosity = 0
            srv.boot()
            srv._server.setTimeCallable(reporter)
            srv._server.setAmpCallable(reporter)
            rendered_path = os.path.join(spec.get("scratch_dir") or os.path.dirname(os.path.abspath(output_path)),
                                         f"cec_master_{uuid.uuid4().hex}.wav")
            srv.recordOptions(dur=total_time, filename=rendered_path, fileformat=0, sampletype=3)
            self.srv_shell.setAmp(gain_db)

            first_mod = snapshot["modules"][0]
            inst = self.srv_shell.compileModule(first_mod["module_path"], bool(first_mod.get("builtin", False)), first_mod["id"])
            self._populate_module_state(inst, first_mod, total_time, is_first=True, output_cfg=snapshot["output"])
            chain = ChainSession()
            chain.modules = [inst]
            CeciliaLib.session = chain

            if global_fade > 0:
                self.srv_shell.globalamp = Fader(fadein=global_fade, fadeout=global_fade,
                                                dur=total_time).play(delay=analysis)
            stem_reader = SfPlayer(temp_mixed_wav, speed=1, loop=False, interp=1).play()
            self.srv_shell.out = Sig(stem_reader)
            with instance_context(inst):
                self.srv_shell._loadOutputPlugins()
            if global_fade > 0.0:
                self.srv_shell.output.mul = self.srv_shell.globalamp
            if warmup_frames:
                srv.startoffset = warmup_seconds
            reporter.begin_audio()
            srv.start()
            reporter.stage("finalizing", "Finishing master mix")
            peak_amp = reporter.max_peak_amp
            master_ok = True
        finally:
            if srv.getIsStarted():
                try:
                    srv.stop()
                except Exception:
                    pass
            stem_reader = None
            try:
                self.srv_shell.cleanup_module()
            except Exception:
                pass
            self.srv_shell.out = None
            self.srv_shell.output = None
            self.srv_shell.globalamp = None
            gc.collect()
            if srv.getIsBooted():
                srv.shutdown()
            if temp_mixed_wav and os.path.exists(temp_mixed_wav):
                try:
                    os.remove(temp_mixed_wav)
                except OSError:
                    pass
            if not master_ok and rendered_path and os.path.exists(rendered_path):
                try:
                    os.remove(rendered_path)
                except OSError:
                    pass

        self._trim_audio_file(rendered_path, sr, nchnls, total_frames, fileformat, sampletype,
                              force_reencode=(fileformat != 0 or sampletype != 3), output_path=output_path,
                              progress=partial(reporter.stage, "finalizing", f"Writing master {file_type.upper()}"))
        info = sndinfo(output_path)
        frames = info[0] if info else total_frames
        elapsed = time.perf_counter() - t0
        return {
            "type": "done",
            "job_id": job_id,
            "output_path": output_path,
            "frames": frames,
            "duration": frames / float(sr),
            "peak_db": min(0.0, round(amp_to_db(peak_amp), 2)) if sampletype in (0, 1, 2)
                       else round(amp_to_db(peak_amp), 2),
            "elapsed": round(elapsed, 4),
        }


def worker_main(argv: Optional[List[str]] = None) -> int:
    """Entrypoint for persistent headless offline worker subprocess."""
    def emit(payload: Dict[str, Any]):
        sys.stderr.write(EVENT_PREFIX + json.dumps(payload, allow_nan=False) + "\n")
        sys.stderr.flush()

    try:
        worker = _HeadlessRenderWorker(emit)
    except Exception as exc:
        emit({"type": "fatal", "error": str(exc), "traceback": traceback.format_exc()})
        return 1

    emit({"type": "ready"})

    for raw_line in sys.stdin:
        if raw_line.isspace():
            continue
        try:
            msg = json.loads(raw_line)
        except Exception as exc:
            emit({"type": "error", "job_id": "", "error": f"Invalid JSON command: {exc}"})
            continue
        finally:
            del raw_line

        cmd = msg.get("cmd")
        if cmd == "quit":
            break
        job_id = msg.get("spec", {}).get("job_id", "")
        res = None
        try:
            if cmd == "render":
                with preparation_worker_scope(msg["spec"].get("preparation_workers", 1)), \
                     prep_cache_scope(msg["spec"].get("prep_cache_dir"),
                                      leader_workers=msg["spec"].get("prep_leader_workers", 1)):
                    res = worker.render_snapshot(msg["spec"])
                emit(res)
            elif cmd == "stitch":
                res = worker.stitch_time_chunks(msg["spec"])
                emit(res)
            elif cmd == "mix_branches":
                res = worker.mix_and_master_branches(msg["spec"])
                emit(res)
            else:
                emit({"type": "error", "job_id": job_id, "error": f"Unknown worker cmd: {cmd}"})
        except Exception as exc:
            emit({
                "type": "error",
                "job_id": job_id,
                "error": str(exc),
                "user_facing": isinstance(exc, (MemoryError, ValueError, OSError)),
                "traceback": traceback.format_exc(),
            })
        finally:
            res = None
            del msg
            if getattr(worker.CeciliaLib, "session", None) is not None:
                worker.CeciliaLib.session.clear(reset_history=True)
            gc.collect()

    return 0


# ============================================================================
# Multithreaded Worker Subprocess Pool & OfflineRenderManager
# ============================================================================

class _SubprocessWorkerHandle:
    """Thread-safe wrapper around a persistent headless worker subprocess."""

    def __init__(self, worker_index: int):
        self.worker_index = worker_index
        self._proc: Optional[subprocess.Popen] = None
        self._events: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self._lock = threading.Lock()
        self._shutdown_lock = threading.RLock()
        self._reader_threads = []
        self._closed = False
        self._start()

    def _build_cmd(self) -> Tuple[List[str], str, Dict[str, str]]:
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["CECILIA_OFFLINE_WORKER"] = "1"
        env["PYO_GUI_WX"] = "0"
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = project_root + (os.pathsep + existing_pp if existing_pp else "")
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--offline-worker"]
        else:
            cmd = [sys.executable, "-m", "Resources.OfflineRender", "--worker"]
        return cmd, project_root, env

    def _start(self):
        cmd, cwd, env = self._build_cmd()
        self._proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._reader_threads = []
        try:
            for reader in (self._read_stdout, self._read_stderr):
                thread = threading.Thread(target=reader, daemon=True)
                thread.start()
                self._reader_threads.append(thread)
            try:
                msg = self._events.get(timeout=15.0)
            except queue.Empty as error:
                raise RuntimeError("Offline worker timed out during initialization.") from error
            if msg.get("type") != "ready":
                detail = msg.get("error") or msg.get("stderr") or "Missing ready event."
                raise RuntimeError(f"Offline worker failed to initialize: {detail}\n{msg.get('traceback', '')}")
        except Exception:
            # A failed constructor never reaches the pool's list of handles.
            self._stop_process()
            raise

    def _read_stdout(self):
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            for _line in proc.stdout:
                pass
        except Exception:
            pass

    def _read_stderr(self):
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        stderr_tail: List[str] = []
        try:
            for line in proc.stderr:
                if line.startswith(EVENT_PREFIX):
                    payload_str = line[len(EVENT_PREFIX):].strip()
                    try:
                        self._events.put(json.loads(payload_str))
                    except Exception:
                        pass
                else:
                    stripped = line.strip()
                    if stripped and not stripped.startswith("Pyo "):
                        stderr_tail.append(stripped)
                        if len(stderr_tail) > 25:
                            stderr_tail.pop(0)
        except Exception:
            pass
        finally:
            self._events.put({"type": "eof", "stderr": "\n".join(stderr_tail)})

    def execute(
        self,
        cmd: str,
        spec: Dict[str, Any],
        cancel_event: threading.Event,
        on_progress: Optional[Callable[[int, Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            if self._closed or cancel_event.is_set():
                raise InterruptedError("Render cancelled.")
            if self._proc is None or self._proc.poll() is not None:
                self._close_pipes()
                self._events = queue.Queue()
                self._start()

            assert self._proc is not None and self._proc.stdin is not None
            self._proc.stdin.write(json.dumps({"cmd": cmd, "spec": spec}, allow_nan=False))
            self._proc.stdin.write("\n")
            self._proc.stdin.flush()

            last_memory_check = 0.0
            while True:
                now = time.monotonic()
                memory_limit = getattr(self, "memory_limit_bytes", None)
                if memory_limit and now-last_memory_check >= 0.1:
                    from .RenderMemory import process_rss
                    shared_usage = getattr(self, 'shared_memory_usage', None)
                    resident = shared_usage() if shared_usage else process_rss(self._proc.pid)
                    last_memory_check = now
                    if resident is not None and resident > memory_limit:
                        self._stop_process()
                        scope = "Offline workers exceeded the shared render memory budget " if shared_usage else "Offline worker exceeded its memory budget "
                        raise MemoryError(scope +
                                          f"({resident/1024**3:.1f} GiB resident; "
                                          f"limit {memory_limit/1024**3:.1f} GiB). "
                                          "Use fewer workers, reduce input length/channel count, "
                                          "or increase the render RAM budget if memory is available.")
                if cancel_event.is_set():
                    self.terminate()
                    raise InterruptedError("Render cancelled.")
                try:
                    ev = self._events.get(timeout=0.05)
                except queue.Empty:
                    continue

                etype = ev.get("type")
                if etype == "progress":
                    if on_progress is not None:
                        try:
                            on_progress(self.worker_index, ev)
                        except Exception:
                            # This command is still in flight. Its completion
                            # must never satisfy a subsequent request.
                            self._stop_process()
                            raise
                elif etype == "done":
                    return ev
                elif etype == "error":
                    detail = ev.get("error", "Unknown render error")
                    tb = "" if ev.get("user_facing") else ev.get("traceback", "")
                    raise _WorkerRenderError(detail, details=tb)
                elif etype == "eof":
                    self._stop_process()
                    if cancel_event.is_set():
                        raise InterruptedError("Render cancelled.")
                    extra = ev.get("stderr", "")
                    raise RuntimeError(f"Offline worker exited unexpectedly. {extra}".strip())

    def _close_pipes(self):
        proc = self._proc
        if proc is None:
            return
        for thread in self._reader_threads:
            thread.join(timeout=1.0)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()

    def terminate(self):
        with self._shutdown_lock:
            self._closed = True
            self._stop_process()

    def _stop_process(self):
        """Discard a failed command and allow the same pool slot to restart."""
        with self._shutdown_lock:
            proc = self._proc
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    try:
                        proc.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                except ProcessLookupError:
                    proc.wait()
            self._close_pipes()

    def close(self):
        with self._shutdown_lock:
            self._closed = True
            proc = self._proc
            if proc is not None and proc.poll() is None:
                try:
                    if proc.stdin:
                        proc.stdin.write('{"cmd": "quit"}\n')
                        proc.stdin.flush()
                    proc.wait(timeout=1.0)
                except Exception:
                    self.terminate()
            self._close_pipes()


class _WorkerPool:
    """Pool of persistent `_SubprocessWorkerHandle` driven by a `ThreadPoolExecutor`."""

    def __init__(self, max_workers: int):
        self.max_workers = max(1, int(max_workers))
        self.executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=self.max_workers, thread_name_prefix="CeciliaOfflineWorker"
        )
        self._available: "queue.Queue[_SubprocessWorkerHandle]" = queue.Queue()
        self._all_handles: List[_SubprocessWorkerHandle] = []
        self._active_handles = set()
        self._handles_lock = threading.Lock()
        self._memory_lock = threading.Lock()
        self._memory_cache = (0.0, 0, ())
        self._next_idx = 0
        self._shutting_down = False

    def _shared_memory_usage(self, caller):
        """Count all live pool processes; choose one active victim if over budget.

        A worker may use idle peers' allowance. Selecting the largest active
        worker avoids several concurrent guard loops killing every worker for
        the same aggregate overage. Idle resident memory is included too.
        """
        from .RenderMemory import process_rss
        with self._memory_lock:
            with self._handles_lock:
                handles = list(self._all_handles)
                active = set(self._active_handles)
            now = time.monotonic()
            state_key = (len(handles), len(active))
            cached_ts, cached_total, cached_key = self._memory_cache
            if (cached_key == state_key and now - cached_ts < 0.08
                    and cached_total <= self.memory_limit_bytes):
                return cached_total
            residents = {}
            for handle in handles:
                proc = getattr(handle, '_proc', None)
                if proc is not None and proc.poll() is None:
                    resident = process_rss(proc.pid)
                    if resident is not None:
                        residents[handle] = resident
            total = sum(residents.values())
            if total <= self.memory_limit_bytes:
                self._memory_cache = (now, total, state_key)
                return total
            self._memory_cache = (0.0, 0, ())
            candidates = [handle for handle in residents if handle in active]
            victim = max(candidates, key=residents.get, default=None)
            return total if caller is victim else 0

    def _acquire(self, cancel_event: threading.Event) -> _SubprocessWorkerHandle:
        if cancel_event.is_set() or self._shutting_down:
            raise InterruptedError("Render cancelled.")
        try:
            return self._available.get_nowait()
        except queue.Empty:
            pass

        with self._handles_lock:
            if len(self._all_handles) < self.max_workers:
                idx = self._next_idx
                self._next_idx += 1
            else:
                idx = None

        if idx is not None:
            handle = _SubprocessWorkerHandle(idx)
            with self._handles_lock:
                self._all_handles.append(handle)
                cancelled = self._shutting_down or cancel_event.is_set()
            if cancelled:
                handle.terminate()
                raise InterruptedError("Render cancelled.")
            return handle

        while not cancel_event.is_set() and not self._shutting_down:
            try:
                return self._available.get(timeout=0.05)
            except queue.Empty:
                continue
        raise InterruptedError("Render cancelled.")

    def _release(self, handle: _SubprocessWorkerHandle):
        if not self._shutting_down and not handle._closed:
            self._available.put(handle)

    def submit_task(
        self,
        cmd: str,
        spec: Dict[str, Any],
        cancel_event: threading.Event,
        on_progress: Optional[Callable[[int, Dict[str, Any]], None]] = None,
        on_worker_start: Optional[Callable[[int], None]] = None,
        on_worker_end: Optional[Callable[[int], None]] = None,
    ) -> concurrent.futures.Future:
        def _task():
            reservations = getattr(self, 'memory_reservations', None)
            amount = None
            handle = None
            try:
                if reservations is not None:
                    from .RenderMemory import estimate_snapshot_memory, MIB
                    default_est = 32 * MIB if cmd == 'stitch' else 256 * MIB
                    estimate = spec.get('memory_estimate_bytes', default_est)
                    if cmd == 'render' and 'memory_estimate_bytes' not in spec:
                        estimate = estimate_snapshot_memory(spec['snapshot'],
                            int(spec.get('nchnls_override') or spec['snapshot']['output']['nchnls']), spec.get('sr'))
                    amount = reservations.acquire(estimate, cancel_event)
                handle = self._acquire(cancel_event)
                with self._handles_lock:
                    self._active_handles.add(handle)
                if on_worker_start:
                    on_worker_start(handle.worker_index)
                handle.memory_limit_bytes = getattr(self, "memory_limit_bytes", None)
                if handle.memory_limit_bytes:
                    handle.shared_memory_usage = lambda: self._shared_memory_usage(handle)
                return handle.execute(cmd, spec, cancel_event, on_progress=on_progress)
            finally:
                try:
                    if handle is not None:
                        with self._handles_lock:
                            self._active_handles.discard(handle)
                        if on_worker_end:
                            on_worker_end(handle.worker_index)
                finally:
                    if handle is not None:
                        self._release(handle)
                    if amount is not None:
                        reservations.release(amount)

        return self.executor.submit(_task)

    def cancel_all(self):
        self._shutting_down = True
        with self._handles_lock:
            handles = list(self._all_handles)
        for h in handles:
            h.terminate()
        self.executor.shutdown(wait=False, cancel_futures=True)

    def shutdown(self):
        self._shutting_down = True
        with self._handles_lock:
            handles = list(self._all_handles)
        for h in handles:
            h.close()
        self.executor.shutdown(wait=True)


class OfflineRenderManager:
    """High-level multithreaded offline render coordinator.

    Supports:
      - Multi-job parallel batch/queue rendering across `settings.num_threads` workers
      - Single-render multithreaded acceleration:
          * Parallel disjoint chain branch rendering (+ optional per-branch stem export)
          * Overlap-crossfaded time-chunked rendering across `settings.num_threads` workers
      - Non-blocking background execution, live progress/ETA/VU callbacks, and instant cancel.
    """

    def __init__(
        self,
        settings: RenderSettings,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_job_update: Optional[Callable[[int, RenderJob], None]] = None,
        on_vu: Optional[Callable[[List[float], float], None]] = None,
        on_complete: Optional[Callable[[RenderSummary], None]] = None,
    ):
        self.settings = copy.deepcopy(settings)
        self.on_progress = on_progress
        self.on_job_update = on_job_update
        self.on_vu = on_vu
        self.on_complete = on_complete

        self.cancel_event = threading.Event()
        self._pool: Optional[_WorkerPool] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._running = False
        self._temp_dirs: List[str] = []

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self, jobs: List[RenderJob]):
        self._start(jobs, self._run_coordinator)

    def _start(self, jobs, target):
        with self._lock:
            if self._running:
                raise RuntimeError("Offline render is already running.")
            self._running = True
            self.cancel_event.clear()
        self._thread = threading.Thread(
            target=target, args=(jobs,), daemon=True, name="CeciliaOfflineCoordinator"
        )
        try:
            self._thread.start()
        except Exception:
            self._running = False
            raise

    def run_blocking(self, jobs: List[RenderJob]) -> RenderSummary:
        # A per-run future keeps callbacks intact across reuse and wakes the
        # caller even when a notification or the coordinator raises.
        result = concurrent.futures.Future()

        def run(batch):
            try:
                result.set_result(self._run_coordinator(batch))
            except BaseException as exc:
                result.set_exception(exc)

        self._start(jobs, run)
        return result.result()

    def cancel(self):
        with self._lock:
            self.cancel_event.set()
            pool = self._pool
        if pool is not None:
            pool.cancel_all()

    def _make_temp_dir(self, parent=None) -> str:
        d = tempfile.mkdtemp(prefix="cecilia5_offline_", dir=parent)
        with self._lock:
            self._temp_dirs.append(d)
        return d

    def _cleanup_temps(self, directories=None):
        # A terminated worker cannot run its own finally block. All of its
        # scratch files live in directories unique to this manager. Never
        # infer ownership from a destination name shared by other renders.
        with self._lock:
            dirs = list(self._temp_dirs if directories is None else directories)
        removed = set()
        for directory in dirs:
            shutil.rmtree(directory, ignore_errors=True)
            if not os.path.lexists(directory):
                removed.add(directory)
        # Retry any busy directories at pool shutdown.
        with self._lock:
            self._temp_dirs = [d for d in self._temp_dirs if d not in removed]

    def _chunk_count(self, duration, workers):
        crossfade = max(0.01, float(self.settings.crossfade))
        return max(2, min(workers, int(duration / max(1.5, 2.0 * crossfade + 0.5))))

    def _requested_strategy(self, job: RenderJob, num_jobs: int) -> str:
        """Select execution strategy for a job: 'single', 'branches', or 'chunks'."""
        threads = max(1, self.settings.num_threads)
        mode = self.settings.accel_mode

        if job.module_outputs:
            total_dur = float(job.duration_override or job.snapshot["output"]["totalTime"])
            if mode == "chunks" or (mode == "auto" and total_dur >= max(self.settings.chunk_min_dur, 4.0)):
                min_seg = max(1.0, 2.0 * self.settings.crossfade + 0.5)
                return "chunks" if total_dur >= min_seg * 2 else "single"
            return "single"

        if job.export_stems or self.settings.export_stems:
            if disjoint_output_branches(job.snapshot) is not None:
                return "branches"

        if threads <= 1 or mode == "single":
            return "single"

        # When running a multi-job batch that already saturates threads, prefer exact single-pass per job
        # unless user explicitly requested 'branches' or 'chunks'.
        if mode == "auto" and num_jobs >= threads:
            return "single"

        total_dur = float(job.duration_override or job.snapshot["output"]["totalTime"])
        can_branch = disjoint_output_branches(job.snapshot) is not None

        if mode == "branches":
            return "branches" if can_branch else "single"
        if mode == "chunks":
            min_seg = max(1.0, 2.0 * self.settings.crossfade + 0.5)
            return "chunks" if total_dur >= min_seg * 2 else "single"

        # mode == 'auto'
        if can_branch:
            return "branches"
        if total_dur >= max(self.settings.chunk_min_dur, 4.0):
            return "chunks"
        return "single"

    def _choose_single_strategy(self, job: RenderJob, num_jobs: int) -> str:
        return self._render_plan(job, num_jobs)[0]

    def _render_plan(self, job, num_jobs, *, workers=None):
        """Return the DSP strategy and number of windows for the final mix."""
        strategy = self._requested_strategy(job, num_jobs)
        threads = max(1, self.settings.num_threads)
        if workers is None:
            workers = threads
        auto = self.settings.accel_mode == "auto"
        if auto and workers == 1 and not (job.export_stems or self.settings.export_stems):
            return "single", 1
        # Disjoint branches have their own mix order and gain staging.
        if strategy != "chunks":
            return strategy, 1

        output = job.snapshot["output"]
        duration = float(job.duration_override or output["totalTime"])
        windows = self._chunk_count(duration, workers)
        if not auto:
            return strategy, windows

        # Every replay processes the prefix from the origin. For k chunks
        # the discarded prefixes alone sum to (k-1)/2 complete timelines.
        offset = float(output.get("startOffset") or 0)
        replay = (windows - 1) * (duration / 2 + offset + max(0.01, self.settings.crossfade) / 2)
        channels = int(self.settings.nchnls or output["nchnls"])
        scratch_bytes = round(duration * self.settings.sr) * channels * 4
        memory_limited = workers < self._chunk_count(duration, threads)
        if (num_jobs > 1 or job.module_outputs or replay >= duration
                or scratch_bytes >= AUTO_SCRATCH_LIMIT or memory_limited):
            return "single", windows
        for module in job.snapshot.get("modules", ()):
            path = os.fspath(module.get("module_path", "")).replace("\\", "/")
            category = os.path.basename(os.path.dirname(path))
            if category in ("Mosaique", "Spectral", "Synthesis") or os.path.basename(path) in (
                    "UltimateGrainer.c5", "Convolve.c5", "ConvolutionReverb.c5"):
                return "single", windows
        return "chunks", windows

    def _run_coordinator(self, jobs: List[RenderJob]):
        t_start = time.perf_counter()
        from .MosaiqueMemory import has_corpus_modules
        from .RenderMemory import (render_memory_budget, estimate_snapshot_memory,
                                   worker_limit, batch_worker_limit, process_rss, MemoryReservations, WORKER_BASE_BYTES,
                                   audio_info_cache_scope)
        total_jobs = len(jobs)
        # RenderJob objects can be retried. Never normalize the previous
        # attempt's stem paths or carry its failure into a successful retry.
        for job in jobs:
            job.status = "Queued"
            job.progress = job.elapsed = job.rendered_duration = 0.0
            job.peak_db = job.error = job.error_details = None
            job.module_results = {}
            job.stem_paths = []
        pool = None
        checking_inputs = True
        memory_budget = memory_worker_limit = None
        memory_estimates = []
        memory_errors = {}
        idle_worker = {"active": False, "label": "Idle", "fraction": 0.0}
        worker_states = {0: dict(idle_worker)}
        job_progress = [0.0] * total_jobs
        normalization_steps = {}
        audio_started = None
        max_peak_db: Optional[float] = None
        prep_cache_dir: Optional[str] = None
        state_lock = threading.Lock()

        def emit_overall():
            if not self.on_progress:
                return
            with state_lock:
                overall_frac = sum(job_progress) / max(1, total_jobs)
                done_cnt = sum(1 for j in jobs if j.status == "Done")
                now = time.perf_counter()
                elapsed = now - t_start
                workers_copy = [dict(worker) for worker in worker_states.values()]
                phases = {worker.get("phase") for worker in workers_copy if worker["active"]}
                statuses = {job.status for job in jobs}
                if self.cancel_event.is_set():
                    phase = "Cancelling"
                elif checking_inputs:
                    phase = "Checking inputs"
                elif "rendering" in phases:
                    phase = "Rendering"
                elif "preparing" in phases:
                    phase = "Preparing audio"
                elif "finalizing" in phases:
                    phase = "Finalizing audio"
                else:
                    phase = next((status for status in ("Stitching chunks", "Mixing branches", "Normalizing")
                                  if status in statuses), None)
                    if phase is None:
                        waiting = any(status == "Queued" or status.startswith("Preparing") for status in statuses)
                        phase = "Preparing audio" if waiting else "Finalizing audio"
                eta = None
                if phase == "Rendering" and "preparing" not in phases and audio_started is not None and overall_frac > 0.02:
                    eta = (now - audio_started) * (1.0 - overall_frac) / overall_frac
                peak_copy = max_peak_db
                detail, step_fraction = "", None
                if phase == "Normalizing" and normalization_steps:
                    if len(normalization_steps) == 1:
                        detail, step_fraction = next(iter(normalization_steps.values()))
                    else:
                        detail = f"{len(normalization_steps)} jobs"
            self.on_progress({
                "phase": phase,
                "detail": detail,
                "phase_fraction": step_fraction,
                "overall_fraction": min(1.0, max(0.0, overall_frac)),
                "completed_jobs": done_cnt,
                "total_jobs": total_jobs,
                "elapsed": elapsed,
                "eta": eta,
                "peak_db": peak_copy,
                "workers": workers_copy,
                "memory_worker_limit": memory_worker_limit,
                "memory_budget_bytes": memory_budget,
                "memory_estimate_bytes": max(memory_estimates, default=0),
            })

        def set_worker_active(widx: int, label: str, *, part="", phase="preparing", detail="Preparing audio",
                              phase_fraction=None):
            with state_lock:
                worker_states[widx] = {"active": True, "label": label, "fraction": 0.0,
                                       "part": part, "phase": phase, "detail": detail,
                                       "phase_fraction": phase_fraction}
            emit_overall()

        def set_worker_idle(widx: int):
            with state_lock:
                worker_states[widx] = dict(idle_worker)
            emit_overall()

        def notify_job(idx: int):
            if self.on_job_update:
                self.on_job_update(idx, jobs[idx])
            emit_overall()

        def handle_render_progress(job_idx, render_status, part, fractions, index, ceiling, worker_idx, ev):
            nonlocal audio_started, max_peak_db
            job = jobs[job_idx]
            phase = ev.get("phase", "rendering")
            rms = ev.get("rms", [])
            pdb = ev.get("peak_db")
            with state_lock:
                if phase != "preparing":
                    fraction = 1.0 if phase == "finalizing" else float(ev.get("fraction", 0.0))
                    fractions[index] = max(fractions[index], fraction)
                    job_progress[job_idx] = ceiling * sum(fractions) / len(fractions)
                    job.progress = job_progress[job_idx]
                started_rendering = phase == "rendering" and job.status.startswith("Preparing")
                if started_rendering:
                    job.status = render_status
                    if audio_started is None:
                        audio_started = time.perf_counter()
                worker_states[worker_idx] = {
                    "active": True,
                    "label": job.title,
                    "part": part,
                    "phase": phase,
                    "detail": ev.get("detail", "Rendering audio"),
                    "fraction": fractions[index],
                    "phase_fraction": ev.get("phase_fraction"),
                }
                if pdb is not None and pdb > -89.9:
                    if max_peak_db is None or pdb > max_peak_db:
                        max_peak_db = pdb
            if self.on_vu and rms:
                self.on_vu(rms, pdb if pdb is not None else -90.0)
            if started_rendering:
                notify_job(job_idx)
            else:
                emit_overall()

        def execute_job(job_idx: int, job: RenderJob):
            nonlocal max_peak_db
            if self.cancel_event.is_set():
                job.status = "Cancelled"
                notify_job(job_idx)
                return

            j_t0 = time.perf_counter()
            strategy, windows = plans[job_idx]
            total_dur = float(job.duration_override or job.snapshot["output"]["totalTime"])
            nchnls = int(self.settings.nchnls or job.snapshot["output"]["nchnls"])
            sr = int(self.settings.sr)
            buffersize = int(self.settings.buffersize)

            if job_idx in memory_errors:
                job.status = "Error"
                job.error = memory_errors[job_idx]
                job.elapsed = time.perf_counter() - j_t0
                notify_job(job_idx)
                return

            if memory_estimates[job_idx] > memory_budget and not rss_monitoring_available:
                job.status = "Error"
                job.error = ("Offline input tables exceed the render memory budget "
                             f"(estimated {memory_estimates[job_idx]/1024**3:.1f} GiB; "
                             f"budget {memory_budget/1024**3:.1f} GiB). "
                             "Resident-memory monitoring is unavailable on this system, "
                             "so an oversized estimate cannot be tried safely. "
                             "Reduce input length or channel count before rendering.")
                job.elapsed = time.perf_counter() - j_t0
                notify_job(job_idx)
                return

            render_status = f"Rendering ({strategy})" if strategy != "single" else "Rendering"
            job.status = f"Preparing ({strategy})" if strategy != "single" else "Preparing audio"
            notify_job(job_idx)

            headroom = max(0, memory_budget - memory_estimates[job_idx])
            helper_workers = min(preflight_workers, 1 + headroom // WORKER_BASE_BYTES)
            concurrent_jobs = total_jobs > 1 and num_threads > 1
            concurrent_renders = concurrent_jobs or (strategy != "single" and num_threads > 1)
            render_helpers = 1 if concurrent_renders else helper_workers
            nonlocal prep_cache_dir
            if total_jobs > 1 or strategy != "single":
                with state_lock:
                    if prep_cache_dir is None:
                        prep_cache_dir = self._make_temp_dir()

            job_dirs = []
            render_futures = []

            def job_directory(parent=None):
                directory = self._make_temp_dir(parent)
                job_dirs.append(directory)
                return directory

            def submit_render(spec, fractions, index=0, part="", ceiling=0.98):
                # Chunk and branch workers compile the same active graph.
                # Reuse its estimate so they do not all scan the corpus index
                # in the coordinator before acquiring their reservations. Only
                # an isolated render can reserve headroom for extra helpers.
                spec["memory_estimate_bytes"] = (memory_estimates[job_idx]
                                                 + (render_helpers - 1) * WORKER_BASE_BYTES)
                spec["memory_budget_bytes"] = memory_budget
                spec["preparation_workers"] = render_helpers
                if prep_cache_dir is not None:
                    spec["prep_cache_dir"] = prep_cache_dir
                    spec["prep_leader_workers"] = min(4, render_helpers)
                future = pool.submit_task(
                    "render", spec, self.cancel_event,
                    on_progress=lambda widx, ev: handle_render_progress(
                        job_idx, render_status, part, fractions, index, ceiling, widx, ev),
                    on_worker_start=lambda widx: set_worker_active(widx, job.title, part=part),
                    on_worker_end=set_worker_idle,
                )
                render_futures.append(future)
                return future

            def submit_output(command, spec, phase, detail):
                def on_progress(widx, event):
                    step = event.get("phase_fraction")
                    set_worker_active(widx, job.title, phase=event.get("phase", phase),
                                      detail=event.get("detail", detail),
                                      phase_fraction=event.get("fraction") if step is None else step)

                return pool.submit_task(
                    command, spec, self.cancel_event, on_progress=on_progress,
                    on_worker_start=lambda widx: set_worker_active(widx, job.title, phase=phase, detail=detail),
                    on_worker_end=set_worker_idle,
                )

            staged = {}
            want_normalize = job.normalize or self.settings.normalize
            from .constants import AUDIO_FILE_FORMATS
            target_fmt_code = AUDIO_FILE_FORMATS.get(self.settings.audio_file_type, 0)
            target_st_code = clamp_sampletype_for_format(target_fmt_code, int(self.settings.samp_size))
            float_lossless = (
                target_st_code in (3, 4)
                and self.settings.audio_file_type.lower() in {"wav", "wave", "aif", "aiff", "aifc", "au", "caf"}
            )
            # Stage non-float normalized renders as unclipped 32-bit float WAV so
            # normalization scales full-headroom audio before integer/lossy encoding.
            stage_float_for_norm = want_normalize and not float_lossless
            stage_file_type = "wav" if stage_float_for_norm else self.settings.audio_file_type
            stage_samp_size = 3 if stage_float_for_norm else self.settings.samp_size

            def destination(path):
                # Float WAV can be opened directly by pyo. Keep previous files
                # intact through worker failure, cancellation and normalization.
                if path not in staged:
                    parent = os.path.dirname(os.path.abspath(path))
                    os.makedirs(parent, exist_ok=True)
                    base = os.path.basename(path)
                    if stage_float_for_norm and not base.lower().endswith(".wav"):
                        base += ".wav"
                    staged[path] = os.path.join(job_directory(parent), base)
                return staged[path]

            try:
                outputs = ([job.output_path] if job.master_output else []) + list(job.module_outputs.values())
                branches = disjoint_output_branches(job.snapshot) if strategy == "branches" else None
                want_stems = job.export_stems or self.settings.export_stems
                if branches and want_stems:
                    outputs.extend(_branch_stem_path(job.output_path, label)
                                   for label, _, _, muted in branches if not muted)
                if not outputs:
                    raise ValueError("No render outputs selected.")
                if not _disjoint_path_groups((path,) for path in outputs):
                    raise ValueError("Master and stem destinations must be distinct.")
                if strategy == "single" and windows == 1:
                    spec = {
                        "job_id": job.job_id,
                        "snapshot": job.snapshot,
                        "output_path": destination(job.output_path) if job.master_output else job.output_path,
                        "duration_override": total_dur,
                        "nchnls_override": nchnls,
                        "sr": sr,
                        "buffersize": buffersize,
                        "audio_file_type": stage_file_type,
                        "samp_size": stage_samp_size,
                        "global_fade": self.settings.global_fade,
                        "master_output": job.master_output,
                        "scratch_dir": job_directory(),
                        "module_outputs": {mid: destination(path) for mid, path in job.module_outputs.items()},
                    }
                    res = submit_render(spec, [0.0]).result()
                    job.module_results = res.get("module_results", {})
                    for mid, info in job.module_results.items():
                        info["path"] = job.module_outputs[mid]
                    job.stem_paths = [info["path"] for info in job.module_results.values()]

                elif strategy == "branches":
                    assert branches is not None
                    tmp_dir = job_directory()

                    sub_fracs = [0.0] * len(branches)

                    branch_futures = []
                    branch_files: List[Optional[str]] = [None] * len(branches)
                    # Every worker replays the same graph and exports its own
                    # output node. Serialize one shared snapshot into each worker.
                    output = dict(job.snapshot["output"], plugins={}, userGraph={}, gainSlider=0.0)
                    context_snapshot = dict(job.snapshot, output=output)
                    for b_i, (b_lbl, output_id, _, b_muted) in enumerate(branches):
                        if b_muted:
                            sub_fracs[b_i] = 1.0
                            continue
                        export_path = None
                        if want_stems:
                            export_path = _branch_stem_path(job.output_path, b_lbl)
                            job.stem_paths.append(export_path)
                        stem_path = os.path.join(tmp_dir, f"{b_lbl}.wav")
                        branch_files[b_i] = stem_path
                        bspec = {
                            "job_id": f"{job.job_id}_b{b_i}",
                            "snapshot": context_snapshot,
                            "output_ids": [output_id],
                            "raw_output": True,
                            "scratch_dir": tmp_dir,
                            "output_path": stem_path,
                            "duration_override": total_dur,
                            "nchnls_override": nchnls,
                            "sr": sr,
                            "buffersize": buffersize,
                            "audio_file_type": "wav",
                            "samp_size": 3,
                            "raw_export_path": destination(export_path) if export_path else None,
                            "export_audio_file_type": stage_file_type,
                            "export_samp_size": stage_samp_size,
                            "global_fade": 0.0,
                            "force_mix_voices": True,
                        }
                        fut = submit_render(bspec, sub_fracs, b_i, b_lbl, ceiling=0.9)
                        branch_futures.append(fut)

                    branch_results = [fut.result() for fut in branch_futures]
                    warmup_frames = max((res.get("warmup_frames", 0) for res in branch_results), default=0)
                    analysis_warmup_frames = max((res.get('analysis_warmup_frames', 0) for res in branch_results), default=0)

                    if not job.master_output:
                        res = {"duration": total_dur, "peak_db": max(
                            (r.get("peak_db", -90.0) for r in branch_results), default=-90.0)}
                    else:
                        job.status = "Mixing branches"
                        notify_job(job_idx)
                        mix_spec = {
                            "job_id": job.job_id,
                            "branch_files": branch_files,
                            "warmup_frames": warmup_frames,
                            "analysis_warmup_frames": analysis_warmup_frames,
                            "scratch_dir": tmp_dir,
                            "total_cables": len(branches),
                            "snapshot": job.snapshot,
                            "output_path": destination(job.output_path),
                            "sr": sr,
                            "nchnls": nchnls,
                            "buffersize": buffersize,
                            "total_time": total_dur,
                            "global_fade": self.settings.global_fade,
                            "audio_file_type": stage_file_type,
                            "samp_size": stage_samp_size,
                        }
                        res = submit_output("mix_branches", mix_spec, "mixing", "Combining branches").result()

                else:
                    # The last full-history render contains every earlier window.
                    # Auto can reuse it for each span. Keep the same float64
                    # crossfades before encoding, even for identical inputs,
                    # since skipping them changes PCM ties and float64 low bits.
                    one_pass = strategy == "single"
                    xfade_s = max(0.01, float(self.settings.crossfade))
                    total_frames = max(1, int(round(total_dur * sr)))
                    half_xfade = int(round(0.5 * xfade_s * sr))
                    xfade_frames = 2 * half_xfade

                    tmp_dir = job_directory()
                    chunk_meta = []
                    sources = [0] * windows if one_pass else range(windows)
                    for k in range(windows):
                        s_k = int(round(k * total_frames / windows))
                        e_k = total_frames if k == windows - 1 else int(round((k + 1) * total_frames / windows))
                        a_k = 0 if k == 0 else max(0, s_k - half_xfade)
                        b_k = total_frames if k == windows - 1 else min(total_frames, e_k + half_xfade)
                        # Replay the original timeline to reconstruct arbitrary DSP state.
                        # A bounded preroll cannot preserve feedback, convolution tails,
                        # oscillator phase, automation or stochastic module history.
                        chunk_meta.append({
                            "path": os.path.join(tmp_dir, f"chunk_{sources[k]:03d}.wav"),
                            "discard_frames": a_k,
                            "a_frame": a_k,
                            "b_frame": b_k,
                        })

                    renders = chunk_meta[-1:] if one_pass else chunk_meta
                    sub_fracs = [0.0] * len(renders)
                    chunk_futures = []
                    for k, span in enumerate(renders):
                        cspec = {
                            "job_id": job.job_id if one_pass else f"{job.job_id}_c{k}",
                            "snapshot": job.snapshot,
                            "output_path": span["path"],
                            "duration_override": total_dur,
                            "render_duration": span["b_frame"] / float(sr),
                            "discard_frames": 0 if one_pass else span["discard_frames"],
                            "nchnls_override": nchnls,
                            "sr": sr,
                            "buffersize": buffersize,
                            "audio_file_type": "wav",
                            "samp_size": 3,  # 32-bit float intermediate
                            "global_fade": self.settings.global_fade,
                            "seed_offset": 1,
                            "scratch_dir": tmp_dir,
                            "master_output": job.master_output,
                            "skip_trim": True,
                            "module_outputs": {
                                mid: os.path.join(tmp_dir, f"chunk_{k:03d}_{mid}.wav")
                                for mid in job.module_outputs
                            },
                        }
                        part = "" if one_pass else f"Chunk {k + 1}/{windows}"
                        fut = submit_render(cspec, sub_fracs, k, part, ceiling=0.92)
                        chunk_futures.append(fut)

                    chunk_results = [fut.result() for fut in chunk_futures]

                    job.status = "Finalizing audio" if one_pass else "Stitching chunks"
                    action = "Encoding" if one_pass else "Stitching"
                    notify_job(job_idx)
                    stitch_options = {
                        "sr": sr,
                        "nchnls": nchnls,
                        "total_frames": total_frames,
                        "xfade_frames": xfade_frames,
                        "crossfade_shape": self.settings.crossfade_shape,
                        "global_fade": 0.0,
                        "audio_file_type": stage_file_type,
                        "samp_size": stage_samp_size,
                    }
                    stitches = []
                    if job.master_output:
                        stitches.append((None, dict(stitch_options, job_id=job.job_id, chunks=chunk_meta,
                                                    progress_detail=f"{action} master", output_path=job.output_path)))

                    for mid, final_stem_path in job.module_outputs.items():
                        chunks = [
                            dict(cm, path=os.path.join(tmp_dir, f"chunk_{k:03d}_{mid}.wav"),
                                 discard_frames=int(cm["discard_frames"]) + int(
                                     (chunk_results[k] or {}).get("stem_discards", {}).get(mid, 0)))
                            for k, cm in zip(sources, chunk_meta)
                        ]
                        stitches.append((mid, dict(stitch_options, job_id=f"{job.job_id}_{mid}", chunks=chunks,
                                                   progress_detail=f"{action} module stem", output_path=final_stem_path)))

                    def submit_stitch(spec):
                        return submit_output("stitch", spec, "stitching", spec["progress_detail"])

                    # Preserve the final path in worker progress, but never
                    # let a worker publish a file before the cancellation check.
                    parallel = ((one_pass or total_jobs < num_threads) and
                                _distinct_outputs(spec["output_path"] for _, spec in stitches))
                    pending = {}
                    results = {}
                    try:
                        for mid, spec in stitches:
                            spec["defer_replace"] = True
                            spec["staging_dir"] = os.path.dirname(destination(spec["output_path"]))
                            pending[mid] = submit_stitch(spec)
                            if not parallel:
                                results[mid] = pending[mid].result()
                        for mid, spec in stitches:
                            results[mid] = pending[mid].result()
                            staged[spec["output_path"]] = results[mid]["staged_path"]
                    except Exception:
                        for future in pending.values():
                            future.cancel()
                        # Finish active writers before cleanup. Private directories
                        # also catch partial files left by terminated workers.
                        for mid, future in pending.items():
                            try:
                                temporary = future.result().get("staged_path")
                            except Exception:
                                continue
                            if temporary:
                                try:
                                    os.remove(temporary)
                                except OSError:
                                    pass
                        raise

                    res = results.pop(None, {"peak_db": -90.0, "duration": total_dur, "frames": total_frames})
                    for mid, m_res in results.items():
                        job.module_results[mid] = {
                            "path": job.module_outputs[mid],
                            "frames": m_res.get("frames", total_frames),
                            "duration": m_res.get("duration", total_dur),
                            "peak_db": m_res.get("peak_db", -90.0),
                            "raw_peak_amp": m_res.get("raw_peak_amp"),
                        }
                    job.stem_paths = list(job.module_outputs.values())

                job.module_results = res.get("module_results", job.module_results)
                if not job.master_output and job.module_results:
                    job.peak_db = max((m["peak_db"] for m in job.module_results.values()), default=-90.0)
                else:
                    job.peak_db = res.get("peak_db")

                if want_normalize and not self.cancel_event.is_set():
                    job.status = "Normalizing"
                    notify_job(job_idx)
                    target_db = float(job.normalize_target_db if job.normalize else self.settings.normalize_target_db)
                    fmt_code = target_fmt_code
                    st_code = target_st_code
                    staged_float = float_lossless or stage_float_for_norm
                    staged_st_code = 3 if stage_float_for_norm else st_code

                    def _exact_known_peak(raw_val):
                        if not staged_float or raw_val is None:
                            return None
                        return float(np.float32(raw_val)) if staged_st_code == 3 else float(raw_val)

                    def normalize_output(path, label, known_peak=None):
                        def report(detail, fraction):
                            with state_lock:
                                normalization_steps[job_idx] = (f"{detail} ({label})", fraction)
                            if fraction in (0.0, 1.0):
                                emit_overall()

                        return normalize_audio_file(path, target_db=target_db, sr=sr, fileformat=fmt_code,
                                                    sampletype=st_code, progress=report, known_peak=known_peak)

                    norm_tasks = []
                    seen_norm = set()
                    master_path = staged.get(job.output_path, job.output_path)
                    if job.master_output and master_path and os.path.isfile(master_path):
                        ap = os.path.abspath(master_path)
                        seen_norm.add(ap)
                        norm_tasks.append(("master", None, master_path, "master",
                                           _exact_known_peak(res.get("raw_peak_amp"))))
                    for mid, mod_info in (job.module_results or {}).items():
                        mpath = mod_info.get("path")
                        mpath = staged.get(mpath, mpath)
                        if mpath and os.path.isfile(mpath):
                            ap = os.path.abspath(mpath)
                            if ap not in seen_norm:
                                seen_norm.add(ap)
                                norm_tasks.append(("module", mid, mpath, "module stem",
                                                   _exact_known_peak(mod_info.get("raw_peak_amp"))))
                    for sp in (job.stem_paths or []):
                        sp = staged.get(sp, sp)
                        if sp and os.path.isfile(sp):
                            ap = os.path.abspath(sp)
                            if ap not in seen_norm:
                                seen_norm.add(ap)
                                norm_tasks.append(("branch", sp, sp, "branch stem", None))

                    def _run_norm(task):
                        kind, key, npath, label, kp = task
                        return kind, key, normalize_output(npath, label, known_peak=kp if distinct_paths else None)

                    distinct_paths = _distinct_outputs(task[2] for task in norm_tasks)
                    norm_workers = 1 if concurrent_jobs else min(len(norm_tasks), helper_workers)
                    if norm_workers > 1 and distinct_paths:
                        with concurrent.futures.ThreadPoolExecutor(max_workers=norm_workers,
                                                                   thread_name_prefix="Cecilia normalize") as npool:
                            norm_results = list(npool.map(_run_norm, norm_tasks))
                    else:
                        norm_results = [_run_norm(t) for t in norm_tasks]

                    norm_stem_peaks = []
                    for kind, key, peak_val in norm_results:
                        if peak_val is None:
                            continue
                        if kind == "master":
                            job.peak_db = peak_val
                        elif kind == "module":
                            job.module_results[key]["peak_db"] = peak_val
                            norm_stem_peaks.append(peak_val)
                        else:
                            norm_stem_peaks.append(peak_val)

                    if not job.master_output and norm_stem_peaks:
                        job.peak_db = max(norm_stem_peaks)

                with self._lock:
                    if self.cancel_event.is_set():
                        raise InterruptedError("Render cancelled.")
                    _publish_outputs(staged)

                job.status = "Done"
                job.progress = 1.0
                job.rendered_duration = float(res.get("duration", total_dur))
                job.elapsed = time.perf_counter() - j_t0
                with state_lock:
                    normalization_steps.pop(job_idx, None)
                    job_progress[job_idx] = 1.0
                    if job.peak_db is not None and (max_peak_db is None or job.peak_db > max_peak_db):
                        max_peak_db = job.peak_db
                notify_job(job_idx)

            except InterruptedError:
                job.status = "Cancelled"
                job.elapsed = time.perf_counter() - j_t0
                notify_job(job_idx)
            except Exception as exc:
                if self.cancel_event.is_set():
                    job.status = "Cancelled"
                else:
                    job.status = "Error"
                    job.error = str(exc)
                    job.error_details = getattr(exc, "details", None)
                job.elapsed = time.perf_counter() - j_t0
                notify_job(job_idx)
            finally:
                # A failed chunk or branch may still have siblings writing to
                # this job's directory. Keep the shared preparation cache alive.
                for future in render_futures:
                    future.cancel()
                for future in render_futures:
                    if not future.done():
                        try:
                            future.result()
                        except Exception:
                            pass  # Preserve the original job error.
                self._cleanup_temps(job_dirs)
                for temporary in staged.values():
                    try:
                        os.remove(temporary)
                    except OSError:
                        pass
                with state_lock:
                    normalization_steps.pop(job_idx, None)

        heartbeat_stop = threading.Event()

        def _heartbeat():
            while not heartbeat_stop.wait(0.08):
                if self.cancel_event.is_set():
                    break
                emit_overall()

        hb_thread = None
        try:
            requested_threads = max(1, int(self.settings.num_threads))
            preflight_workers = min(requested_threads, 4, preparation_workers())
            memory_budget = render_memory_budget()
            emit_overall()
            if self.on_progress:
                hb_thread = threading.Thread(target=_heartbeat, daemon=True, name="CeciliaOfflineHeartbeat")
                hb_thread.start()
            rss_monitoring_available = process_rss(os.getpid()) is not None
            cached_corpora = {}
            audio_info_cache = {}
            if len(jobs) >= 8 and preflight_workers > 1:
                probe_paths = []
                seen_probe = set()
                for job in jobs:
                    for mod in job.snapshot.get("modules", ()):
                        for slot in mod.get("settings", {}).get("userInputs", {}).values():
                            p = slot.get("path")
                            if int(slot.get("mode", 0)) == 0 and p and p not in seen_probe and os.path.isfile(p):
                                seen_probe.add(p)
                                probe_paths.append(p)
                if len(probe_paths) >= 16:
                    from .AudioFileIO import AudioReader

                    def _probe_batch(chunk):
                        out = {}
                        for p in chunk:
                            try:
                                with AudioReader(p) as src:
                                    out[p] = src.info
                            except (OSError, ValueError, RuntimeError):
                                out[p] = None
                        return out

                    p_workers = min(len(probe_paths), preflight_workers)
                    chunks = [probe_paths[i::p_workers] for i in range(p_workers)]
                    with concurrent.futures.ThreadPoolExecutor(
                        max_workers=p_workers, thread_name_prefix="Cecilia precheck probe"
                    ) as ppool:
                        for chunk_res in ppool.map(_probe_batch, chunks):
                            audio_info_cache.update(chunk_res)
            from .AudioFileIO import validate_audio_export
            from .constants import AUDIO_FILE_FORMATS
            fmt_code = AUDIO_FILE_FORMATS.get(self.settings.audio_file_type, 0)
            st_code = clamp_sampletype_for_format(fmt_code, int(self.settings.samp_size))
            with preparation_worker_scope(preflight_workers), audio_info_cache_scope(audio_info_cache):
                try:
                    for index, job in enumerate(jobs):
                        if self.cancel_event.is_set():
                            raise InterruptedError("Render cancelled.")
                        channels = int(self.settings.nchnls or job.snapshot["output"]["nchnls"])
                        snapshot = job.snapshot
                        total_dur = float(job.duration_override or snapshot["output"]["totalTime"])
                        total_frames = max(1, int(round(total_dur * int(self.settings.sr))))
                        try:
                            validate_audio_export(fmt_code, st_code, channels, total_frames)
                            # Normalized integer and lossy exports first need a float WAV.
                            if (job.normalize or self.settings.normalize) and (
                                    st_code not in (3, 4) or fmt_code not in (0, 1, 2, 6)):
                                try:
                                    validate_audio_export(0, 3, channels, total_frames)
                                except ValueError as error:
                                    raise ValueError("Normalization staging WAV exceeds 4 GiB. "
                                                     "Reduce the render length or channel count.") from error
                        except ValueError as error:
                            memory_errors[index] = str(error)
                            memory_estimates.append(WORKER_BASE_BYTES)
                            continue
                        try:
                            if has_corpus_modules(snapshot):
                                output = dict(snapshot["output"], bufferSize=self.settings.buffersize)
                                if job.duration_override:
                                    output['totalTime'] = job.duration_override
                                snapshot = dict(snapshot, output=output)
                                job_paths = {
                                    mod.get("settings", {}).get("userInputs", {}).get("manifest", {}).get("path")
                                    for mod in snapshot.get("modules", ())
                                }
                                for path in cached_corpora.keys() - job_paths:
                                    del cached_corpora[path]
                                estimate = estimate_snapshot_memory(snapshot, channels, self.settings.sr,
                                                                    corpus_budget=memory_budget,
                                                                    corpus_indexes=cached_corpora, offline=True)
                            else:
                                cached_corpora.clear()
                                estimate = estimate_snapshot_memory(snapshot, channels, self.settings.sr)
                        except MemoryError as error:
                            cached_corpora.clear()
                            memory_errors[index] = str(error)
                            estimate = WORKER_BASE_BYTES
                        memory_estimates.append(estimate)
                finally:
                    cached_corpora.clear()
                    audio_info_cache.clear()
            runnable = [estimate for idx, estimate in enumerate(memory_estimates) if idx not in memory_errors]
            replay_workers = worker_limit(runnable, requested_threads, memory_budget)
            plans = [self._render_plan(job, total_jobs, workers=replay_workers) for job in jobs]
            independent = all(strategy == "single" for strategy, _ in plans)
            num_threads = (batch_worker_limit(runnable, requested_threads, memory_budget)
                           if independent and total_jobs > 1 else replay_workers)
            usable_threads = min(requested_threads, max(1, total_jobs)) if independent else requested_threads
            memory_worker_limit = num_threads if num_threads < usable_threads else None
            num_threads = min(num_threads, usable_threads)
            pool = _WorkerPool(num_threads)
            pool.memory_limit_bytes = memory_budget
            pool.memory_reservations = MemoryReservations(memory_budget)
            self._pool = pool
            with state_lock:
                worker_states = {i: dict(idle_worker) for i in range(num_threads)}
                checking_inputs = False

            # Dispatch jobs concurrently across coordinator threads (up to num_threads concurrent jobs)
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(max(1, total_jobs), num_threads),
                thread_name_prefix="CeciliaJobCoord",
            ) as job_exec:
                futs = [job_exec.submit(execute_job, idx, job) for idx, job in enumerate(jobs)]
                for index, future in enumerate(futs):
                    try:
                        future.result()
                    except Exception as error:
                        # Setup can fail before the worker-dispatch try block.
                        job = jobs[index]
                        if job.status not in ("Done", "Cancelled", "Error"):
                            job.status = "Cancelled" if self.cancel_event.is_set() else "Error"
                            job.error = None if job.status == "Cancelled" else str(error)
                            notify_job(index)
        except Exception as error:
            for index, job in enumerate(jobs):
                if job.status == "Queued":
                    job.status = "Cancelled" if self.cancel_event.is_set() else "Error"
                    job.error = None if self.cancel_event.is_set() else str(error)
                    notify_job(index)
        finally:
            heartbeat_stop.set()
            if hb_thread is not None:
                hb_thread.join(timeout=1.0)
            if pool is not None:
                pool.shutdown()
            self._cleanup_temps()
            self._pool = None
            self._running = False
            with state_lock:
                checking_inputs = False
                for index in worker_states:
                    worker_states[index] = dict(idle_worker)
            emit_overall()

        elapsed_total = time.perf_counter() - t_start
        completed = sum(1 for j in jobs if j.status == "Done")
        failed = sum(1 for j in jobs if j.status == "Error")
        audio_secs = sum(j.rendered_duration for j in jobs if j.status == "Done")
        summary = RenderSummary(
            completed=completed,
            failed=failed,
            cancelled=self.cancel_event.is_set(),
            elapsed=elapsed_total,
            total_audio_seconds=audio_secs,
            max_peak_db=max_peak_db,
            jobs=jobs,
        )
        if self.on_complete:
            self.on_complete(summary)
        return summary


if __name__ == "__main__":
    if "--worker" in sys.argv:
        sys.exit(worker_main(sys.argv[1:]))
