"""Shared audio-file import and phase-driven wavetable playback."""

from collections import defaultdict

import numpy as np

from .AudioFileIO import AudioReader, BLOCK_SAMPLES
from .constants import FFT_SIZES, MAX_FFT_SIZE


FRAME_SIZES = ["Single Cycle", *FFT_SIZES[2:]]
WAVETABLE_BANK_CHOICES = ["Auto", "Built-in", "A Only", "B Only"]
MAX_FRAMES = 512
TABLE_SIZE = 1024
HARMONIC_BANDS = (1, 8, 32, 128, 384)
# Keep each native matrix page small (16 rows = 16k Python floats transiently)
# so pymalloc/libmalloc arenas do not inflate RSS while filling pyo.NewMatrix.
CORPUS_PAGE_ROWS = 16
BUILTIN_PARTIALS = (
    [1.0],
    [(-1) ** ((n - 1) // 2) / n ** 2 if n % 2 else 0.0 for n in range(1, 25)],
    [0.85 / n if n % 2 else 0.0 for n in range(1, 25)],
    [0.8 * (-1) ** (n + 1) / n for n in range(1, 25)],
)


def _read_cycle(source, start, length, progress=None):
    if length <= MAX_FFT_SIZE:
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


def read_bank(path, offset, frame_size, *, max_frames=MAX_FRAMES, progress=None):
    """Read the first channel of a file into a bank of harmonic spectra."""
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
        harmonics = np.zeros((len(rows), HARMONIC_BANDS[-1] + 1), dtype=np.complex128)
        cycle_progress = progress if len(rows) == 1 else None
        for row, frame in enumerate(rows):
            cycle = _read_cycle(source, start + int(frame) * length, length, cycle_progress)
            spectrum = _cycle_harmonics(cycle, path)
            harmonics[row, :len(spectrum)] = spectrum
            if progress is not None:
                progress((row + 1) / len(rows))
        return harmonics


def load_wavetable(module):
    """Read the selected optional audio slots in scan order."""
    slots = {"Auto": ("tablea", "tableb"), "Built-in": (),
             "A Only": ("tablea",), "B Only": ("tableb",)}
    sizes = {"tablea": module.framesizea_value, "tableb": module.framesizeb_value}
    banks = []
    for name in slots[module.bank_value]:
        path, offset = module.getFileinSource(name)
        if path:
            label = f"Reading wavetable {name[-1].upper()}"
            banks.append(read_bank(path, offset, sizes[name],
                                   progress=lambda fraction: module.reportPreparation(label, fraction)))
    return np.concatenate(banks) if banks else None


class WavetableBank:
    """One set of band-limited matrices shared by all oscillators and voices."""

    def __init__(self, harmonics, sample_rate, *, progress=None, peak=None):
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

        self.sample_rate = sample_rate
        self.rows = len(harmonics)
        self.width = TABLE_SIZE + 1
        self.matrices = []
        if progress is not None:
            progress(0.0)
        if peak is None:
            # Compute the highest band once to find the peak without an extra
            # full-bank irfft pass, then populate the remaining lower bands.
            top_waves = np.fft.irfft(harmonics[:, :bands[-1] + 1], n=TABLE_SIZE, axis=1)
            raw_peak = float(np.max(np.abs(top_waves)))
            self.peak = raw_peak
            scale = max(raw_peak, np.finfo(float).tiny)
            top_matrix = (bands[-1], NewMatrix(self.width, self.rows, _periodic_rows(top_waves, scale)))
            del top_waves
            done = 1
            if progress is not None:
                progress(done / len(bands))
            for count in bands[:-1]:
                waves = np.fft.irfft(harmonics[:, :count + 1], n=TABLE_SIZE, axis=1)
                self.matrices.append((count, NewMatrix(self.width, self.rows, _periodic_rows(waves, scale))))
                done += 1
                if progress is not None:
                    progress(done / len(bands))
            self.matrices.append(top_matrix)
        else:
            self.peak = float(peak)
            scale = max(self.peak, np.finfo(float).tiny)
            for count in bands:
                waves = np.fft.irfft(harmonics[:, :count + 1], n=TABLE_SIZE, axis=1)
                self.matrices.append((count, NewMatrix(self.width, self.rows, _periodic_rows(waves, scale))))
                if progress is not None:
                    progress(len(self.matrices) / len(bands))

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


def _periodic_rows(waves, peak):
    # Preserve each row's phase wrap independently of the next row.
    periodic = np.empty((waves.shape[0], waves.shape[1] + 1))
    np.divide(waves, peak, out=periodic[:, :-1])
    periodic[:, -1] = periodic[:, 0]
    return periodic.tolist()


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


class CorpusWavetableBank:
    """One band-limited cycle per slice, morphing between neighboring matches."""

    def __init__(self, module, corpus, frame_size):
        from itertools import groupby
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
        harmonic_dtype = np.complex128 if sample_width() == 8 else np.complex64
        page_buf = np.zeros((CORPUS_PAGE_ROWS, HARMONIC_BANDS[-1] + 1), dtype=harmonic_dtype)
        page_fill = 0

        def flush_page():
            nonlocal page_fill
            if not page_fill:
                return
            page = _CorpusWavetablePage(page_buf[:page_fill], module.sr)
            self.pages.append(page)
            self.page_peaks.append(page.peak)
            page_fill = 0

        module.reportPreparation("Building corpus wavetables", 0.0)
        for path, rows in groupby(enumerate(ordered), key=lambda item: item[1][0]):
            with AudioReader(path) as source:
                for row, key in rows:
                    _, start, length = key
                    spectrum = _cycle_harmonics(_read_cycle(source, start, length), path)
                    page_buf[page_fill].fill(0)
                    page_buf[page_fill, :len(spectrum)] = spectrum
                    self.rows.update((entry, row) for entry in groups[key])
                    page_fill += 1
                    if page_fill == CORPUS_PAGE_ROWS:
                        flush_page()
                    module.reportPreparation("Building corpus wavetables", (row + 1) / total_rows)
        flush_page()
        del page_buf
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
