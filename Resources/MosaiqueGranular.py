"""Pack Mosaïque slice ranges into immutable native audio tables."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .AudioFileIO import AudioReader, AudioWriter, BLOCK_SAMPLES
from .PrepCache import cached_file, file_signature, get_prep_cache_dir
from .RenderMemory import preparation_workers, sample_width


MAX_DECODE_WORKERS = 4


def _fill_bank_file(views, channels, block_frames, source_path, segments, pos, on_progress=None):
    with AudioReader(source_path) as source:
        input_channels = source.info.channels
        channel_map = np.arange(channels) % input_channels
        for start, count, guard in segments:
            pos += guard
            for block in source.blocks(start, count, max_block_frames=block_frames, reuse_buffer=True):
                n = len(block)
                if channels == 1 and input_channels > 1:
                    views[0][pos:pos + n] = block.mean(axis=1)
                elif channels <= input_channels:
                    for ch in range(channels):
                        views[ch][pos:pos + n] = block[:, ch]
                else:
                    for ch in range(input_channels):
                        views[ch][pos:pos + n] = block[:, ch]
                    for ch in range(input_channels, channels):
                        views[ch][pos:pos + n] = views[channel_map[ch]][pos:pos + n]
                pos += n
                if on_progress is not None:
                    on_progress(pos)
            pos += guard
    return sum(count + 2 * guard for _, count, guard in segments)


def _fill_audio_views(views, source_path, start, count, channels, on_progress=None):
    block_frames = max(1, BLOCK_SAMPLES // max(1, channels))
    pos = 0
    with AudioReader(source_path) as source:
        for block in source.blocks(start, count, max_block_frames=block_frames, reuse_buffer=True):
            n = len(block)
            for ch in range(channels):
                views[ch][pos:pos + n] = block[:, ch]
            pos += n
            if on_progress is not None and count:
                on_progress(pos / count)


class CorpusBank:
    def __init__(self, corpus, *, channels=1, entries=None):
        ranges = defaultdict(set)
        for entry in corpus.slices if entries is None else entries:
            ranges[entry.path].add((entry.start_frame, entry.frame_count))

        self._files = {}
        self._offsets = {}
        self.frames = 0
        self.channels = channels
        for path, regions in ranges.items():
            self._files[path] = []
            for start, count in sorted(regions):
                # Keep at least four silent samples and eight float32 index
                # steps for position rounding and linear interpolation.
                guard = max(4, 1 << max(0, (self.frames + count).bit_length() - 21))
                self._offsets[path, start, count] = self.frames + guard
                self._files[path].append((start, count, guard))
                self.frames += count + 2 * guard

    def offset(self, entry):
        return self._offsets[entry.path, entry.start_frame, entry.frame_count]

    def write(self, path, sample_rate, *, progress=None):
        # Use CAF for large banks and copy one block at a time. Keep the raw
        # frame spacing; the module applies each slice's sample-rate ratio.
        if progress is not None:
            progress('Packing corpus audio', 0.0)
        block_frames = max(1, BLOCK_SAMPLES // self.channels)
        max_guard = max((guard for segments in self._files.values() for _, _, guard in segments), default=0)
        silence = np.zeros((min(max_guard, block_frames), self.channels))
        with AudioWriter(path, sample_rate, self.channels, self.frames, fileformat=6, sampletype=4) as target:
            def pad(frames):
                for start in range(0, frames, block_frames):
                    target.write(silence[:frames - start])

            for source_path, segments in self._files.items():
                with AudioReader(source_path) as source:
                    input_channels = source.info.channels
                    channel_map = np.arange(self.channels) % input_channels
                    for start, count, guard in segments:
                        pad(guard)
                        # Bound the converted block too, including mono sources
                        # that expand to a multichannel bank.
                        for block in source.blocks(start, count, max_block_frames=block_frames):
                            if self.channels == 1 and input_channels > 1:
                                block = block.mean(axis=1, keepdims=True)
                            elif self.channels != input_channels:
                                block = np.take(block, channel_map, axis=1)
                            target.write(block)
                            if progress is not None:
                                progress('Packing corpus audio', target.written / self.frames)
                        pad(guard)
        if progress is not None:
            progress('Packing corpus audio', 1.0)

    def load_table(self, table_type, sample_rate, *, progress=None, detail='Loading grain table', scratch_dir=None):
        with TemporaryDirectory(prefix='cecilia-mosaique-bank-', dir=scratch_dir) as folder:
            path = str(Path(folder) / 'corpus.caf')
            self.write(path, sample_rate, progress=progress)
            if progress is not None:
                progress(detail)
            return table_type(path)

    def load_data_table(self, table_type, *, progress=None, detail='Loading grain table'):
        """Stream packed slice ranges directly into a native DataTable (1x RAM, zero temp disk I/O)."""
        if progress is not None:
            progress('Packing corpus audio', 0.0)

        def _build_and_save(tmp_path):
            table = table_type(size=self.frames, chnls=self.channels)
            views = [np.asarray(base.getTableStream()) for base in table._base_objs]
            block_frames = max(1, BLOCK_SAMPLES // self.channels)
            file_jobs = []
            pos = 0
            for source_path, segments in self._files.items():
                file_jobs.append((source_path, segments, pos))
                pos += sum(count + 2 * guard for _, count, guard in segments)

            cpu_count = preparation_workers()
            if len(file_jobs) >= 2 and cpu_count > 1:
                workers = min(MAX_DECODE_WORKERS, len(file_jobs), cpu_count)
                done_frames = 0
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='Cecilia corpus decode') as pool:
                    futures = [
                        pool.submit(_fill_bank_file, views, self.channels, block_frames, src, segs, offset)
                        for src, segs, offset in file_jobs
                    ]
                    for future in as_completed(futures):
                        done_frames += future.result()
                        if progress is not None and self.frames:
                            progress('Packing corpus audio', done_frames / self.frames)
            else:
                on_prog = (lambda p: progress('Packing corpus audio', p / self.frames)) if (progress is not None and self.frames) else None
                for src, segs, offset in file_jobs:
                    _fill_bank_file(views, self.channels, block_frames, src, segs, offset, on_progress=on_prog)
            if tmp_path is not None:
                try:
                    with open(tmp_path, 'wb') as fh:
                        for view in views:
                            fh.write(memoryview(view).cast('B'))
                except OSError:
                    if os.path.exists(tmp_path):
                        try:
                            os.remove(tmp_path)
                        except OSError:
                            pass
            del views
            if progress is not None:
                progress('Packing corpus audio', 1.0)
                progress(detail)
            return table

        def _load_cached(entry_path):
            table = table_type(size=self.frames, chnls=self.channels)
            views = [np.asarray(base.getTableStream()) for base in table._base_objs]
            with open(entry_path, 'rb') as fh:
                for ch_idx, view in enumerate(views):
                    mv = memoryview(view).cast('B')
                    total = len(mv)
                    pos = 0
                    while pos < total:
                        n = fh.readinto(mv[pos:])
                        if not n:
                            raise EOFError('Truncated corpus bank cache entry')
                        pos += n
                    if progress is not None:
                        progress('Packing corpus audio', (ch_idx + 1) / max(1, len(views)))
            del views
            if progress is not None:
                progress('Packing corpus audio', 1.0)
                progress(detail)
            return table

        if self.frames > 0 and len(self._files) >= 2 and get_prep_cache_dir() is not None:
            try:
                width = sample_width()
                hasher = hashlib.sha256()
                sigs = []
                for source_path, segments in self._files.items():
                    sigs.append(file_signature(source_path))
                    hasher.update(f'{source_path}:{segments}\n'.encode('utf-8'))
                cache_key = ('corpus_bank_table_v1', int(self.frames), int(self.channels),
                             int(width), sigs, hasher.hexdigest())
            except OSError:
                cache_key = None
            if cache_key is not None:
                est_bytes = int(self.frames) * int(self.channels) * int(width)
                on_wait = (lambda: progress('Waiting for shared corpus audio', 0.0)) if progress is not None else None
                return cached_file(
                    cache_key, '.cbank',
                    load_fn=_load_cached,
                    compute_and_save_fn=_build_and_save,
                    compute_only_fn=lambda: _build_and_save(None),
                    estimated_bytes=est_bytes,
                    on_wait=on_wait,
                )
        return _build_and_save(None)


def load_audio_table(table_type, path, *, start=0, frames=None, progress=None, detail='Loading audio table'):
    """Stream an audio file or slice range directly into a native DataTable (1x RAM)."""
    if progress is not None:
        progress(detail, 0.0)
    with AudioReader(path) as source:
        count = source.info.frames - start if frames is None else frames
        channels = source.info.channels
        table = table_type(size=count, chnls=channels)
        views = [np.asarray(base.getTableStream()) for base in table._base_objs]
        block_frames = max(1, BLOCK_SAMPLES // max(1, channels))
        pos = 0
        for block in source.blocks(start, count, max_block_frames=block_frames, reuse_buffer=True):
            n = len(block)
            for ch in range(channels):
                views[ch][pos:pos + n] = block[:, ch]
            pos += n
            if progress is not None and count:
                progress(detail, pos / count)
        del views
    if progress is not None:
        progress(detail, 1.0)
    return table


def load_concat_tables(table_type, corpus, banks, *, progress=None, only_paths=None):
    """Preallocate concat DataTables on the main thread and decode multi-file corpora in parallel."""
    files = ({p: info for p, info in corpus.audio_files.items() if p in only_paths}
             if only_paths is not None else corpus.audio_files)
    if progress is not None:
        progress("Loading corpus recordings", 0.0)
    tables = {}
    cpu_count = preparation_workers()
    if len(files) >= 2 and cpu_count > 1:
        tasks = []
        for audio_path, info in files.items():
            bank = banks.get(audio_path)
            if bank is not None:
                table = table_type(size=bank.frames, chnls=bank.channels)
                views = [np.asarray(base.getTableStream()) for base in table._base_objs]
                block_frames = max(1, BLOCK_SAMPLES // bank.channels)
                segs = bank._files[audio_path]
                tasks.append(("bank", views, bank.channels, block_frames, audio_path, segs))
            else:
                table = table_type(size=info.frames, chnls=info.channels)
                views = [np.asarray(base.getTableStream()) for base in table._base_objs]
                tasks.append(("full", views, audio_path, info.frames, info.channels))
            tables[audio_path] = table

        def _run_task(task):
            if task[0] == "bank":
                _, views, chnls, block_frames, audio_path, segs = task
                _fill_bank_file(views, chnls, block_frames, audio_path, segs, 0)
            else:
                _, views, audio_path, count, chnls = task
                _fill_audio_views(views, audio_path, 0, count, chnls)

        workers = min(MAX_DECODE_WORKERS, len(tasks), cpu_count)
        done = 0
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='Cecilia concat decode') as pool:
            futures = [pool.submit(_run_task, task) for task in tasks]
            for future in as_completed(futures):
                future.result()
                done += 1
                if progress is not None:
                    progress("Loading corpus recordings", done / len(tasks))
        tasks.clear()
        return tables

    for index, audio_path in enumerate(files, 1):
        bank = banks.get(audio_path)
        tables[audio_path] = (
            bank.load_data_table(table_type, progress=progress,
                                 detail="Loading packed corpus recording")
            if bank is not None else
            load_audio_table(table_type, audio_path, progress=progress,
                             detail="Loading corpus recording")
        )
        if progress is not None:
            progress("Loading corpus recordings", index / len(files))
    return tables


def concat_banks(corpus, *, only_paths=None):
    """Use the source table directly when packing would make it larger."""
    grouped = defaultdict(list)
    for entry in corpus.slices:
        if only_paths is not None and entry.path not in only_paths:
            continue
        grouped[entry.path].append(entry)
    banks = {}
    for path, entries in grouped.items():
        source = corpus.audio_files[path]
        if any(entry.frame_count == source.frames for entry in entries):
            continue
        bank = CorpusBank(corpus, channels=source.channels, entries=entries)
        if bank.frames < source.frames:
            banks[path] = bank
    return banks
