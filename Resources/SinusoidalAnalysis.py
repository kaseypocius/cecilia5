"""Bounded short-time analysis for partial and noise resynthesis."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np

from .AudioFileIO import AudioReader, mono_centered_frames
from .PrepCache import cached_npz, file_signature, get_prep_cache_dir
from .RenderMemory import preparation_workers


MAX_ANALYSIS_FRAMES = 2048
MAX_SINUSOIDAL_WORKERS = 2
_CHUNK_FRAMES = 64
_NEIGHBOR_OFFSETS = np.r_[-12:-2, 3:13]


@dataclass(frozen=True)
class SinusoidalAnalysis:
    frequencies: np.ndarray
    amplitudes: np.ndarray
    noise_rms: np.ndarray
    band_edges: np.ndarray
    duration: float


def _spectral_peaks(spectrum, maximum):
    power = spectrum.real * spectrum.real + spectrum.imag * spectrum.imag
    peaks = np.flatnonzero((power[1:-1] > power[:-2]) & (power[1:-1] >= power[2:])) + 1
    peaks = peaks[power[peaks] > max(power.max() * 1e-6, 1e-14)]
    strongest = peaks[np.argsort(-power[peaks], kind="stable")[:4 * maximum]]
    # The neighborhood median estimates the noise floor even when another
    # partial is close by. Exclude the center peak's main lobe.
    if len(strongest):
        offsets = _NEIGHBOR_OFFSETS
        interior = (strongest >= 12) & (strongest < len(power) - 12)
        floor = np.empty(len(strongest), dtype=np.float64)
        if interior.any():
            local_in = power[strongest[interior, None] + offsets]
            part = np.partition(local_in, (9, 10), axis=1)
            floor[interior] = 0.5 * (part[:, 9] + part[:, 10])
        if not interior.all():
            for idx in np.flatnonzero(~interior):
                nb = strongest[idx] + offsets
                floor[idx] = float(np.median(power[nb[(nb >= 0) & (nb < len(power))]]))
    else:
        floor = np.empty(0)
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


def _analyze_chunk_stage1(path, offset, length, chunk_centers, size, window, max_peaks):
    count = len(chunk_centers)
    frames = np.empty((count, size), dtype=np.float64)
    with AudioReader(path) as source:
        for idx, frame in enumerate(mono_centered_frames(source, offset, length, chunk_centers, size)):
            frames[idx] = frame
    frames *= window
    spectra = np.fft.rfft(frames, axis=1)
    peaks_list = [_spectral_peaks(spectra[idx], max_peaks) for idx in range(count)]
    return spectra, peaks_list


def _analyze_chunk_stage2(spectra, chunk_tasks, size, audible_bands, audible, power_scale, num_bands):
    results = []
    for idx, sel_peaks, new_positions in chunk_tasks:
        strength, residual = _subtract_partials(spectra[idx], sel_peaks, new_positions, size)
        power = residual.real * residual.real + residual.imag * residual.imag
        power[-1] *= 0.5  # Nyquist is its own negative-frequency partner.
        energy = np.bincount(audible_bands, weights=power[audible], minlength=num_bands)
        results.append((strength, np.sqrt(energy * power_scale)))
    return results


def analyze_recording(path, offset, seconds, size, tracks, output_rate, *, frame_limit=None, progress=None):
    """Analyze a mono mixdown with a uniformly spaced grid at the source rate."""
    if get_prep_cache_dir() is not None:
        try:
            sig = file_signature(path)
        except OSError:
            sig = None
        if sig is not None:
            est_bytes = (MAX_ANALYSIS_FRAMES * (tracks * 2 + 13) + 14) * 8 + 4096
            key = ("sinusoidal_recording_v1", sig, float(offset), float(seconds),
                   int(size), int(tracks), float(output_rate),
                   None if frame_limit is None else int(frame_limit))

            def _compute():
                return _analyze_recording_uncached(
                    path, offset, seconds, size, tracks, output_rate,
                    frame_limit=frame_limit, progress=progress)

            def _pack(res):
                return {
                    "frequencies": res.frequencies,
                    "amplitudes": res.amplitudes,
                    "noise_rms": res.noise_rms,
                    "band_edges": res.band_edges,
                    "duration": np.array(res.duration, dtype=np.float64),
                }

            def _unpack(archive):
                if progress is not None:
                    progress(1.0)
                return SinusoidalAnalysis(
                    archive["frequencies"],
                    archive["amplitudes"],
                    archive["noise_rms"],
                    archive["band_edges"],
                    float(archive["duration"]),
                )

            on_wait = (lambda: progress(0.0)) if progress is not None else None
            return cached_npz(key, _compute, pack_fn=_pack, unpack_fn=_unpack,
                              estimated_bytes=est_bytes, on_wait=on_wait)
    return _analyze_recording_uncached(
        path, offset, seconds, size, tracks, output_rate,
        frame_limit=frame_limit, progress=progress)


def _analyze_recording_uncached(path, offset, seconds, size, tracks, output_rate, *, frame_limit=None, progress=None):
    if progress is not None:
        progress(0.0)
    with AudioReader(path) as source:
        rate = source.info.sample_rate
        offset = max(0, round(offset * rate))
        length = min(source.info.frames - offset, round(seconds * rate))
        if frame_limit is not None:
            length = min(length, frame_limit)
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
        audible_bands = bands[audible]
        num_bands = len(band_edges) - 1

        bins = np.ones((count, tracks))
        amplitudes = np.zeros_like(bins)
        noise_rms = np.empty((count, num_bands))
        previous = np.ones(tracks)
        active = occupied = np.zeros(tracks, dtype=bool)

        cpu_count = preparation_workers()
        if count >= _CHUNK_FRAMES * 2 and cpu_count > 1:
            max_peaks = tracks * 3
            workers = min(MAX_SINUSOIDAL_WORKERS, cpu_count)
            chunk_ranges = [(start, min(start + _CHUNK_FRAMES, count))
                            for start in range(0, count, _CHUNK_FRAMES)]
            range_iter = iter(chunk_ranges)
            stage1 = deque()
            stage2 = deque()

            def _drain_one_stage2():
                s_start, s_selected, fut2 = stage2.popleft()
                for idx, (strength, rms) in enumerate(fut2.result()):
                    row = s_start + idx
                    amplitudes[row, s_selected[idx]] = strength
                    noise_rms[row] = rms
                if progress is not None:
                    progress((s_start + len(s_selected)) / count)

            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="Cecilia sinusoidal") as pool:
                while len(stage1) < workers:
                    item = next(range_iter, None)
                    if item is None:
                        break
                    c_start, c_end = item
                    stage1.append((c_start, pool.submit(
                        _analyze_chunk_stage1, path, offset, length,
                        centers[c_start:c_end], size, window, max_peaks)))
                while stage1:
                    c_start, fut1 = stage1.popleft()
                    spectra, peaks_list = fut1.result()
                    item = next(range_iter, None)
                    if item is not None:
                        n_start, n_end = item
                        stage1.append((n_start, pool.submit(
                            _analyze_chunk_stage1, path, offset, length,
                            centers[n_start:n_end], size, window, max_peaks)))

                    chunk_tasks = []
                    chunk_selected = []
                    for idx, (peaks, positions) in enumerate(peaks_list):
                        row = c_start + idx
                        assigned = _match_tracks(positions, previous, active, ~occupied)
                        selected = assigned >= 0
                        new_positions = positions[assigned[selected]]
                        bins[row] = previous
                        bins[row, selected] = new_positions
                        if row:
                            starting = selected & ~active
                            bins[row - 1, starting] = bins[row, starting]
                        previous = bins[row]
                        occupied = active | selected
                        active = selected
                        chunk_selected.append(selected)
                        chunk_tasks.append((idx, peaks[assigned[selected]], new_positions))

                    stage2.append((c_start, chunk_selected, pool.submit(
                        _analyze_chunk_stage2, spectra, chunk_tasks, size,
                        audible_bands, audible, power_scale, num_bands)))
                    if len(stage2) >= workers:
                        _drain_one_stage2()
                while stage2:
                    _drain_one_stage2()
        else:
            for row, frame in enumerate(mono_centered_frames(source, offset, length, centers, size)):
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

                power = residual.real * residual.real + residual.imag * residual.imag
                power[-1] *= 0.5  # Nyquist is its own negative-frequency partner.
                energy = np.bincount(audible_bands, weights=power[audible], minlength=num_bands)
                noise_rms[row] = np.sqrt(energy * power_scale)
                if progress is not None:
                    progress((row + 1) / count)

    return SinusoidalAnalysis((bins * hz_per_bin).T, amplitudes.T, noise_rms.T,
                              band_edges, length / rate)
