"""Bounded-memory audio file I/O using pyo's native libsndfile dependency."""
import ctypes
import ctypes.util
import hashlib
import math
import os
import sys
import struct
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

BLOCK_SAMPLES = 262144  # 2 MiB per float64 audio block, regardless of channel count.

# These shipped modules only read their file tables. Their mono channel
# replicas can point to the same native samples.
SHARED_MONO_TABLE_INPUTS = {
    'BeatMaker': 'snd',
    'FeedbackLooper': 'snd',
    'Granulator': 'sndtable',
    'LooperBank': 'snd',
    'LooperMod': 'snd',
    'MultiBandBeatMaker': 'snd',
    'Particle': 'sndtable',
    'Pelletizer': 'sndtable',
    'PitchLooper': 'snd',
    'StochGrains2': 'snd',
    'Stutterer': 'table',
    'UltimateGrainer': 'sndtable',
    'WaveScanSynth': 'table',
}


class _Info(ctypes.Structure):
    _fields_ = [('frames', ctypes.c_int64), ('samplerate', ctypes.c_int),
                ('channels', ctypes.c_int), ('format', ctypes.c_int),
                ('sections', ctypes.c_int), ('seekable', ctypes.c_int)]


@lru_cache(maxsize=1)
def _library():
    candidates = [ctypes.util.find_library('sndfile'), 'libsndfile.so.1',
                  'libsndfile.dylib', 'libsndfile-1.dll', 'sndfile.dll']
    # A bundled pyo extension can resolve its linked libsndfile symbols even
    # when the library is not installed in a system search directory.
    for module_name in ('pyo._pyo', 'pyo64._pyo64'):
        native = sys.modules.get(module_name)
        if native is not None and getattr(native, '__file__', None):
            candidates.append(native.__file__)
    errors = []
    for name in candidates:
        if not name:
            continue
        try:
            lib = ctypes.CDLL(name)
            lib.sf_open.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.POINTER(_Info)]
            lib.sf_open.restype = ctypes.c_void_p
            lib.sf_close.argtypes = [ctypes.c_void_p]
            lib.sf_close.restype = ctypes.c_int
            lib.sf_strerror.argtypes = [ctypes.c_void_p]
            lib.sf_strerror.restype = ctypes.c_char_p
            lib.sf_seek.argtypes = [ctypes.c_void_p, ctypes.c_int64, ctypes.c_int]
            lib.sf_seek.restype = ctypes.c_int64
            for function in (lib.sf_readf_double, lib.sf_writef_double):
                function.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_double), ctypes.c_int64]
                function.restype = ctypes.c_int64
            return lib
        except (OSError, AttributeError) as exc:
            errors.append(str(exc))
    raise RuntimeError('Streaming audio I/O requires libsndfile (already used by pyo): ' + '; '.join(errors))


@dataclass(frozen=True)
class AudioInfo:
    frames: int
    sample_rate: int
    channels: int
    format: int


class AudioReader:
    def __init__(self, path):
        self.lib = _library()
        info = _Info()
        self.handle = self.lib.sf_open(os.fsencode(path), 0x10, ctypes.byref(info))
        if not self.handle:
            raise OSError(self.lib.sf_strerror(None).decode(errors='replace'))
        self.info = AudioInfo(info.frames, info.samplerate, info.channels, info.format)
        self.position = 0

    @property
    def block_frames(self):
        return max(1, BLOCK_SAMPLES // self.info.channels)

    def seek(self, frame):
        target = int(frame)
        if target == self.position and 0 <= target <= self.info.frames:
            return
        result = self.lib.sf_seek(self.handle, target, 0)
        if result != target:
            raise OSError(f'Could not seek to audio frame {frame}')
        self.position = result

    def read(self, frames, *, out=None):
        frames = min(int(frames), self.info.frames - self.position)
        if frames < 0:
            raise ValueError('Invalid audio read range')
        if out is not None:
            # libsndfile receives only a pointer and frame count. Validate the
            # complete writable region before passing it to native code.
            if (not isinstance(out, np.ndarray) or out.dtype != np.float64
                    or out.ndim != 2 or out.shape[1] != self.info.channels
                    or len(out) < frames or not out.flags.carray):
                raise ValueError("Expected a writable contiguous float64 frame buffer")
            result = out[:frames]
        else:
            result = np.empty((frames, self.info.channels), dtype=np.float64)
        count = self.lib.sf_readf_double(self.handle, result.ctypes.data_as(ctypes.POINTER(ctypes.c_double)), frames)
        if count != frames:
            raise OSError(f'Incomplete audio read: expected {frames}, got {count}')
        self.position += count
        return result

    def blocks(self, start=0, frames=None, *, max_block_frames=None, reuse_buffer=False):
        self.seek(start)
        remaining = self.info.frames-start if frames is None else int(frames)
        if remaining < 0 or start+remaining > self.info.frames:
            raise ValueError('Audio segment exceeds file length')
        block_frames = self.block_frames
        if max_block_frames is not None:
            block_frames = min(block_frames, max(1, int(max_block_frames)))
        buf = (np.empty((min(remaining, block_frames), self.info.channels), dtype=np.float64)
               if reuse_buffer and remaining > 0 else None)
        while remaining:
            count = min(remaining, block_frames)
            yield self.read(count, out=buf)
            remaining -= count

    def close(self):
        if self.handle:
            self.lib.sf_close(self.handle)
            self.handle = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def validate_audio_export(fileformat: int, sampletype: int, channels: int, frames: int) -> None:
    """Reject export configurations unsupported by container/codec limits before rendering."""
    channels = int(channels)
    frames = int(frames)
    if fileformat == 5 and channels > 8:
        raise ValueError(
            f"FLAC supports at most 8 channels (requested {channels}); "
            "use WAV, AIFF, or CAF for multichannel exports."
        )
    if fileformat == 0:
        sampletype = int(sampletype)
        bytes_per_sample = {0: 2, 1: 3, 2: 4, 3: 4, 4: 8}.get(sampletype)
        if bytes_per_sample is not None:
            size = frames * channels * bytes_per_sample
            # Float WAV adds a fact chunk and a PEAK entry per channel.
            overhead = 64 + 8 * channels if sampletype in (3, 4) else 36
            if overhead + size + (size & 1) > 0xFFFFFFFF:
                raise ValueError("WAV RIFF export exceeds 4 GiB; use CAF or a smaller render.")


class AudioWriter:
    def __init__(self, path, sample_rate, channels, frames, fileformat=0, sampletype=3, native_format=None):
        self.lib = _library()
        self.channels = int(channels)
        self.frames = int(frames)
        self.written = 0
        majors = {0:0x010000, 1:0x020000, 2:0x030000, 4:0x160000,
                  5:0x170000, 6:0x180000, 7:0x200000}
        subtypes = {0:0x0002, 1:0x0003, 2:0x0004, 3:0x0006, 4:0x0007, 5:0x0010, 6:0x0011}
        self.format = native_format if native_format is not None else (
            majors[fileformat] | (0x0060 if fileformat == 7 else subtypes[sampletype]))
        if native_format is None:
            validate_audio_export(fileformat, sampletype, self.channels, self.frames)
        elif (self.format & 0x0fff0000) == 0x010000 and (self.format & 0xffff) in (6, 7):
            validate_audio_export(0, (self.format & 0xffff) - 3, self.channels, self.frames)
        self.bits = {2:16, 3:24, 4:32}.get(self.format & 0xffff)
        self.scale = 2**(self.bits-1) if self.bits else None
        self.clip_max = 1.0 - 2.0**(1-self.bits) if self.bits else None
        self.wav = None
        self._pcm_buf = None
        self._pcm_int = None
        self._pcm_pack = None
        self._peak = 0.0
        if (self.format & 0x0fff0000) == 0x010000 and self.bits:
            self.handle = None
            size = self.frames * self.channels * (self.bits // 8)
            if 36 + size + (size & 1) > 0xffffffff:
                raise ValueError('PCM RIFF export exceeds 4 GiB; use CAF or a smaller render')
            align = self.channels * (self.bits // 8)
            self.wav = open(path, 'wb')
            self.wav.write(b'RIFF'+struct.pack('<I',36+size+(size&1))+b'WAVEfmt '+
                           struct.pack('<IHHIIHH',16,1,self.channels,int(sample_rate),
                                       int(sample_rate)*align,align,self.bits)+
                           b'data'+struct.pack('<I',size))
            return
        info = _Info(0, int(sample_rate), self.channels, self.format, 0, 0)
        self.handle = self.lib.sf_open(os.fsencode(path), 0x20, ctypes.byref(info))
        if not self.handle:
            raise OSError(self.lib.sf_strerror(None).decode(errors='replace'))

    def encoded_peak(self, path, *, progress=None):
        """Return the sample peak after close, decoding only when the codec requires it."""
        subtype = self.format & 0xffff
        if subtype == 6:  # FLOAT
            return float(np.float32(self._peak))
        if subtype == 7 or (self.bits and (self.format & 0x0fff0000) == 0x010000):
            return self._peak  # DOUBLE or our own PCM WAV encoder
        return audio_peak(path, progress=progress)

    def write(self, samples):
        data = np.ascontiguousarray(samples, dtype=np.float64)
        if data.ndim != 2 or data.shape[1] != self.channels:
            raise ValueError('Invalid channel shape or non-finite audio samples')
        if data.size:
            lo = float(data.min())
            hi = float(data.max())
            if not (math.isfinite(lo) and math.isfinite(hi)):
                raise ValueError('Invalid channel shape or non-finite audio samples')
        else:
            lo = hi = 0.0
        if self.wav is not None:
            n = len(data)
            if not n:
                return
            scale = self.scale
            # Rounding and saturation are monotone. Only the extrema matter.
            negative = round(min(1.0, max(0.0, -lo)) * scale)
            positive = round(min(self.clip_max, max(0.0, hi)) * scale)
            self._peak = max(self._peak, max(negative, positive) / scale)
            if self._pcm_buf is None or len(self._pcm_buf) < n:
                self._pcm_buf = np.empty((n, self.channels), dtype=np.float64)
            buf = self._pcm_buf[:n]
            np.multiply(data, scale, out=buf)
            np.rint(buf, out=buf)
            np.clip(buf, -scale, scale - 1, out=buf)
            if self.bits == 16:
                if self._pcm_int is None or len(self._pcm_int) < n:
                    self._pcm_int = np.empty((n, self.channels), dtype='<i2')
                ints = self._pcm_int[:n]
                np.copyto(ints, buf, casting='unsafe')
                self.wav.write(memoryview(ints).cast('B'))
            elif self.bits == 24:
                if self._pcm_int is None or len(self._pcm_int) < n:
                    self._pcm_int = np.empty((n, self.channels), dtype='<i4')
                    self._pcm_pack = np.empty((n * self.channels, 3), dtype=np.uint8)
                ints = self._pcm_int[:n]
                np.copyto(ints, buf, casting='unsafe')
                packed = self._pcm_pack[:n * self.channels]
                packed[:] = ints.view(np.uint8).reshape(-1, 4)[:, :3]
                self.wav.write(memoryview(packed).cast('B'))
            else:
                if self._pcm_int is None or len(self._pcm_int) < n:
                    self._pcm_int = np.empty((n, self.channels), dtype='<i4')
                ints = self._pcm_int[:n]
                np.copyto(ints, buf, casting='unsafe')
                self.wav.write(memoryview(ints).cast('B'))
            self.written += n
            return
        self._peak = max(self._peak, -lo, hi)
        if self.bits and data.size and (lo < -1.0 or hi > self.clip_max):
            data = np.clip(data, -1.0, self.clip_max)
        count = self.lib.sf_writef_double(self.handle, data.ctypes.data_as(ctypes.POINTER(ctypes.c_double)), len(data))
        if count != len(data):
            raise OSError(f'Incomplete audio write: expected {len(data)}, got {count}')
        self.written += count

    def close(self, check=True):
        if self.wav is not None:
            if (self.written*self.channels*(self.bits//8)) & 1:
                self.wav.write(b'\x00')
            self.wav.close()
            self.wav = None
            if check and self.written != self.frames:
                raise OSError(f'Incomplete output: expected {self.frames}, wrote {self.written}')
        if self.handle:
            status = self.lib.sf_close(self.handle)
            self.handle = None
            if check and (status != 0 or self.written != self.frames):
                raise OSError(f'Incomplete output: expected {self.frames} frames, wrote {self.written}')

    def __enter__(self):
        return self

    def __exit__(self, kind, *args):
        self.close(check=kind is None)


def mono_centered_frames(source, offset, length, centers, size):
    """Yield overlapping mono analysis windows, zero-padded to the selected range."""
    frame = np.zeros(size)
    chunk_frames = max(size, source.block_frames)
    mono = source.info.channels == 1
    buf = np.empty(0, dtype=np.float64)
    buf_start = 0
    buf_end = 0

    def _read_mono(abs_start, count):
        source.seek(abs_start)
        block = source.read(count)
        if block.size and not (math.isfinite(float(block.min())) and math.isfinite(float(block.max()))):
            raise ValueError("Analysis audio must contain finite samples.")
        return block[:, 0] if mono else block.mean(axis=1)

    for center in centers:
        start = int(center) - size // 2
        read_from = max(0, start)
        read_to = min(length, start + size)
        if read_from > start:
            frame[:read_from - start] = 0.0
        if read_to < start + size:
            frame[read_to - start:] = 0.0
        if read_to > read_from:
            if read_from < buf_start or read_to > buf_end:
                if read_from >= buf_start and read_from < buf_end and (read_to - buf_start) <= chunk_frames * 2:
                    # Keep the overlapping tail and extend sequentially without seeking back.
                    keep = buf[read_from - buf_start:]
                    need = min(length - buf_end, max(read_to - buf_end, chunk_frames))
                    tail = _read_mono(offset + buf_end, need)
                    buf = np.concatenate((keep, tail))
                    buf_start = read_from
                    buf_end = buf_start + len(buf)
                else:
                    grab = min(length - read_from, max(read_to - read_from, chunk_frames))
                    buf = _read_mono(offset + read_from, grab)
                    buf_start = read_from
                    buf_end = buf_start + len(buf)
            frame[read_from - start:read_to - start] = buf[read_from - buf_start:read_to - buf_start]
        yield frame


def audio_peak(path, *, progress=None):
    peak = 0.0
    with AudioReader(path) as source:
        if progress is not None:
            progress(0.0)
        for block in source.blocks(reuse_buffer=True):
            if block.size:
                lo = float(block.min())
                hi = float(block.max())
                if not (math.isfinite(lo) and math.isfinite(hi)):
                    raise ValueError('Non-finite audio samples')
                blk_peak = -lo if -lo > hi else hi
                if blk_peak > peak:
                    peak = blk_peak
            if progress is not None:
                progress(source.position / source.info.frames)
    return peak


def encoding_temp_prefix(path):
    """Identify interrupted atomic encodes belonging to one destination."""
    digest = hashlib.sha256(os.fsencode(os.path.abspath(path))).hexdigest()[:24]
    return '.cec_encode_' + digest + '_'
