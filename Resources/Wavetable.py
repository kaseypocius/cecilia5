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

    def __init__(self, harmonics, sample_rate, *, progress=None, bounded_fft=False):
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
        if bounded_fft:
            peak = max(float(np.max(np.abs(block))) for block in _wave_blocks(harmonics))
        else:
            full_bank = np.fft.irfft(harmonics, n=TABLE_SIZE, axis=1)
            peak = float(np.max(np.abs(full_bank)))
        peak = max(peak, np.finfo(float).tiny)
        for count in bands:
            partials = harmonics[:, :count + 1]
            if bounded_fft:
                # pyo requires Python rows for one complete matrix. Keep the
                # FFT arrays and normalization copies to one block of rows.
                rows = []
                for waves in _wave_blocks(partials):
                    rows.extend(_periodic_rows(waves, peak))
            else:
                waves = full_bank if count == bands[-1] else np.fft.irfft(partials, n=TABLE_SIZE, axis=1)
                rows = _periodic_rows(waves, peak)
            self.matrices.append((count, NewMatrix(self.width, self.rows, rows)))
            del rows
            if progress is not None:
                progress(len(self.matrices) / len(bands))

    def read(self, phase, position, frequency):
        from .audio import Clip, Interp, MatrixPointer, Sig

        # A phase just under one reaches the guard sample. Position one
        # reaches the final frame without wrapping back to the first.
        # Sig retains the upstream graph, including any modulator matrices.
        x = Sig(phase, mul=TABLE_SIZE / self.width)
        y = Sig(position, mul=(self.rows - 1) / self.rows)
        _, matrix = self.matrices[0]
        signal = MatrixPointer(matrix, x, y)
        for count, matrix in self.matrices[1:]:
            band = MatrixPointer(matrix, x, y)
            limit = 0.46 * self.sample_rate / count
            blend = Clip((limit - frequency) / (0.25 * limit), min=0, max=1)
            signal = Interp(signal, band, blend)
        return signal


def _wave_blocks(harmonics):
    rows_per_block = max(1, BLOCK_SAMPLES // TABLE_SIZE)
    for start in range(0, len(harmonics), rows_per_block):
        yield np.fft.irfft(harmonics[start:start + rows_per_block], n=TABLE_SIZE, axis=1)


def _periodic_rows(waves, peak):
    # Preserve each row's phase wrap independently of the next row.
    return (np.concatenate((waves, waves[:, :1]), axis=1) / peak).tolist()


def corpus_cycles(corpus, frame_size):
    """Group equivalent cycles and keep every slice ID available for matching."""
    limit = None if frame_size == "Single Cycle" else int(frame_size)
    groups = defaultdict(list)
    for entry in corpus.slices:
        length = entry.frame_count if limit is None else min(limit, entry.frame_count)
        groups[entry.path, entry.start_frame, length].append(entry)
    return groups


class CorpusWavetableBank:
    """One band-limited cycle per slice, morphing between neighboring matches."""

    def __init__(self, module, corpus, frame_size):
        from itertools import groupby

        groups = corpus_cycles(corpus, frame_size)
        # Keep each source open while its ranges are read; all IDs referring
        # to the same waveform share one native row.
        ordered = sorted(groups, key=lambda key: key[0])
        self.rows = {}
        harmonics = np.zeros((len(groups), HARMONIC_BANDS[-1] + 1), dtype=np.complex128)
        module.reportPreparation("Reading corpus wavetable cycles", 0.0)
        for path, rows in groupby(enumerate(ordered), key=lambda item: item[1][0]):
            with AudioReader(path) as source:
                for row, key in rows:
                    _, start, length = key
                    spectrum = _cycle_harmonics(_read_cycle(source, start, length), path)
                    harmonics[row, :len(spectrum)] = spectrum
                    position = row / max(1, len(groups) - 1)
                    self.rows.update((entry, position) for entry in groups[key])
                    module.reportPreparation("Reading corpus wavetable cycles", (row + 1) / len(groups))
        self.bank = WavetableBank(harmonics, module.sr, bounded_fft=True,
                                  progress=lambda fraction: module.reportPreparation("Building corpus wavetables", fraction))
        self.selection = module.live_slices(corpus)

    def read(self, phase, position, frequency):
        from .audio import Interp

        def render(rows):
            near = self.bank.read(phase, rows[0], frequency)
            next_match = self.bank.read(phase, rows[1], frequency)
            return Interp(near, next_match, position)

        return self.selection.read(lambda pair: [self.rows[entry] for entry in pair], render)
