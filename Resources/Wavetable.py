"""Shared audio-file import and phase-driven wavetable playback."""

from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from itertools import groupby, islice
import hashlib
import json
import math
import os
import struct

import numpy as np

from .AudioFileIO import AudioReader, BLOCK_SAMPLES
from .PrepCache import cached_file, cached_npy, file_signature, get_prep_cache_dir
from .RenderMemory import preparation_workers
from .constants import FFT_SIZES, MAX_FFT_SIZE


FRAME_SIZES = ["Single Cycle", *FFT_SIZES[2:]]
WAVETABLE_BANK_CHOICES = ["Auto", "Built-in", "A Only", "B Only"]
MAX_FRAMES = 512
TABLE_SIZE = 1024
HARMONIC_BANDS = (1, 8, 32, 128, 384)
# Page boundaries determine the gain and the exact table positions used by pyo.
CORPUS_PAGE_ROWS = 16
MAX_WAVETABLE_WORKERS = 4
BUILTIN_PARTIALS = (
    [1.0],
    [(-1) ** ((n - 1) // 2) / n ** 2 if n % 2 else 0.0 for n in range(1, 25)],
    [0.85 / n if n % 2 else 0.0 for n in range(1, 25)],
    [0.8 * (-1) ** (n + 1) / n for n in range(1, 25)],
)


def _read_cycle(source, start, length, progress=None):
    if length <= MAX_FFT_SIZE:
        if length <= source.block_frames:
            source.seek(start)
            block = source.read(length)
            return block[:, 0]
        cycle = np.empty(length)
        position = 0
        for block in source.blocks(start, length):
            cycle[position:position + len(block)] = block[:, 0]
            position += len(block)
        return cycle

    # Average a long single cycle into phase bins using bounded reads.
    bins = MAX_FFT_SIZE
    sums = np.zeros(bins)
    counts = np.zeros(bins, dtype=np.int64)
    position = 0
    for block in source.blocks(start, length):
        indices = (position + np.arange(len(block), dtype=np.int64)) * bins // length
        counts += np.bincount(indices, minlength=bins)
        sums += np.bincount(indices, weights=block[:, 0], minlength=bins)
        position += len(block)
        if progress is not None and position < length:
            progress(position / length)
    return sums / counts


def _cycle_harmonics(cycle, path, *, maximum=HARMONIC_BANDS[-1]):
    if not np.isfinite(cycle).all():
        raise ValueError(f"Wavetable samples must be finite: {path}")
    spectrum = np.fft.rfft(cycle) / len(cycle)
    spectrum[0] = 0
    if len(cycle) % 2 == 0:
        # The source's Nyquist bin has no negative-frequency partner.
        spectrum[-1] *= 0.5
    return spectrum if maximum is None else spectrum[:maximum + 1]


def read_slice_spectrum(entry, frame_size):
    """Read one complete spectrum within the selected slice bounds."""
    length = entry.frame_count if frame_size == "Single Cycle" else min(int(frame_size), entry.frame_count)
    with AudioReader(entry.path) as source:
        return _cycle_harmonics(_read_cycle(source, entry.start_frame, length), entry.path, maximum=None)


def _batch_harmonics(cycles, path, *, maximum=HARMONIC_BANDS[-1]):
    if cycles.size and not (math.isfinite(float(cycles.min())) and math.isfinite(float(cycles.max()))):
        raise ValueError(f"Wavetable samples must be finite: {path}")
    length = cycles.shape[1]
    spectrum = np.fft.rfft(cycles, axis=1) / length
    spectrum[:, 0] = 0
    if length % 2 == 0:
        # The source's Nyquist bin has no negative-frequency partner.
        spectrum[:, -1] *= 0.5
    return spectrum if maximum is None else spectrum[:, :maximum + 1]


def read_bank(path, offset, frame_size, *, max_frames=MAX_FRAMES, progress=None):
    """Read the first channel of a file into a bank of harmonic spectra."""
    if get_prep_cache_dir() is not None:
        try:
            sig = file_signature(path)
        except OSError:
            sig = None
        if sig is not None:
            key = ("wavetable_read_bank_v1", sig, float(offset), str(frame_size), int(max_frames))
            est_bytes = int(max_frames) * (HARMONIC_BANDS[-1] + 1) * 16 + 4096
            hit = [True]

            def _compute():
                hit[0] = False
                return _read_bank_uncached(path, offset, frame_size, max_frames=max_frames, progress=progress)

            on_wait = (lambda: progress(0.0)) if progress is not None else None
            result = cached_npy(key, _compute, estimated_bytes=est_bytes, on_wait=on_wait)
            if hit[0] and progress is not None:
                progress(1.0)
            return result
    return _read_bank_uncached(path, offset, frame_size, max_frames=max_frames, progress=progress)


def _read_bank_uncached(path, offset, frame_size, *, max_frames=MAX_FRAMES, progress=None):
    if progress is not None:
        progress(0.0)
    with AudioReader(path) as source:
        start = max(0, round(offset * source.info.sample_rate))
        available = source.info.frames - start
        if available < 2:
            raise ValueError(f"A wavetable needs at least two samples after the offset: {path}")
        length = available if frame_size == "Single Cycle" else min(available, int(frame_size))
        count = available // length
        # Retain both endpoints when reducing a large bank to the scan grid.
        rows = np.linspace(0, count - 1, min(count, max_frames), dtype=np.int64)
        total_rows = len(rows)
        harmonics = np.zeros((total_rows, HARMONIC_BANDS[-1] + 1), dtype=np.complex128)
        if length <= MAX_FFT_SIZE and total_rows >= 8:
            chunk_rows = max(1, min(64, BLOCK_SAMPLES // max(1, length * source.info.channels)))
            if chunk_rows < 2:
                chunk_rows = min(16, total_rows)
            buf = np.empty((chunk_rows, length), dtype=np.float64)
            pos = 0
            while pos < total_rows:
                end = min(total_rows, pos + chunk_rows)
                batch_rows = rows[pos:end]
                n = end - pos
                first_frame = int(batch_rows[0])
                if n > 1 and int(batch_rows[-1]) - first_frame == n - 1 and n * length <= source.block_frames:
                    source.seek(start + first_frame * length)
                    raw = source.read(n * length)[:, 0]
                    view = raw.reshape(n, length)
                else:
                    view = buf[:n]
                    for idx, frame in enumerate(batch_rows):
                        view[idx] = _read_cycle(source, start + int(frame) * length, length)
                spec = _batch_harmonics(view, path)
                harmonics[pos:end, :spec.shape[1]] = spec
                pos = end
                if progress is not None:
                    progress(pos / total_rows)
            return harmonics

        cycle_progress = progress if total_rows == 1 else None
        for row, frame in enumerate(rows):
            cycle = _read_cycle(source, start + int(frame) * length, length, cycle_progress)
            spectrum = _cycle_harmonics(cycle, path)
            harmonics[row, :len(spectrum)] = spectrum
            if progress is not None:
                progress((row + 1) / total_rows)
        return harmonics


def load_wavetable(module):
    """Read the selected optional audio slots in scan order."""
    slots = {"Auto": ("tablea", "tableb"), "Built-in": (),
             "A Only": ("tablea",), "B Only": ("tableb",)}
    sizes = {"tablea": module.framesizea_value, "tableb": module.framesizeb_value}
    selected = []
    for name in slots[module.bank_value]:
        path, offset = module.getFileinSource(name)
        if path:
            selected.append((name, path, offset, sizes[name]))
    if not selected:
        return None
    if len(selected) == 2 and preparation_workers() > 1:
        module.reportPreparation("Reading wavetables A & B", 0.0)
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="Cecilia wavetable load") as pool:
            futures = [pool.submit(read_bank, path, offset, fsize) for _, path, offset, fsize in selected]
            banks = [future.result() for future in futures]
        module.reportPreparation("Reading wavetables A & B", 1.0)
        return np.concatenate(banks)
    banks = []
    for name, path, offset, fsize in selected:
        label = f"Reading wavetable {name[-1].upper()}"
        banks.append(read_bank(path, offset, fsize,
                               progress=lambda fraction, lbl=label: module.reportPreparation(lbl, fraction)))
    return np.concatenate(banks)


def _active_harmonic_bands(bands, sample_rate, freq_range):
    """Return the subset of harmonic bands with non-zero blend weight over freq_range."""
    if freq_range is None or len(bands) <= 1:
        return bands
    min_f, max_f = freq_range
    active = [bands[0]]
    for count in bands[1:]:
        limit = 0.46 * sample_rate / count
        if max_f < 0.749 * limit:
            active = [count]
        elif min_f <= 1.001 * limit:
            active.append(count)
    return tuple(active)


class WavetableBank:
    """One set of band-limited matrices shared by all oscillators and voices."""

    def __init__(self, harmonics, sample_rate, *, progress=None, peak=None, freq_range=None):
        # Use the precision selected by Cecilia's audio server.
        from .audio import NewMatrix

        if harmonics is None:
            bands = (1, 6, 24)
            harmonics = np.zeros((len(BUILTIN_PARTIALS), 25), dtype=np.complex128)
            for row, partials in enumerate(BUILTIN_PARTIALS):
                harmonics[row, 1:len(partials) + 1] = -0.5j * np.asarray(partials)
        else:
            bands = tuple(sorted({min(count, harmonics.shape[1] - 1) for count in HARMONIC_BANDS}))
        if len(harmonics) == 1:
            harmonics = np.repeat(harmonics, 2, axis=0)

        active_bands = _active_harmonic_bands(bands, sample_rate, freq_range)
        self.sample_rate = sample_rate
        self.rows = len(harmonics)
        self.width = TABLE_SIZE + 1
        self.matrices = []
        if progress is not None:
            progress(0.0)
        cpu_count = preparation_workers()
        use_pool = self.rows >= 64 and len(active_bands) > 1 and cpu_count > 1

        def _band_periodic(count, scale):
            waves = np.fft.irfft(harmonics[:, :count + 1], n=TABLE_SIZE, axis=1)
            return _periodic_array(waves, scale)

        if peak is None:
            # Compute the highest band once to find the peak without an extra
            # full-bank irfft pass, then populate only the active bands.
            top_waves = np.fft.irfft(harmonics[:, :bands[-1] + 1], n=TABLE_SIZE, axis=1)
            raw_peak = float(np.max(np.abs(top_waves)))
            self.peak = raw_peak
            scale = max(raw_peak, np.finfo(float).tiny)
            need_top = bands[-1] in active_bands
            lower_bands = tuple(c for c in active_bands if c != bands[-1])
            if not need_top:
                del top_waves
                top_matrix = None
                done = 0
            else:
                done = 1
            total_steps = len(active_bands)
            if use_pool and lower_bands:
                workers = min(MAX_WAVETABLE_WORKERS, len(lower_bands), cpu_count)
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="Cecilia wavetable") as pool:
                    futures = [(count, pool.submit(_band_periodic, count, scale)) for count in lower_bands]
                    if need_top:
                        top_matrix = (bands[-1], NewMatrix(self.width, self.rows, _periodic_array(top_waves, scale).tolist()))
                        del top_waves
                        if progress is not None:
                            progress(done / total_steps)
                    for count, future in futures:
                        self.matrices.append((count, NewMatrix(self.width, self.rows, future.result().tolist())))
                        done += 1
                        if progress is not None:
                            progress(done / total_steps)
            else:
                if need_top:
                    top_matrix = (bands[-1], NewMatrix(self.width, self.rows, _periodic_array(top_waves, scale).tolist()))
                    del top_waves
                    if progress is not None:
                        progress(done / total_steps)
                for count in lower_bands:
                    self.matrices.append((count, NewMatrix(self.width, self.rows, _band_periodic(count, scale).tolist())))
                    done += 1
                    if progress is not None:
                        progress(done / total_steps)
            if top_matrix is not None:
                self.matrices.append(top_matrix)
        else:
            self.peak = float(peak)
            scale = max(self.peak, np.finfo(float).tiny)
            total_steps = len(active_bands)
            if use_pool:
                workers = min(MAX_WAVETABLE_WORKERS, len(active_bands), cpu_count)
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="Cecilia wavetable") as pool:
                    futures = [(count, pool.submit(_band_periodic, count, scale)) for count in active_bands]
                    for count, future in futures:
                        self.matrices.append((count, NewMatrix(self.width, self.rows, future.result().tolist())))
                        if progress is not None:
                            progress(len(self.matrices) / total_steps)
            else:
                for count in active_bands:
                    self.matrices.append((count, NewMatrix(self.width, self.rows, _band_periodic(count, scale).tolist())))
                    if progress is not None:
                        progress(len(self.matrices) / total_steps)

    def read(self, phase, position, frequency):
        from .audio import Sig

        # Position one reaches the final frame without wrapping to the first.
        y = Sig(position, mul=(self.rows - 1) / self.rows)
        return self._read_at(phase, y, frequency)[0]

    def _read_at(self, phase, y, frequency):
        from .audio import Clip, Interp, MatrixPointer, Sig

        # A phase just under one reaches the guard sample.
        # Sig retains the upstream graph, including any modulator matrices.
        x = Sig(phase, mul=TABLE_SIZE / self.width)
        _, matrix = self.matrices[0]
        signal = MatrixPointer(matrix, x, y)
        readers = [signal]
        for count, matrix in self.matrices[1:]:
            band = MatrixPointer(matrix, x, y)
            readers.append(band)
            limit = 0.46 * self.sample_rate / count
            blend = Clip(Sig(frequency, mul=-4.0 / limit, add=4.0), min=0, max=1)
            signal = Interp(signal, band, blend)
        return signal, readers


def _wave_blocks(harmonics):
    rows_per_block = max(1, BLOCK_SAMPLES // TABLE_SIZE)
    for start in range(0, len(harmonics), rows_per_block):
        yield np.fft.irfft(harmonics[start:start + rows_per_block], n=TABLE_SIZE, axis=1)


def _bank_peak(harmonics):
    peak = max(float(np.max(np.abs(block))) for block in _wave_blocks(harmonics))
    return max(peak, np.finfo(float).tiny)


def _periodic_array(waves, peak):
    # Preserve each row's phase wrap independently of the next row.
    periodic = np.empty((waves.shape[0], waves.shape[1] + 1))
    np.divide(waves, peak, out=periodic[:, :-1])
    periodic[:, -1] = periodic[:, 0]
    return periodic


def _periodic_rows(waves, peak):
    return _periodic_array(waves, peak).tolist()


def corpus_cycles(corpus, frame_size):
    """Group equivalent cycles and keep every slice ID available for matching."""
    limit = None if frame_size == "Single Cycle" else int(frame_size)
    groups = defaultdict(list)
    for entry in corpus.slices:
        length = entry.frame_count if limit is None else min(limit, entry.frame_count)
        groups[entry.path, entry.start_frame, length].append(entry)
    return groups


def _padded_rows(rows):
    return max(2, 1 << (rows - 1).bit_length())


def corpus_bank_bytes(rows, sample_width):
    if rows <= 0:
        return 0
    page_rows = min(rows, CORPUS_PAGE_ROWS)
    # CorpusWavetableBank stores each page's bands in contiguous 1D DataTables
    # filled zero-copy via getTableStream() (no NewMatrix Python float boxing).
    native = rows * len(HARMONIC_BANDS) * ((TABLE_SIZE + 1) * sample_width + 256)
    harmonics = page_rows * (HARMONIC_BANDS[-1] + 1) * (2 * sample_width)
    scratch = page_rows * (TABLE_SIZE + 1) * 8
    return native + harmonics + scratch


def _read_corpus_harmonics(source, keys, rows):
    """Fill one file's rows in page order, batching only equal-length cycles."""
    rows.fill(0)
    first = 0
    while first < len(keys):
        path, start, length = keys[first]
        # Bound FFT scratch per helper, including very long Single Cycle inputs.
        limit = min(len(keys), first + max(1, MAX_FFT_SIZE // length))
        end = first + 1
        contiguous = True
        while end < limit and keys[end][2] == length:
            contiguous &= keys[end][1] == keys[end - 1][1] + length
            end += 1
        count = end - first
        if count == 1:
            spectrum = _cycle_harmonics(_read_cycle(source, start, length), path)
            rows[first, :len(spectrum)] = spectrum
        else:
            if contiguous and count * length <= source.block_frames:
                source.seek(start)
                cycles = source.read(count * length)[:, 0].reshape(count, length)
            else:
                cycles = np.empty((count, length), dtype=np.float64)
                for i in range(first, end):
                    cycles[i - first] = _read_cycle(source, keys[i][1], length)
            spectra = _batch_harmonics(cycles, path)
            rows[first:end, :spectra.shape[1]] = spectra
            del cycles, spectra
        first = end


def _compute_corpus_page(page_keys, harmonic_dtype, sample_dtype):
    """Read slices and compute normalized periodic band arrays for one corpus page."""
    count = len(page_keys)
    harmonics = np.empty((count, HARMONIC_BANDS[-1] + 1), dtype=harmonic_dtype)
    idx = 0
    for path, items in groupby(page_keys, key=lambda key: key[0]):
        with AudioReader(path) as source:
            keys = list(items)
            _read_corpus_harmonics(source, keys, harmonics[idx:idx + len(keys)])
            idx += len(keys)
    bands = tuple(sorted({min(band, harmonics.shape[1] - 1) for band in HARMONIC_BANDS}))
    top_waves = np.fft.irfft(harmonics[:, :bands[-1] + 1], n=TABLE_SIZE, axis=1)
    raw_peak = float(np.max(np.abs(top_waves)))
    inv_scale = 1.0 / max(raw_peak, np.finfo(float).tiny)
    band_arrays = []
    for band in bands[:-1]:
        waves = np.fft.irfft(harmonics[:, :band + 1], n=TABLE_SIZE, axis=1)
        periodic = np.empty((count, TABLE_SIZE + 1), dtype=sample_dtype)
        np.multiply(waves, inv_scale, out=periodic[:, :-1])
        periodic[:, -1] = periodic[:, 0]
        band_arrays.append((band, periodic))
    periodic = np.empty((count, TABLE_SIZE + 1), dtype=sample_dtype)
    np.multiply(top_waves, inv_scale, out=periodic[:, :-1])
    periodic[:, -1] = periodic[:, 0]
    band_arrays.append((bands[-1], periodic))
    return raw_peak, band_arrays


class _CorpusWavetablePage:
    """One page of band-limited wavetable rows stored in zero-copy 1D DataTables."""

    def __init__(self, harmonics, sample_rate):
        from .audio import DataTable

        bands = tuple(sorted({min(count, harmonics.shape[1] - 1) for count in HARMONIC_BANDS}))
        self.sample_rate = sample_rate
        self.rows = len(harmonics)
        self.width = TABLE_SIZE + 1
        self.size = self.rows * self.width
        self.tables = []

        top_waves = np.fft.irfft(harmonics[:, :bands[-1] + 1], n=TABLE_SIZE, axis=1)
        raw_peak = float(np.max(np.abs(top_waves)))
        self.peak = raw_peak
        inv_scale = 1.0 / max(raw_peak, np.finfo(float).tiny)

        def _make_table(waves):
            dt = DataTable(size=self.size)
            view = np.asarray(dt._base_objs[0].getTableStream()).reshape(self.rows, self.width)
            np.multiply(waves, inv_scale, out=view[:, :-1])
            view[:, -1] = view[:, 0]
            return dt

        top_table = (bands[-1], _make_table(top_waves))
        del top_waves
        for count in bands[:-1]:
            waves = np.fft.irfft(harmonics[:, :count + 1], n=TABLE_SIZE, axis=1)
            self.tables.append((count, _make_table(waves)))
        self.tables.append(top_table)

    @classmethod
    def _from_arrays(cls, rows, sample_rate, raw_peak, band_arrays):
        from .audio import DataTable

        page = cls.__new__(cls)
        page.sample_rate = sample_rate
        page.rows = rows
        page.width = TABLE_SIZE + 1
        page.size = rows * page.width
        page.peak = raw_peak
        page.tables = []
        for count, periodic in band_arrays:
            dt = DataTable(size=page.size)
            np.asarray(dt._base_objs[0].getTableStream())[:] = periodic.ravel()
            page.tables.append((count, dt))
        return page


class CorpusWavetableBank:
    """One band-limited cycle per slice, morphing between neighboring matches."""

    def __init__(self, module, corpus, frame_size):
        from .RenderMemory import sample_width

        groups = corpus_cycles(corpus, frame_size)
        # Sort by (path, start, length) so file reads stay sequential; all IDs
        # referring to the same waveform share one native row.
        ordered = sorted(groups)
        total_rows = len(ordered)
        self.rows = {}
        self.pages = []
        self.page_peaks = []
        self.sample_rate = module.sr
        width_bytes = sample_width()
        harmonic_dtype = np.complex128 if width_bytes == 8 else np.complex64
        sample_dtype = np.float64 if width_bytes == 8 else np.float32

        module.reportPreparation("Building corpus wavetables", 0.0)
        for row, key in enumerate(ordered):
            self.rows.update((entry, row) for entry in groups[key])

        def _read_exact(fh, dst):
            mv = memoryview(dst).cast("B")
            total = len(mv)
            pos = 0
            while pos < total:
                n = fh.readinto(mv[pos:])
                if not n:
                    raise EOFError("Truncated corpus wavetable cache entry")
                pos += n

        def _build_pages(tmp_path):
            pages = []
            page_peaks = []
            meta_pages = []
            cache_fh = None
            if tmp_path is not None:
                try:
                    cache_fh = open(tmp_path, "wb")
                except OSError:
                    cache_fh = None

            def _record_page(page):
                nonlocal cache_fh
                pages.append(page)
                page_peaks.append(page.peak)
                if cache_fh is not None:
                    try:
                        meta_pages.append((page.rows, float(page.peak), [int(cnt) for cnt, _ in page.tables]))
                        for _, dt in page.tables:
                            cache_fh.write(memoryview(np.asarray(dt._base_objs[0].getTableStream())).cast("B"))
                    except OSError:
                        try:
                            cache_fh.close()
                        except OSError:
                            pass
                        cache_fh = None
                        if tmp_path is not None and os.path.exists(tmp_path):
                            try:
                                os.remove(tmp_path)
                            except OSError:
                                pass

            try:
                page_specs = [ordered[i:i + CORPUS_PAGE_ROWS] for i in range(0, total_rows, CORPUS_PAGE_ROWS)]
                cpu_count = preparation_workers()
                avg_length = (sum(length for _, _, length in ordered) // total_rows) if total_rows else 0
                unique_files = len({path for path, _, _ in ordered})
                if len(page_specs) >= 4 and cpu_count > 1 and (avg_length >= 2048 or unique_files >= 4):
                    workers = min(MAX_WAVETABLE_WORKERS, len(page_specs), cpu_count)
                    max_in_flight = workers * 2
                    pending = deque()
                    spec_iter = iter(page_specs)
                    done_rows = 0
                    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="Cecilia corpus wavetable") as pool:
                        while len(pending) < max_in_flight:
                            keys = next(spec_iter, None)
                            if keys is None:
                                break
                            pending.append((len(keys), pool.submit(_compute_corpus_page, keys, harmonic_dtype, sample_dtype)))
                        while pending:
                            count, future = pending.popleft()
                            raw_peak, band_arrays = future.result()
                            next_keys = next(spec_iter, None)
                            if next_keys is not None:
                                pending.append((len(next_keys), pool.submit(_compute_corpus_page, next_keys, harmonic_dtype, sample_dtype)))
                            page = _CorpusWavetablePage._from_arrays(count, module.sr, raw_peak, band_arrays)
                            _record_page(page)
                            done_rows += count
                            module.reportPreparation("Building corpus wavetables", done_rows / total_rows)
                else:
                    page_buf = np.empty((CORPUS_PAGE_ROWS, HARMONIC_BANDS[-1] + 1), dtype=harmonic_dtype)
                    page_fill = 0
                    done_rows = 0

                    def flush_page():
                        nonlocal page_fill
                        if not page_fill:
                            return
                        page = _CorpusWavetablePage(page_buf[:page_fill], module.sr)
                        _record_page(page)
                        page_fill = 0

                    for path, rows in groupby(ordered, key=lambda key: key[0]):
                        with AudioReader(path) as source:
                            while keys := list(islice(rows, CORPUS_PAGE_ROWS - page_fill)):
                                _read_corpus_harmonics(source, keys, page_buf[page_fill:page_fill + len(keys)])
                                page_fill += len(keys)
                                done_rows += len(keys)
                                if page_fill == CORPUS_PAGE_ROWS:
                                    flush_page()
                                module.reportPreparation("Building corpus wavetables", done_rows / total_rows)
                    flush_page()
                    del page_buf
                if cache_fh is not None:
                    try:
                        footer = json.dumps({
                            "dtype": np.dtype(sample_dtype).str,
                            "width": TABLE_SIZE + 1,
                            "pages": meta_pages,
                        }, separators=(",", ":")).encode("utf-8")
                        cache_fh.write(footer)
                        cache_fh.write(struct.pack("<Q", len(footer)))
                    except OSError:
                        try:
                            cache_fh.close()
                        except OSError:
                            pass
                        cache_fh = None
                        if tmp_path is not None and os.path.exists(tmp_path):
                            try:
                                os.remove(tmp_path)
                            except OSError:
                                pass
            finally:
                if cache_fh is not None:
                    cache_fh.close()
            return pages, page_peaks

        def _load_pages(entry_path):
            from .audio import DataTable

            pages = []
            page_peaks = []
            width = TABLE_SIZE + 1
            expected_dtype = np.dtype(sample_dtype).str
            with open(entry_path, "rb") as fh:
                fh.seek(-8, os.SEEK_END)
                footer_len = struct.unpack("<Q", fh.read(8))[0]
                fh.seek(-(8 + footer_len), os.SEEK_END)
                meta = json.loads(fh.read(footer_len).decode("utf-8"))
                if meta.get("dtype") != expected_dtype or meta.get("width") != width:
                    raise ValueError("Incompatible corpus wavetable cache entry")
                fh.seek(0)
                done_rows = 0
                for count, raw_peak, band_counts in meta["pages"]:
                    page = _CorpusWavetablePage.__new__(_CorpusWavetablePage)
                    page.sample_rate = module.sr
                    page.rows = int(count)
                    page.width = width
                    page.size = page.rows * width
                    page.peak = float(raw_peak)
                    page.tables = []
                    for band_cnt in band_counts:
                        dt = DataTable(size=page.size)
                        _read_exact(fh, np.asarray(dt._base_objs[0].getTableStream()))
                        page.tables.append((int(band_cnt), dt))
                    pages.append(page)
                    page_peaks.append(page.peak)
                    done_rows += page.rows
                    if total_rows:
                        module.reportPreparation("Building corpus wavetables", done_rows / total_rows)
            return pages, page_peaks

        if total_rows and get_prep_cache_dir() is not None:
            try:
                unique_sigs = [file_signature(p) for p in sorted({key[0] for key in ordered})]
                row_hasher = hashlib.sha256()
                for key in ordered:
                    row_hasher.update(f"{key[0]}|{key[1]}|{key[2]}\n".encode("utf-8"))
                cache_key = (
                    "corpus_wavetable_bank_v1", str(frame_size), int(width_bytes),
                    list(HARMONIC_BANDS), int(TABLE_SIZE), int(CORPUS_PAGE_ROWS),
                    unique_sigs, row_hasher.hexdigest(),
                )
            except OSError:
                cache_key = None
            if cache_key is not None:
                est_bytes = total_rows * len(HARMONIC_BANDS) * (TABLE_SIZE + 1) * width_bytes + 65536
                self.pages, self.page_peaks = cached_file(
                    cache_key, ".cwbank",
                    load_fn=_load_pages,
                    compute_and_save_fn=_build_pages,
                    compute_only_fn=lambda: _build_pages(None),
                    estimated_bytes=est_bytes,
                    on_wait=lambda: module.reportPreparation("Waiting for shared corpus wavetables", 0.0),
                )
            else:
                self.pages, self.page_peaks = _build_pages(None)
        else:
            self.pages, self.page_peaks = _build_pages(None)
        global_peak = max(self.page_peaks, default=0.0)
        self.page_gains = [p / global_peak if global_peak > 0.0 else 0.0 for p in self.page_peaks]
        self.selection = module.live_slices(corpus)

    def _row_reader(self, phase, row, frequency):
        from .audio import Clip, Interp, Pointer2, Sig

        def locate(row_index):
            page_idx, offset = divmod(row_index, CORPUS_PAGE_ROWS)
            page = self.pages[page_idx]
            return page, (offset * page.width) / page.size, TABLE_SIZE / page.size, self.page_gains[page_idx]

        page, base_pos, scale_pos, scale = locate(row)
        row_base = Sig(base_pos)
        row_scale = Sig(scale_pos)
        gain = Sig(scale)
        pos = Sig(phase, mul=row_scale, add=row_base)
        _, table = page.tables[0]
        signal = Pointer2(table, pos, interp=2, autosmooth=False)
        readers = [signal]
        for count, table in page.tables[1:]:
            band = Pointer2(table, pos, interp=2, autosmooth=False)
            readers.append(band)
            limit = 0.46 * self.sample_rate / count
            blend = Clip(Sig(frequency, mul=-4.0 / limit, add=4.0), min=0, max=1)
            signal = Interp(signal, band, blend)
        out_sig = Sig(signal, mul=gain)

        def select(row_index):
            nonlocal page
            target, base_pos, scale_pos, scale = locate(row_index)
            if target is not page:
                for reader, (_, target_table) in zip(readers, target.tables):
                    reader.table = target_table
                row_scale.value = scale_pos
                page = target
            row_base.value = base_pos
            gain.value = scale

        return out_sig, select

    def read(self, phase, position, frequency):
        from .audio import Interp

        def render(rows):
            near, select_near = self._row_reader(phase, rows[0], frequency)
            next_match, select_next = self._row_reader(phase, rows[1], frequency)

            def select(target):
                select_near(target[0])
                select_next(target[1])

            return Interp(near, next_match, position), select

        return self.selection.crossfade(lambda pair: tuple(self.rows[entry] for entry in pair), render)
