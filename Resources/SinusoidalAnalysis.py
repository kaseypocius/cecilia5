"""Bounded short-time analysis for partial and noise resynthesis."""

from dataclasses import dataclass

import numpy as np

from .AudioFileIO import AudioReader


MAX_ANALYSIS_FRAMES = 2048


@dataclass(frozen=True)
class SinusoidalAnalysis:
    frequencies: np.ndarray
    amplitudes: np.ndarray
    noise_rms: np.ndarray
    band_edges: np.ndarray
    duration: float


def _centered_frames(source, offset, length, centers, size):
    """Reuse overlapping samples and zero-pad at the ends of the selection."""
    frame = np.zeros(size)
    previous = -2 * size
    for center in centers:
        start = int(center) - size // 2
        shared = max(0, size - (start - previous))
        frame[:shared] = frame[size - shared:]
        frame[shared:] = 0
        read_from = max(0, start + shared)
        read_to = min(length, start + size)
        if read_to > read_from:
            cursor = read_from - start
            for block in source.blocks(offset + read_from, read_to - read_from):
                if not np.isfinite(block).all():
                    raise ValueError("Analysis audio must contain finite samples.")
                frame[cursor:cursor + len(block)] = block.mean(axis=1)
                cursor += len(block)
        yield frame
        previous = start


def _spectral_peaks(spectrum, maximum):
    power = np.abs(spectrum) ** 2
    peaks = np.flatnonzero((power[1:-1] > power[:-2]) & (power[1:-1] >= power[2:])) + 1
    peaks = peaks[power[peaks] > max(power.max() * 1e-6, 1e-14)]
    strongest = peaks[np.argsort(-power[peaks], kind="stable")[:4 * maximum]]
    # The neighborhood median estimates the noise floor even when another
    # partial is close by. Exclude the center peak's main lobe.
    neighbors = strongest[:, None] + np.r_[-12:-2, 3:13]
    valid = (neighbors >= 0) & (neighbors < len(power))
    local = power[np.clip(neighbors, 0, len(power) - 1)]
    floor = np.nanmedian(np.where(valid, local, np.nan), axis=1) if len(strongest) else np.empty(0)
    peaks = strongest[power[strongest] > 14 * floor][:maximum]
    left, middle, right = np.log(np.maximum(power[peaks[:, None] + [-1, 0, 1]], 1e-30)).T
    fractional_bins = peaks + 0.5 * (left - right) / (left - 2 * middle + right)
    return peaks, fractional_bins


def _match_tracks(peaks, previous, active, available):
    """Continue close frequency tracks first, then start the strongest remaining peaks."""
    assignments = np.full(len(previous), -1, dtype=int)
    used = np.zeros(len(peaks), dtype=bool)
    old = np.flatnonzero(active)
    distances = abs(previous[old, None] - peaks) / np.maximum(1.6, 0.04 * previous[old, None])
    rows, columns = np.nonzero(distances <= 1)
    for link in np.argsort(distances[rows, columns], kind="stable"):
        track = old[rows[link]]
        peak = columns[link]
        if assignments[track] < 0 and not used[peak]:
            assignments[track] = peak
            used[peak] = True
    for track, peak in zip(np.flatnonzero(available), np.flatnonzero(~used)):
        assignments[track] = peak
    return assignments


def _hann_kernel(bins, size):
    """DFT of the periodic Hann window at fractional bin offsets."""
    def rectangular(offset):
        # Dirichlet kernel, reduced to one DFT period to avoid zero denominators.
        offset = (offset + size / 2) % size - size / 2
        return (size * np.sinc(offset) / np.sinc(offset / size)
                * np.exp(-1j * np.pi * offset * (size - 1) / size))

    return 0.5 * rectangular(bins) - 0.25 * (rectangular(bins - 1) + rectangular(bins + 1))


def _subtract_partials(spectrum, peaks, positions, size):
    """Fit cosine and sine coefficients to each peak's complex window lobe."""
    bins = peaks[:, None] + np.arange(-4, 5)
    valid = (bins >= 0) & (bins < len(spectrum))
    bins = np.clip(bins, 0, len(spectrum) - 1)
    forward = _hann_kernel(bins - positions[:, None], size)
    backward = _hann_kernel(bins + positions[:, None], size)
    cosine = (forward + backward) * (0.5 * valid)
    sine = (forward - backward) * (-0.5j * valid)

    local = spectrum[bins]
    cc = np.sum(abs(cosine) ** 2, axis=1)
    ss = np.sum(abs(sine) ** 2, axis=1)
    cs = np.sum((cosine.conj() * sine).real, axis=1)
    xc = np.sum((cosine.conj() * local).real, axis=1)
    xs = np.sum((sine.conj() * local).real, axis=1)
    determinant = np.maximum(cc * ss - cs * cs, np.finfo(float).tiny)
    a = (xc * ss - xs * cs) / determinant
    b = (xs * cc - xc * cs) / determinant

    residual = spectrum.copy()
    np.add.at(residual, bins, -(a[:, None] * cosine + b[:, None] * sine))
    return np.hypot(a, b), residual


def analyze_recording(path, offset, seconds, size, tracks, output_rate):
    """Analyze a mono mixdown with a uniformly spaced grid at the source rate."""
    with AudioReader(path) as source:
        rate = source.info.sample_rate
        offset = max(0, round(offset * rate))
        length = min(source.info.frames - offset, round(seconds * rate))
        if length < 1:
            raise ValueError("The analysis needs audio after the recording's start offset.")

        hop = size // 4
        count = min(MAX_ANALYSIS_FRAMES, max(2, 2 + (length - 2) // hop))
        centers = np.linspace(0, length - 1, count).round().astype(int)
        window = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(size) / size)
        power_scale = 2 / (size * np.dot(window, window))
        hz_per_bin = rate / size
        ceiling = min(rate * 0.5, output_rate * 0.46)
        band_edges = np.r_[0, np.geomspace(min(90, ceiling / 8), ceiling, 13)]
        bands = np.searchsorted(band_edges[1:-1], np.arange(size // 2 + 1) * hz_per_bin)
        audible = (np.arange(len(bands)) > 0) & (np.arange(len(bands)) * hz_per_bin <= ceiling)

        bins = np.ones((count, tracks))
        amplitudes = np.zeros_like(bins)
        noise_rms = np.empty((count, len(band_edges) - 1))
        previous = np.ones(tracks)
        active = occupied = np.zeros(tracks, dtype=bool)
        for row, frame in enumerate(_centered_frames(source, offset, length, centers, size)):
            spectrum = np.fft.rfft(frame * window)
            peaks, positions = _spectral_peaks(spectrum, tracks * 3)
            assigned = _match_tracks(positions, previous, active, ~occupied)
            selected = assigned >= 0
            new_positions = positions[assigned[selected]]
            strength, residual = _subtract_partials(spectrum, peaks[assigned[selected]], new_positions, size)

            bins[row] = previous
            bins[row, selected] = new_positions
            amplitudes[row, selected] = strength
            if row:
                starting = selected & ~active
                bins[row - 1, starting] = bins[row, starting]
            previous = bins[row]
            occupied = active | selected
            active = selected

            power = abs(residual) ** 2
            power[-1] *= 0.5  # Nyquist is its own negative-frequency partner.
            energy = np.bincount(bands[audible], weights=power[audible], minlength=noise_rms.shape[1])
            noise_rms[row] = np.sqrt(energy * power_scale)

    return SinusoidalAnalysis((bins * hz_per_bin).T, amplitudes.T, noise_rms.T,
                              band_edges, length / rate)
