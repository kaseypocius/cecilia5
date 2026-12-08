"""Pack Mosaïque slice ranges into immutable native audio tables."""

from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .AudioFileIO import AudioReader, AudioWriter, BLOCK_SAMPLES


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
        table = table_type(size=self.frames, chnls=self.channels)
        views = [np.asarray(base.getTableStream()) for base in table._base_objs]
        block_frames = max(1, BLOCK_SAMPLES // self.channels)
        pos = 0
        for source_path, segments in self._files.items():
            with AudioReader(source_path) as source:
                input_channels = source.info.channels
                channel_map = np.arange(self.channels) % input_channels
                for start, count, guard in segments:
                    pos += guard
                    for block in source.blocks(start, count, max_block_frames=block_frames):
                        n = len(block)
                        if self.channels == 1 and input_channels > 1:
                            views[0][pos:pos + n] = block.mean(axis=1)
                        else:
                            for ch in range(self.channels):
                                views[ch][pos:pos + n] = block[:, channel_map[ch]]
                        pos += n
                        if progress is not None:
                            progress('Packing corpus audio', pos / self.frames)
                    pos += guard
        del views
        if progress is not None:
            progress('Packing corpus audio', 1.0)
            progress(detail)
        return table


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
        for block in source.blocks(start, count, max_block_frames=block_frames):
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


def concat_banks(corpus):
    """Use the source table directly when packing would make it larger."""
    grouped = defaultdict(list)
    for entry in corpus.slices:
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
