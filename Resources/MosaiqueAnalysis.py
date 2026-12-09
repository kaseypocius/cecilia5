"""Build a playable Mosaïque corpus from Cecilia's local audio files."""

from array import array
from collections import deque
from concurrent.futures import CancelledError, ThreadPoolExecutor, wait
from contextlib import closing, nullcontext
from dataclasses import dataclass
from functools import lru_cache
from itertools import chain, islice, pairwise
import json
import math
from math import log2
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event

import numpy as np

from .AudioFileIO import AudioReader, mono_centered_frames


SLICING_MODES = ('files', 'fixed', 'onsets')
MIN_SECONDS = 0.03
MAX_SECONDS = 30
DEFAULT_SECONDS = 0.25
DESCRIPTOR_COUNT = 13
DESCRIPTOR_BATCH_SIZE = 24
MAX_ANALYSIS_WORKERS = 4
AUDIO_SUFFIXES = {'.wav', '.wave', '.aif', '.aiff', '.aifc', '.flac', '.ogg', '.sd2', '.au', '.caf', '.mp3'}


@dataclass(frozen=True)
class CorpusAnalysis:
    mode: str = 'fixed'
    seconds: float = DEFAULT_SECONDS
    sensitivity: float = 0.5

    def __post_init__(self):
        if self.mode not in SLICING_MODES:
            raise ValueError('Choose whole files, fixed-length slices, or onset slices.')
        if not MIN_SECONDS <= self.seconds <= MAX_SECONDS:
            raise ValueError(f'Slice length must be between {MIN_SECONDS:g} and {MAX_SECONDS:g} seconds.')
        if not 0 <= self.sensitivity <= 1:
            raise ValueError('Onset sensitivity must be between 0 and 1.')


def _audio_paths(sources, checkpoint):
    paths = set()
    for selection in sources:
        path = Path(selection).expanduser().resolve(strict=True)
        checkpoint()
        if not path.is_dir():
            paths.add(path)
            continue
        for item in path.rglob('*'):
            checkpoint()
            if item.suffix.lower() in AUDIO_SUFFIXES and item.is_file():
                paths.add(item.resolve())
    return sorted(paths, key=lambda path: (str(path).casefold(), str(path)))


@lru_cache(maxsize=8)
def _analysis_window(rate):
    size = 1 << min(14, max(7, round(log2(rate * 0.043))))
    window = np.hanning(size + 1)[:-1]
    bins = np.fft.rfftfreq(size, d=1 / rate)

    # Thirty-two triangular mel filters, followed by the first thirteen
    # non-constant cosine coefficients. The omitted coefficient is overall level.
    low, high = min(20, rate / 4), min(16000, rate / 2)
    edges = 700 * np.expm1(np.linspace(np.log1p(low / 700), np.log1p(high / 700), 34))
    lower, center, upper = (part[:, None] for part in (edges[:-2], edges[1:-1], edges[2:]))
    filters = np.maximum(0, np.minimum((bins - lower) / (center - lower), (upper - bins) / (upper - center)))
    basis = np.cos(np.pi / 32 * np.arange(1, DESCRIPTOR_COUNT + 1)[:, None] * (np.arange(32) + 0.5)) / 4
    return window, filters, basis


def _read_mono_range(source, abs_start, count):
    source.seek(abs_start)
    block = source.read(count)
    if block.size and not (math.isfinite(float(block.min())) and math.isfinite(float(block.max()))):
        raise ValueError("Analysis audio must contain finite samples.")
    return block[:, 0] if source.info.channels == 1 else block.mean(axis=1)


def _describe(source, start, end, window, filters, basis):
    length = end - start
    window_size = len(window)
    # Sample longer slices at up to 32 evenly spaced positions. Keep windows
    # inside the slice when possible and zero-pad very short recordings.
    half = min(window_size // 2, length // 2)
    count = min(32, max(1, 1 + (length - window_size) // (window_size // 4)))
    centers = np.linspace(half, length - half, count, dtype=int)
    power_scale = 1 / np.sum(window) ** 2
    if length <= source.block_frames:
        pad_left = window_size // 2
        padded = np.zeros(length + window_size, dtype=np.float64)
        if length > 0:
            padded[pad_left:pad_left + length] = _read_mono_range(source, start, length)
        frames = np.lib.stride_tricks.sliding_window_view(padded, window_size)[centers] * window
    else:
        frames = np.empty((count, window_size), dtype=np.float64)
        for index, frame in enumerate(mono_centered_frames(source, start, length, centers, window_size)):
            frames[index] = frame
        frames *= window
    spec = np.fft.rfft(frames, axis=1)
    power = (spec.real * spec.real + spec.imag * spec.imag) * power_scale
    bands = power @ filters.T
    return basis @ np.log(np.maximum(bands, 1e-14)).mean(axis=0)


def _onset_boundaries(source, window, sensitivity, minimum, report):
    size = len(window)
    hop = size // 4
    pad_left = size // 2
    length = source.info.frames
    threshold = 0.72 - 0.54 * sensitivity
    previous = np.zeros(size // 2 + 1)
    previous_norm = 0.0
    before = last = 0.0
    boundaries = [0]
    level_floor = 1e-6 * np.linalg.norm(window)
    batch_size = 128
    report_stride = 64 * hop
    for batch_start in range(0, length, batch_size * hop):
        count = min(batch_size, (length - batch_start + hop - 1) // hop)
        if count <= 0:
            break
        first_pos = batch_start - pad_left
        last_end = batch_start + (count - 1) * hop - pad_left + size
        span = last_end - first_pos
        padded = np.zeros(span, dtype=np.float64)
        read_from = max(0, first_pos)
        read_to = min(length, last_end)
        if read_to > read_from:
            padded[read_from - first_pos:read_to - first_pos] = _read_mono_range(source, read_from, read_to - read_from)
        views = np.lib.stride_tricks.sliding_window_view(padded, size)[::hop][:count]
        spectra = np.abs(np.fft.rfft(views * window, axis=1))
        norms = np.linalg.norm(spectra, axis=1)
        diff = np.empty_like(spectra)
        np.subtract(spectra[0], previous, out=diff[0])
        if count > 1:
            np.subtract(spectra[1:], spectra[:-1], out=diff[1:])
        np.maximum(diff, 0.0, out=diff)
        fluxes = np.linalg.norm(diff, axis=1)
        norm_list = norms.tolist()
        flux_list = fluxes.tolist()
        for idx in range(count):
            center = batch_start + idx * hop
            norm = norm_list[idx]
            score = flux_list[idx] / max(norm, previous_norm, level_floor)
            cut = center - hop  # The preceding frame is the candidate flux peak.
            if last > threshold and last > before and last >= score and boundaries[-1] + minimum <= cut <= length - minimum:
                boundaries.append(cut)
            previous_norm = norm
            before, last = last, score
            if center % report_stride == 0:
                report(center)
        previous = spectra[-1]
    return [*boundaries, length]


def _slice_ranges(source, settings, window, report):
    length = source.info.frames
    rate = source.info.sample_rate
    if settings.mode == 'files':
        yield 0, length
        return
    span = max(1, round(settings.seconds * rate))
    if settings.mode == 'fixed':
        for start in range(0, length, span):
            yield start, min(start + span, length)
        return
    minimum = max(1, min(span, round(0.06 * rate)))
    boundaries = _onset_boundaries(source, window, settings.sensitivity, minimum, report)
    for start, end in pairwise(boundaries):
        # Subdivide long gaps evenly so a maximum-length cut leaves no tiny tail.
        size = end - start
        count = (size + span - 1) // span
        for index in range(count):
            yield start + size * index // count, start + size * (index + 1) // count


def _describe_batch(filename, slices, analysis, stop):
    # The lookahead reader owns its seek position and shares only immutable
    # analysis arrays with the caller.
    with AudioReader(filename) as source:
        rows = []
        for start, end in slices:
            if stop.is_set():
                raise CancelledError()
            rows.append(_describe(source, start, end, *analysis))
        return rows


def _described_slices(source, filename, slices, analysis, report, checkpoint, pool, max_in_flight=2):
    def describe_here(ranges):
        for start, end in ranges:
            report(start)
            yield start, end, _describe(source, start, end, *analysis)

    if pool is None:
        yield from describe_here(slices)
        return
    first = tuple(islice(slices, DESCRIPTOR_BATCH_SIZE))
    if not first:
        return
    second = tuple(islice(slices, DESCRIPTOR_BATCH_SIZE))
    if len(second) < DESCRIPTOR_BATCH_SIZE:
        yield from describe_here(chain(first, second))
        return
    stop = Event()
    pending = deque()
    try:
        pending.append((second, pool.submit(_describe_batch, filename, second, analysis, stop)))
        while len(pending) < max_in_flight:
            nxt = tuple(islice(slices, DESCRIPTOR_BATCH_SIZE))
            if not nxt:
                break
            pending.append((nxt, pool.submit(_describe_batch, filename, nxt, analysis, stop)))
        yield from describe_here(first)
        while pending:
            batch, future = pending.popleft()
            while not wait((future,), timeout=0.05).done:
                checkpoint()
            rows = future.result()
            nxt = tuple(islice(slices, DESCRIPTOR_BATCH_SIZE))
            if nxt:
                pending.append((nxt, pool.submit(_describe_batch, filename, nxt, analysis, stop)))
            for (start, end), row in zip(batch, rows):
                report(start)
                yield start, end, row
    finally:
        stop.set()
        for _, future in pending:
            future.cancel()


def _analyze_file(corpus_id, filename, parent, settings, stop):
    if stop.is_set():
        raise CancelledError()
    try:
        with AudioReader(filename) as source:
            info = source.info
            if info.frames < 1:
                raise ValueError('The audio file is empty.')
            analysis = _analysis_window(info.sample_rate)
            bank_entry = ('./' + filename.relative_to(parent).as_posix()
                          if filename.is_relative_to(parent) else str(filename))

            def check_stop(_frame):
                if stop.is_set():
                    raise CancelledError()

            file_infos = []
            file_descriptors = array('d')
            for index, (start, end) in enumerate(_slice_ranges(source, settings, analysis[0], check_stop), 1):
                if stop.is_set():
                    raise CancelledError()
                file_descriptors.extend(_describe(source, start, end, *analysis))
                file_infos.append((f'{corpus_id} {index}',
                                   [info.channels, info.sample_rate,
                                    1000 * (end - start) / info.sample_rate,
                                    start, end - 1, corpus_id]))
            return bank_entry, file_infos, file_descriptors
    except (OSError, ValueError) as error:
        raise ValueError(f'Cannot analyze {filename}: {error}') from error


def _project_to_xyz(features):
    """Standardize the owned descriptor matrix in place and project to XYZ."""
    features -= features.mean(axis=0)
    spread = features.std(axis=0)
    varying = spread > 1e-6
    np.divide(features, spread, out=features, where=varying)
    features[:, ~varying] = 0
    _, components = np.linalg.eigh(features.T @ features)
    axes = components[:, -3:][:, ::-1]
    # Resolve eigenvector sign ambiguity so repeat builds use the same orientation.
    axes *= np.sign(axes[np.argmax(np.abs(axes), axis=0), np.arange(3)])
    points = features @ axes
    points -= (points.min(axis=0) + points.max(axis=0)) / 2
    # Use the same scale on all three axes to preserve nearest-neighbor distances.
    points /= max(float(np.max(np.abs(points))), 1e-5)
    return points


def build_corpus(sources, destination, settings=CorpusAnalysis(), *, progress=None, cancelled=None):
    """Analyze files or folders, then atomically publish a reusable corpus JSON.

    ``progress`` receives a fraction and display message. ``cancelled`` is a
    callable returning True when analysis should stop.
    """
    def checkpoint(fraction=None, message=''):
        if cancelled is not None and cancelled():
            raise CancelledError()
        if fraction is not None and progress is not None:
            progress(fraction, message)

    path = Path(destination).expanduser().absolute()
    if path.suffix.lower() != '.json':
        raise ValueError('Save the corpus with a .json extension.')
    checkpoint(0, 'Finding audio files…')
    files = _audio_paths(sources, checkpoint)
    if not files:
        raise ValueError('The selection contains no supported audio files.')
    if path.resolve() in files:
        raise ValueError('Choose a different path for the corpus JSON.')

    infos, banks = {}, {}
    descriptors = array('d')
    parent = path.parent.resolve()
    file_fraction = 0.96 / len(files)
    cpu_count = os.cpu_count() or 1
    if len(files) > 1 and cpu_count > 1:
        workers = min(len(files), MAX_ANALYSIS_WORKERS, cpu_count)
        max_in_flight = workers * 2
        stop = Event()
        pending = deque()
        file_iter = iter(enumerate(files, 1))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='Cecilia corpus analysis') as pool:
            try:
                while len(pending) < max_in_flight:
                    item = next(file_iter, None)
                    if item is None:
                        break
                    corpus_id, filename = item
                    pending.append((corpus_id, filename,
                                    pool.submit(_analyze_file, corpus_id, filename, parent, settings, stop)))
                while pending:
                    corpus_id, filename, future = pending.popleft()
                    message = f'Analyzing {filename.name}…'
                    checkpoint((corpus_id - 1) * file_fraction, message)
                    while not wait((future,), timeout=0.05).done:
                        checkpoint()
                    bank_entry, file_infos, file_descriptors = future.result()
                    banks[str(corpus_id)] = bank_entry
                    descriptors.extend(file_descriptors)
                    for key, value in file_infos:
                        infos[key] = value
                    checkpoint(corpus_id * file_fraction, message)
                    item = next(file_iter, None)
                    if item is not None:
                        nxt_id, nxt_file = item
                        pending.append((nxt_id, nxt_file,
                                        pool.submit(_analyze_file, nxt_id, nxt_file, parent, settings, stop)))
            finally:
                stop.set()
                for _, _, future in pending:
                    future.cancel()
    else:
        parallel = settings.mode != 'files' and cpu_count > 1
        workers = min(MAX_ANALYSIS_WORKERS, cpu_count) if parallel else 1
        scheduler = (ThreadPoolExecutor(max_workers=workers, thread_name_prefix='Cecilia corpus analysis')
                     if parallel else nullcontext())
        with scheduler as pool:
            for corpus_id, filename in enumerate(files, 1):
                message = f'Analyzing {filename.name}…'
                checkpoint((corpus_id - 1) * file_fraction, message)
                try:
                    with AudioReader(filename) as source:
                        info = source.info
                        if info.frames < 1:
                            raise ValueError('The audio file is empty.')
                        analysis = _analysis_window(info.sample_rate)
                        banks[str(corpus_id)] = ('./' + filename.relative_to(parent).as_posix()
                                                 if filename.is_relative_to(parent) else str(filename))
                        onset_fraction = 0.5 if settings.mode == 'onsets' else 0.0

                        def detect_progress(frame):
                            checkpoint((corpus_id - 1 + onset_fraction * frame / info.frames) * file_fraction, message)

                        def describe_progress(frame):
                            part = onset_fraction + (1 - onset_fraction) * frame / info.frames
                            checkpoint((corpus_id - 1 + part) * file_fraction, message)

                        slices = _slice_ranges(source, settings, analysis[0], detect_progress)
                        results = _described_slices(source, filename, slices, analysis, describe_progress,
                                                    checkpoint, pool, max_in_flight=workers * 2)
                        with closing(results):
                            for index, (start, end, row) in enumerate(results, 1):
                                descriptors.extend(row)
                                infos[f'{corpus_id} {index}'] = [info.channels, info.sample_rate,
                                                                1000 * (end - start) / info.sample_rate,
                                                                start, end - 1, corpus_id]
                except (OSError, ValueError) as error:
                    raise ValueError(f'Cannot analyze {filename}: {error}') from error
    checkpoint(0.97, 'Arranging the corpus in 3D…')
    coordinates = _project_to_xyz(np.frombuffer(descriptors, dtype=np.float64).reshape(-1, DESCRIPTOR_COUNT))
    del descriptors
    document = {
        'Corpus3D': {'cols': 3, 'data': {key: row.tolist() for key, row in zip(infos, coordinates)}},
        'CorpusInfos': {'cols': 6, 'data': infos},
        'CeciliaAudioBanks': banks,
        'CeciliaCorpus': {'version': 1, 'mode': settings.mode, 'seconds': settings.seconds,
                          'sensitivity': settings.sensitivity},
    }
    del coordinates
    checkpoint(0.99, 'Saving the corpus…')
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=parent,
                                prefix='.cecilia-corpus-', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(document, stream, ensure_ascii=False, allow_nan=False)
            stream.write('\n')
        checkpoint()
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path
