"""Load Mosaïque v0.2 corpus metadata without decoding its audio files."""

from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from heapq import heappush, heapreplace, nsmallest
import json
from math import isfinite, sqrt
from operator import index as integer_index
import os
from pathlib import Path

import numpy as np

from .AudioFileIO import AudioReader
from .RenderMemory import preparation_workers


MATCH_BLOCK_SIZE = 16384
PARALLEL_WARP_MIN_SLICES = 65536
MAX_HEADER_PROBE_WORKERS = 4
PARALLEL_HEADER_PROBE_MIN_FILES = 64
SPATIAL_INDEX_MIN_SLICES = 1024
# Direct searches were cheaper than building the tree for roughly 12–17
# lookups on large corpora. Live playback prepares the tree before starting.
_DIRECT_SEARCHES = 16
_SPATIAL_LEAF_SIZE = 128


@dataclass(frozen=True, slots=True)
class Slice:
    corpus_id: int
    slice_id: int
    path: str
    start_frame: int
    frame_count: int
    sample_rate: int
    channels: int
    xyz: tuple[float, float, float]

    @property
    def duration(self):
        return self.frame_count / self.sample_rate


def _uniform_ranks(axis, order=None):
    """Fit evenly spaced ranks to [-1, 1], assigning the average rank to ties."""
    if order is None:
        order = np.argsort(axis, kind='stable')
    # PCA can leave roundoff in axes with no actual variation.
    splits = np.flatnonzero(np.diff(axis[order]) > 1e-12) + 1
    edges = np.r_[0, splits, len(axis)]
    ranks = (edges[:-1] + edges[1:] - 1) / 2
    if len(ranks) == 1:
        return np.zeros_like(axis)
    positions = 2 * (ranks - ranks[0]) / (ranks[-1] - ranks[0]) - 1
    warped = np.empty_like(axis)
    warped[order] = np.repeat(positions, np.diff(edges))
    return warped


class _SpatialIndex:
    """One KD-tree with separate raw and rank bounds for each axis."""

    __slots__ = ('coords', 'warped', 'orig_indices', 'nodes')

    def __init__(self, coords, warped=None):
        n = len(coords)
        order = np.arange(n, dtype=np.int32)
        nodes = []

        def build(lo, hi):
            node_idx = len(nodes)
            # Gather contiguous columns so reductions and partitioning work
            # along the fast axis, even for a large interleaved XYZ matrix.
            indices = order[lo:hi]
            columns = [coords[indices, axis] for axis in range(3)]
            mins = [float(col.min()) for col in columns]
            maxs = [float(col.max()) for col in columns]
            if hi - lo <= _SPATIAL_LEAF_SIZE or mins == maxs:
                nodes.append((True, lo, hi))
                if warped is not None:
                    ranks = warped.take(indices, axis=0)
                    mins.extend(ranks.min(axis=0).tolist())
                    maxs.extend(ranks.max(axis=0).tolist())
                return node_idx, mins, maxs
            axis = max(range(3), key=lambda i: maxs[i] - mins[i])
            mid = (lo + hi) // 2
            part = np.argpartition(columns[axis], mid - lo)
            order[lo:hi] = indices[part]
            del columns, part
            nodes.append(None)
            left, left_min, left_max = build(lo, mid)
            right, right_min, right_max = build(mid, hi)
            nodes[node_idx] = (False, left, right, left_min, left_max, right_min, right_max)
            if warped is not None:
                mins.extend(min(left_min[i], right_min[i]) for i in range(3, 6))
                maxs.extend(max(left_max[i], right_max[i]) for i in range(3, 6))
            return node_idx, mins, maxs

        build(0, n)
        self.coords = coords.take(order, axis=0)
        self.warped = warped.take(order, axis=0) if warped is not None else None
        self.orig_indices = order
        self.nodes = nodes

    def query(self, point, k, warp_axes):
        px, py, pz = float(point[0]), float(point[1]), float(point[2])
        # Each subtree covers the same slice IDs for every warp combination.
        # Use its matching coordinate bounds for pruning and leaf distances.
        x, y, z = (axis + 3 if enabled else axis for axis, enabled in enumerate(warp_axes))
        all_warped = all(warp_axes)
        coords = self.warped if all_warped else self.coords
        mixed = any(warp_axes) and not all_warped
        orig = self.orig_indices
        nodes = self.nodes
        best = []
        stack = [(0.0, 0)]
        while stack:
            node_d2, node_idx = stack.pop()
            if len(best) == k and node_d2 > -best[0][0] * (1.0 + 1e-12):
                continue
            node = nodes[node_idx]
            if node[0]:
                _, lo, hi = node
                offsets = coords[lo:hi] - point
                if mixed:
                    np.subtract(self.warped[lo:hi], point, out=offsets, where=warp_axes)
                d2s = np.einsum('ij,ij->i', offsets, offsets)
                if len(best) == k:
                    limit = -best[0][0]
                    cand = np.flatnonzero(d2s <= limit)
                    if cand.size:
                        for c in cand.tolist():
                            key = (-float(d2s[c]), -int(orig[lo + c]))
                            if key > best[0]:
                                heapreplace(best, key)
                else:
                    d2_list = d2s.tolist()
                    orig_list = orig[lo:hi].tolist()
                    for d2_val, oidx in zip(d2_list, orig_list):
                        key = (-d2_val, -oidx)
                        if len(best) < k:
                            heappush(best, key)
                        elif key > best[0]:
                            heapreplace(best, key)
            else:
                _, l_idx, r_idx, l_min, l_max, r_min, r_max = node
                dx = l_min[x] - px if px < l_min[x] else (px - l_max[x] if px > l_max[x] else 0.0)
                dy = l_min[y] - py if py < l_min[y] else (py - l_max[y] if py > l_max[y] else 0.0)
                dz = l_min[z] - pz if pz < l_min[z] else (pz - l_max[z] if pz > l_max[z] else 0.0)
                ld2 = dx * dx + dy * dy + dz * dz
                dx = r_min[x] - px if px < r_min[x] else (px - r_max[x] if px > r_max[x] else 0.0)
                dy = r_min[y] - py if py < r_min[y] else (py - r_max[y] if py > r_max[y] else 0.0)
                dz = r_min[z] - pz if pz < r_min[z] else (pz - r_max[z] if pz > r_max[z] else 0.0)
                rd2 = dx * dx + dy * dy + dz * dz
                full = len(best) == k
                prune_lim = -best[0][0] * (1.0 + 1e-12) if full else 0.0
                if ld2 <= rd2:
                    if not full or rd2 <= prune_lim:
                        stack.append((rd2, r_idx))
                    if not full or ld2 <= prune_lim:
                        stack.append((ld2, l_idx))
                else:
                    if not full or ld2 <= prune_lim:
                        stack.append((ld2, l_idx))
                    if not full or rd2 <= prune_lim:
                        stack.append((rd2, r_idx))
        best.sort(reverse=True)
        return [(-neg_d2, -neg_idx) for neg_d2, neg_idx in best]


class Corpus:
    """One stable index of playable slices from an exported 3D point cloud."""

    def __init__(self, slices, headers, *, native=False):
        self.slices = tuple(sorted(slices, key=lambda item: (item.corpus_id, item.slice_id)))
        if not self.slices:
            raise ValueError('The Mosaïque corpus has no playable 3D points.')
        for i in range(1, len(self.slices)):
            prev, curr = self.slices[i - 1], self.slices[i]
            if prev.corpus_id == curr.corpus_id and prev.slice_id == curr.slice_id:
                raise ValueError('The Mosaïque corpus contains duplicate slice IDs.')
        self.audio_files = {str(path): info for path, info in headers.items()}
        self.native = native
        n = len(self.slices)
        self._xyz = np.fromiter(
            (coord for item in self.slices for coord in item.xyz),
            dtype=np.float64, count=n * 3,
        ).reshape(n, 3)
        self._warped_xyz = None
        self._index = None
        self._direct_searches = 0
        self._groups = np.fromiter((item.corpus_id for item in self.slices), dtype=np.int32, count=n)
        self.corpus_ids = tuple(sorted({item.corpus_id for item in self.slices}))
        self.bounds = tuple(tuple(axis.tolist()) for axis in (self._xyz.min(axis=0), self._xyz.max(axis=0)))

    def prepare_warp(self, *, parallel=False):
        """Cache the exact rank coordinates for subsequent warped queries."""
        if self._warped_xyz is None:
            axes = [np.ascontiguousarray(self._xyz[:, i]) for i in range(3)]
            workers = 1
            if parallel and len(self.slices) >= PARALLEL_WARP_MIN_SLICES:
                varying = sum(hi - lo > 1e-12 for lo, hi in zip(*self.bounds))
                available = getattr(os, 'process_cpu_count', os.cpu_count)() or 1
                workers = min(varying, available)
            warped = np.empty_like(self._xyz)
            if workers > 1:
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='Cecilia warp') as pool:
                    # Sort independently, then reuse rank-conversion scratch one axis at a time.
                    orders = pool.map(partial(np.argsort, kind='stable'), axes)
                    for col_idx, (axis, order) in enumerate(zip(axes, orders)):
                        warped[:, col_idx] = _uniform_ranks(axis, order)
            else:
                for col_idx, axis in enumerate(axes):
                    warped[:, col_idx] = _uniform_ranks(axis)
            self._warped_xyz = warped
        return self._warped_xyz

    def get(self, corpus_id, slice_id):
        idx = bisect_left(self.slices, (corpus_id, slice_id), key=lambda item: (item.corpus_id, item.slice_id))
        if idx < len(self.slices):
            item = self.slices[idx]
            if item.corpus_id == corpus_id and item.slice_id == slice_id:
                return item
        return None

    def prepare_spatial_index(self, warp_axes=(False, False, False)):
        if len(self.slices) < SPATIAL_INDEX_MIN_SLICES:
            return
        if any(warp_axes):
            self.prepare_warp()
        if self._index is None or (self._warped_xyz is not None and self._index.warped is None):
            self._index = _SpatialIndex(self._xyz, self._warped_xyz)
            self._direct_searches = 0

    def nearest(self, xyz, k=1, corpora=None, *, warp_axes=(False, False, False)):
        """Return nearest matches with optional rank spacing on each XYZ axis."""
        point = np.asarray(xyz, dtype=np.float64)
        if point.shape != (3,) or not np.isfinite(point).all():
            raise ValueError('A Mosaïque query needs three finite coordinates.')
        count = integer_index(k)
        if count < 0:
            raise ValueError('The neighbor count cannot be negative.')
        if not count:
            return ()

        groups = tuple(corpora) if corpora is not None else None
        if groups is not None and not groups:
            return ()
        if groups is not None and set(groups) >= set(self.corpus_ids):
            groups = None
        warp_key = (bool(warp_axes[0]), bool(warp_axes[1]), bool(warp_axes[2]))
        warped = any(warp_key)
        if groups is None and len(self.slices) >= SPATIAL_INDEX_MIN_SLICES and count < len(self.slices):
            if self._index is None or (warped and self._index.warped is None):
                if self._direct_searches >= _DIRECT_SEARCHES:
                    self.prepare_spatial_index(warp_key)
                else:
                    self._direct_searches += 1
            if self._index is not None and (not warped or self._index.warped is not None):
                matches = self._index.query(point, count, warp_key)
                return tuple((self.slices[index], sqrt(distance)) for distance, index in matches)

        all_warped = all(warp_key)
        warped_xyz = self.prepare_warp() if warped else None

        def candidates():
            for start in range(0, len(self.slices), MATCH_BLOCK_SIZE):
                stop = min(start + MATCH_BLOCK_SIZE, len(self.slices))
                indices = None
                if groups is not None:
                    block_groups = self._groups[start:stop]
                    mask = (block_groups == groups[0]) if len(groups) == 1 else np.isin(block_groups, groups)
                    indices = np.flatnonzero(mask)
                    if not len(indices):
                        continue
                    rows = start + indices
                    if all_warped:
                        offsets = warped_xyz[rows] - point
                    else:
                        offsets = self._xyz[rows] - point
                        if warped:
                            np.subtract(warped_xyz[rows], point, out=offsets, where=warp_key)
                else:
                    if all_warped:
                        offsets = warped_xyz[start:stop] - point
                    else:
                        offsets = self._xyz[start:stop] - point
                        if warped:
                            np.subtract(warped_xyz[start:stop], point, out=offsets, where=warp_key)
                squared = np.einsum('ij,ij->i', offsets, offsets)
                if count == 1:
                    closest = (int(squared.argmin()),)
                elif count < len(squared):
                    part = np.argpartition(squared, count - 1)[:count]
                    kth = squared[part].max()
                    tied = np.flatnonzero(squared <= kth)
                    closest = tied[np.argsort(squared[tied], kind='stable')[:count]]
                else:
                    closest = np.argsort(squared, kind='stable')[:count]
                for index in closest:
                    yield float(squared[index]), start + int(index if indices is None else indices[index])

        # The index breaks distance ties in the same order as the corpus.
        return tuple((self.slices[index], sqrt(distance)) for distance, index in nsmallest(count, candidates()))


def _dataset(document, name):
    dataset = document.get(name)
    if not isinstance(dataset, dict) or not isinstance(dataset.get('data'), dict):
        raise ValueError(f'Mosaïque JSON needs a {name}.data dictionary.')
    return dataset['data']


def _integer(value, description, minimum=0):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not minimum <= value < 2**63 or int(value) != value):
        raise ValueError(f'Invalid {description} in Mosaïque corpus.')
    return int(value)


def _absolute_path(label):
    path = Path(label).expanduser()
    if path.is_absolute():
        return path
    # Max uses volume:/path on macOS, including when it writes a Save file.
    volume, separator, tail = label.partition(':/')
    if separator and len(volume) > 1 and '/' not in volume and '\\' not in volume:
        mounted = Path('/Volumes') / volume / tail
        return mounted if mounted.is_file() else Path('/') / tail
    return None


def _audio_path(root, label, layout):
    if not isinstance(label, str) or not label or '\0' in label:
        raise ValueError('Invalid audio path in Mosaïque corpus.')
    absolute = _absolute_path(label)
    if layout == 'absolute' and absolute is None:
        raise ValueError(f'Mosaïque source path {label!r} is unavailable on this platform. Export the corpus with its audio.')
    if absolute is not None and (layout == 'absolute' or layout is None and absolute.is_file()):
        return absolute.resolve()

    # Native exports store paths such as /Corpus Name/slice.wav, with a
    # per-corpus relative flag. The leading slash is part of Max's path join.
    relative = label.replace('\\', '/').lstrip('/')
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f'Mosaïque export audio path escapes its folder: {label!r}')
    return path


def _probe_audio_headers(filenames):
    results = {}
    for filename in filenames:
        try:
            with AudioReader(filename) as reader:
                results[filename] = (reader.info, None)
        except (OSError, RuntimeError) as error:
            results[filename] = (None, error)
    return results


def load_corpus(path, *, memory_limit=None):
    """Read Mosaïque Save/Export JSON and validate its source audio headers.

    `CorpusInfos` stores inclusive bounds in Max's concatenated buffer. A
    native `CorpusPath` identifies the complete original file for each slice,
    so its local start is zero. Optional `CeciliaAudioBanks` entries map a
    corpus number to a packed audio file and use the saved bounds directly.
    """
    manifest = Path(path).expanduser().resolve()
    if memory_limit is not None:
        from .RenderMemory import require_memory

        # Parsing creates Python containers and strings in addition to the
        # raw JSON. Check before reading the entire document into memory.
        require_memory(manifest.stat().st_size * 16, memory_limit, f'Mosaïque index {manifest.name}')
    with manifest.open(encoding='utf-8-sig') as source:
        document = json.load(source)
    if not isinstance(document, dict):
        raise ValueError('Mosaïque JSON must contain a corpus dictionary.')

    points = _dataset(document, 'Corpus3D')
    info = _dataset(document, 'CorpusInfos')
    banks = document.get('CeciliaAudioBanks', {})
    if not isinstance(banks, dict):
        raise ValueError('CeciliaAudioBanks must map corpus IDs to packed audio file paths.')
    paths = _dataset(document, 'CorpusPath') if 'CorpusPath' in document or not banks else {}
    native = isinstance(document.get('CeciliaCorpus'), dict)
    resolved = {}
    corpus_meta = {}
    unique_files = []
    seen_files = set()
    parsed = []
    for key, coordinates in points.items():
        try:
            corpus_id, slice_id = map(int, key.split())
        except ValueError:
            raise ValueError(f'Invalid Mosaïque slice ID {key!r}.') from None
        if corpus_id < 1 or slice_id < 0 or max(corpus_id, slice_id) >= 2**31:
            raise ValueError(f'Invalid Mosaïque slice ID {key!r}.')
        values = info.get(key)
        if not isinstance(values, list) or len(values) != 6:
            raise ValueError(f'Missing six-column CorpusInfos row for Mosaïque slice {key!r}.')
        channels = _integer(values[0], f'channel count for slice {key!r}', minimum=1)
        sample_rate = _integer(values[1], f'sample rate for slice {key!r}', minimum=1)
        start = _integer(values[3], f'first frame for slice {key!r}')
        end = _integer(values[4], f'last frame for slice {key!r}', minimum=start)
        if _integer(values[5], f'corpus number for slice {key!r}', minimum=1) != corpus_id:
            raise ValueError(f'Corpus number does not match the ID of Mosaïque slice {key!r}.')
        if (not isinstance(coordinates, list) or len(coordinates) != 3
                or any(isinstance(value, bool) or not isinstance(value, (float, int))
                       or not isfinite(value) for value in coordinates)):
            raise ValueError(f'Invalid Mosaïque XYZ point for slice {key!r}.')

        meta = corpus_meta.get(corpus_id)
        if meta is None:
            cid_str = str(corpus_id)
            if cid_str in banks:
                meta = (True, banks[cid_str], None)
            else:
                settings = document.get(f'{corpus_id}Corpus', {})
                layout = settings.get('audioSourcePath') if isinstance(settings, dict) else None
                meta = (False, None, layout)
            corpus_meta[corpus_id] = meta
        bank, bank_label, layout = meta
        if bank:
            label = bank_label
        else:
            label = paths.get(key)
            if label is None:
                raise ValueError(f'Missing audio path for Mosaïque slice {key!r}.')
        if isinstance(label, str) and (layout is None or isinstance(layout, str)):
            key_path = layout, label
            filename = resolved.get(key_path)
            if filename is None:
                filename = str(_audio_path(manifest.parent, label, layout))
                resolved[key_path] = filename
        else:
            filename = str(_audio_path(manifest.parent, label, layout))
        if filename not in seen_files:
            seen_files.add(filename)
            unique_files.append(filename)
        parsed.append((key, corpus_id, slice_id, filename, bank, channels, sample_rate,
                       start, end, tuple(map(float, coordinates))))
    del document, points, info, banks, paths, resolved, corpus_meta, seen_files

    cpu_count = preparation_workers()
    if len(unique_files) >= PARALLEL_HEADER_PROBE_MIN_FILES and cpu_count > 1:
        workers = min(MAX_HEADER_PROBE_WORKERS, len(unique_files), cpu_count)
        chunks = [unique_files[idx::workers] for idx in range(workers)]
        probed = {}
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='Cecilia corpus probe') as pool:
            for chunk_result in pool.map(_probe_audio_headers, chunks):
                probed.update(chunk_result)
    else:
        probed = _probe_audio_headers(unique_files)

    headers = {}
    slices = []
    for key, corpus_id, slice_id, filename, bank, channels, sample_rate, start, end, xyz in parsed:
        header, error = probed[filename]
        if error is not None:
            raise ValueError(f'Cannot open audio for Mosaïque slice {key!r}: {filename} ({error})') from error
        headers[filename] = header

        count = end - start + 1
        if sample_rate != header.sample_rate:
            raise ValueError(f'Audio sample rate does not match Mosaïque slice {key!r}: {filename}')
        if bank:
            if start + count > header.frames:
                raise ValueError(f'Mosaïque slice {key!r} exceeds its packed audio file: {filename}')
        else:
            # Max stores positions in float32 buffers. Above 2**24, the sum
            # of the two endpoint rounding errors can span one float32 step.
            tolerance = 0 if end < 2**24 else 1 << (end.bit_length() - 24)
            if channels != header.channels or abs(count - header.frames) > tolerance or not header.frames:
                raise ValueError(f'Audio length or channel count does not match Mosaïque slice {key!r}: {filename}')
            start, count = 0, header.frames

        slices.append(Slice(corpus_id, slice_id, filename, start, count,
                            sample_rate, header.channels, xyz))
    return Corpus(slices, headers, native=native)
