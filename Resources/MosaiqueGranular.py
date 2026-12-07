"""Pack Mosaïque slice ranges into an immutable, mono Particle2 source table."""

from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .AudioFileIO import AudioReader, AudioWriter


class CorpusBank:
    def __init__(self, corpus):
        ranges = defaultdict(set)
        for entry in corpus.slices:
            ranges[entry.path].add((entry.start_frame, entry.frame_count))

        self._files = {}
        self._offsets = {}
        self.frames = 0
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
        with AudioWriter(path, sample_rate, 1, self.frames, fileformat=6, sampletype=4) as target:
            for source_path, segments in self._files.items():
                with AudioReader(source_path) as source:
                    for start, count, guard in segments:
                        silence = np.zeros((guard, 1))
                        target.write(silence)
                        for block in source.blocks(start, count):
                            mono = block if source.info.channels == 1 else block.mean(axis=1, keepdims=True)
                            target.write(mono)
                            if progress is not None:
                                progress('Packing corpus audio', target.written / self.frames)
                        target.write(silence)
        if progress is not None:
            progress('Packing corpus audio', 1.0)

    def load_table(self, table_type, sample_rate, *, progress=None):
        with TemporaryDirectory(prefix='cecilia-mosaique-bank-') as folder:
            path = str(Path(folder) / 'corpus.caf')
            self.write(path, sample_rate, progress=progress)
            if progress is not None:
                progress('Loading grain table')
            return table_type(path)
