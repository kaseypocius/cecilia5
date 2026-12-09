"""Memory used by the corpus assets and DSP in the dedicated Mosaïque modules."""

import math
import os

from .AudioFileIO import AudioReader, BLOCK_SAMPLES
from .constants import FFT_SIZES, MAX_FFT_SIZE
from .MosaiqueSource import SPECTRAL_PAIR, SPECTRAL_SINGLE, corpus_variant_base, replaced_inputs


SPECTRAL = SPECTRAL_SINGLE + SPECTRAL_PAIR
HISTORY = ('BinWarper', 'SpectralWarper')
WAVETABLES = ('WavetableMorph', 'UltimateWavetable')
OTHER = ('WaveScanSynth', 'SpectralPad', 'SinusoidalNoiseResynth')
PACK_SCRATCH = 4 * BLOCK_SAMPLES * 8


def processor_name(path):
    filename = os.path.splitext(os.fspath(path).replace('\\', '/').rsplit('/', 1)[-1])[0]
    if filename in ('MosaiqueConcat', 'MosaiqueUltimateGrainer'):
        return filename.removeprefix('Mosaique')
    base = corpus_variant_base(path)
    return base if base in SPECTRAL + WAVETABLES + OTHER else ''


def has_corpus_modules(snapshot):
    return any(processor_name(module.get('module_path', '')) for module in snapshot.get('modules', ()))


def choice(settings, name, values, default):
    index = int(settings.get('userTogglePopups', {}).get(name, values.index(default)))
    return values[max(0, min(len(values) - 1, index))]


def slider(settings, name, default):
    return float(settings.get('userSliders', {}).get(name, [default])[0])


def spectral_bytes(name, size, overlaps, channels, sample_rate, width, *, history=0, delay=0):
    """Estimate PV stream buffers and explicit magnitude/frequency histories."""
    stages = 6 if name in SPECTRAL_PAIR or name == 'BinModulator' else 4
    per_channel = size * width * (stages * (overlaps + 3) + 8)
    seconds = max(history, delay)
    if seconds:
        frames = math.ceil(seconds * sample_rate / max(1, size // overlaps)) + 1
        per_channel += frames * ((size + 2) * width + 32)
    return per_channel * channels


def _input_info(inputs, name):
    slot = inputs.get(name, {})
    path = slot.get('path')
    if not path or int(slot.get('mode', 0)) != 0:
        return None, 0
    try:
        with AudioReader(path) as reader:
            info = reader.info
        frames = max(0, info.frames - round(float(slot.get('off' + name, 0)) * info.sample_rate))
        return info, frames
    except (OSError, ValueError, RuntimeError):
        # Opening the graph will report an invalid input in its own context.
        return None, 0


def _fixed_slice(corpus, settings):
    point = [slider(settings, axis, 0) for axis in 'xyz']
    popups = settings.get('userTogglePopups', {})
    warp = [bool(popups.get('warp' + axis, False)) for axis in 'xyz']
    return corpus.nearest(point, warp_axes=warp)[0][0]


def _wavetable_memory(name, inputs, settings, corpus, width):
    from .Wavetable import (BUILTIN_PARTIALS, FRAME_SIZES, HARMONIC_BANDS, MAX_FRAMES,
                            TABLE_SIZE, WAVETABLE_BANK_CHOICES, corpus_bank_bytes, corpus_cycles)

    def rows(slot, popup):
        _, frames = _input_info(inputs, slot)
        if not frames:
            return 0
        length = choice(settings, popup, FRAME_SIZES, '2048')
        return 1 if length == 'Single Cycle' else min(MAX_FRAMES, max(1, frames // int(length)))

    skipped = {'tablea', 'tableb', 'pitchtable', 'amptable'}
    if corpus is not None:
        length = choice(settings, 'framesizea', FRAME_SIZES, '2048')
        carrier_rows = len(corpus_cycles(corpus, length))
    else:
        bank = choice(settings, 'bank', WAVETABLE_BANK_CHOICES, 'Auto')
        slots = {'Auto': ('a', 'b'), 'Built-in': (), 'A Only': ('a',), 'B Only': ('b',)}[bank]
        carrier_rows = sum(rows('table' + suffix, 'framesize' + suffix) for suffix in slots)

    # Ordinary file banks pass an entire matrix's rows to pyo. Corpus banks
    # keep that temporary copy to the size of one page.
    bands = len(HARMONIC_BANDS)
    row_bytes = (TABLE_SIZE + 2) * (bands * width + 40) + (HARMONIC_BANDS[-1] + 1) * 16 + 128
    peak = (corpus_bank_bytes(carrier_rows, width) if corpus is not None else
            max(2, carrier_rows or len(BUILTIN_PARTIALS)) * (row_bytes + TABLE_SIZE * 32))
    if name == 'UltimateWavetable':
        popups = settings.get('userTogglePopups', {})
        if popups.get('pitchmode', 0) in (1, 2, 3) and popups.get('pitchwave') == 10:
            peak += rows('pitchtable', 'pitchframesize') * (row_bytes + TABLE_SIZE * 32)
        if popups.get('ampmode', 0) and popups.get('ampwave') == 10:
            peak += rows('amptable', 'ampframesize') * (row_bytes + TABLE_SIZE * 32)
    return peak + PACK_SCRATCH, skipped


def _index_bytes(corpus):
    # Slice records, lookup dictionaries, XYZ data, and matching scratch.
    return len(corpus.slices) * 768 + len(corpus.audio_files) * 512


def _fixed_dry_delay(module, name, settings, offline):
    if not (offline and name == 'SpectralDelay' and module.get('builtin')):
        return False
    mix = settings.get('userSliders', {}).get('mix')
    return bool(mix and mix[0] == 0 and (len(mix) == 1 or not mix[1]))


def estimate_module_memory(module, name, channels, sample_rate, width, total_time, buffer_size,
                           *, routed, budget, indexes, offline=False):
    """Return additional bytes and inputs whose allocations are counted here."""
    from .MosaiqueCorpus import load_corpus
    from .MosaiqueGranular import CorpusBank, concat_banks

    settings = module.get('settings', {})
    inputs = settings.get('userInputs', {})
    path = inputs.get('manifest', {}).get('path')
    slots = set(replaced_inputs(module, is_source=not routed))
    use_corpus = bool(slots or name not in SPECTRAL)
    if name == 'SpectralPad':
        popups = settings.get('userTogglePopups', {})
        use_corpus = 5 in (popups.get('timbre_a', 5), popups.get('timbre_b', 5))
    corpus = None
    if path and use_corpus and os.path.isfile(path):
        corpus = indexes.get(path) if indexes is not None else None
        if corpus is None:
            if budget is not None and indexes is not None:
                budget -= sum(_index_bytes(index) for index in indexes.values())
            corpus = load_corpus(path, memory_limit=budget)
            if indexes is not None:
                indexes[path] = corpus
    used = _index_bytes(corpus) if corpus is not None else 0
    voices = choice(settings, 'polynum', tuple(range(1, 11)), 1)
    # Realtime graphs also retain per-stream audio buffers. PADsynth creates
    # an oscillator bank per lane and voice; UltimateWavetable oversamples
    # the carrier and both possible wavetable modulator paths.
    streams = 24 * channels + 16 * voices
    if name == 'SpectralPad':
        lanes = max(2, channels + channels % 2)
        if settings.get('userTogglePopups', {}).get('layout') == 1:
            lanes = 2
        streams += 20 * lanes * voices
    elif name == 'UltimateWavetable':
        streams += 4 * (384 if corpus is not None else 128) * voices
    elif name == 'WavetableMorph' and corpus is not None:
        streams += 128 * voices
    used += streams * buffer_size * width
    slots.add('manifest')

    if name == 'Concat' and corpus is not None:
        packed = concat_banks(corpus)
        tables = [(packed[path].frames if path in packed else info.frames) * info.channels * width
                  for path, info in corpus.audio_files.items()]
        used += sum(tables) + PACK_SCRATCH
    elif name == 'UltimateGrainer' and corpus is not None:
        used += CorpusBank(corpus).frames * width + PACK_SCRATCH
    elif name in WAVETABLES:
        tables, counted = _wavetable_memory(name, inputs, settings, corpus, width)
        used += tables
        slots.update(counted)
    elif name == 'SpectralPad':
        size = int(choice(settings, 'tablesize', FFT_SIZES[FFT_SIZES.index('4096'):], '65536'))
        used += size * (12 * width + 64) + PACK_SCRATCH
        slots.update(('tablea', 'tableb'))
    elif name == 'SinusoidalNoiseResynth':
        from .SinusoidalAnalysis import MAX_ANALYSIS_FRAMES

        if corpus is not None:
            entry = _fixed_slice(corpus, settings)
            source_rate, length = entry.sample_rate, entry.frame_count
        else:
            info, length = _input_info(inputs, 'recording')
            source_rate = info.sample_rate if info else sample_rate
        size = int(choice(settings, 'fftsize', FFT_SIZES, '2048'))
        seconds = choice(settings, 'length', (2, 5, 10, 20, 30, 60), 10)
        tracks = choice(settings, 'tracks', (8, 16, 32), 32)
        length = min(length, seconds * source_rate)
        count = min(MAX_ANALYSIS_FRAMES, max(2, 2 + (length - 2) // (size // 4)))
        used += size * 112 + (3 * tracks + 13) * count * (width + 48) + PACK_SCRATCH
        slots.add('recording')
    elif name in SPECTRAL or name == 'WaveScanSynth':
        effective_channels, history = channels, 0
        if corpus is not None:
            if name in HISTORY:
                entry = _fixed_slice(corpus, settings)
                used += entry.frame_count * entry.channels * width + PACK_SCRATCH
                effective_channels, history = entry.channels, entry.duration
            else:
                packed_channels = min(channels, max(entry.channels for entry in corpus.slices))
                bank = CorpusBank(corpus, channels=packed_channels)
                used += bank.frames * packed_channels * width + PACK_SCRATCH
                if name not in SPECTRAL_PAIR or {'snd1', 'snd2'} <= slots:
                    effective_channels = packed_channels
        elif name in HISTORY:
            info, frames = _input_info(inputs, 'snd')
            history = total_time if routed else frames / info.sample_rate if info else 0
        if name in SPECTRAL:
            fft_values = FFT_SIZES[2:] if name == 'SpectralDelay' else FFT_SIZES
            size = int(choice(settings, 'fftsize', fft_values, '1024'))
            if _fixed_dry_delay(module, name, settings, offline):
                used += (size + 4) * effective_channels * width
                return used, slots
            overlaps = choice(settings, 'overlaps', (1, 2, 4, 8, 16), 4)
            delay = max(slider(settings, 'maxd', 5), MAX_FFT_SIZE / sample_rate) if name == 'SpectralDelay' else 0
            if name in HISTORY:
                history = max(history, size / (overlaps * sample_rate))
            used += spectral_bytes(name, size, overlaps, effective_channels, sample_rate, width,
                                   history=history, delay=delay)
    return used, slots


def _fmt_bytes(num_bytes):
    gib = 1024 ** 3
    mib = 1024 ** 2
    if num_bytes >= gib:
        return f"{num_bytes / gib:.2f} GiB"
    return f"{num_bytes / mib:.1f} MiB"


def format_memory_breakdown(snapshot, output_channels, sample_rate, *, width=4, corpus_indexes=None, offline=False):
    """Return a concise human-readable breakdown and suggestions for Mosaïque RAM usage."""
    from .MosaiqueCorpus import load_corpus
    from .MosaiqueGranular import CorpusBank, concat_banks
    from .Wavetable import FRAME_SIZES, corpus_cycles

    output = snapshot.get('output', {})
    rate = int(sample_rate or output.get('sr', 44100))
    duration = float(output.get('totalTime', 1.0))
    routed_ids = {dest for _, dest in snapshot.get('connections', ())}
    indexes = {} if corpus_indexes is None else corpus_indexes

    lines = []
    tips = []
    for module in snapshot.get('modules', ()):
        path = module.get('module_path', '')
        name = processor_name(path)
        if not name:
            continue
        settings = module.get('settings', {})
        inputs = settings.get('userInputs', {})
        man_path = inputs.get('manifest', {}).get('path')
        routed = module.get('id') in routed_ids
        slots = set(replaced_inputs(module, is_source=not routed))
        corpus = indexes.get(man_path) if man_path else None
        # The budget error path supplies the indexes it already vetted. Avoid
        # loading an unchecked manifest while describing that rejection.
        if corpus_indexes is None and man_path and os.path.isfile(man_path):
            try:
                corpus = load_corpus(man_path)
            except Exception:
                corpus = None

        parts = []
        if name == 'Concat' and corpus is not None:
            packed = concat_banks(corpus)
            tables = [(packed[p].frames if p in packed else info.frames) * info.channels * width
                      for p, info in corpus.audio_files.items()]
            audio_bytes = sum(tables)
            parts.append(f"corpus audio tables ~{_fmt_bytes(audio_bytes)} ({len(corpus.audio_files)} file(s))")
            tips.append("Use a smaller corpus or fewer slices")
        elif name == 'UltimateGrainer' and corpus is not None:
            bank = CorpusBank(corpus)
            audio_bytes = bank.frames * width
            parts.append(f"packed mono corpus bank ~{_fmt_bytes(audio_bytes)} ({len(corpus.slices):,} slices)")
            tips.append("Use a smaller corpus or fewer slices")
        elif name in WAVETABLES:
            table_bytes, _ = _wavetable_memory(name, inputs, settings, corpus, width)
            if corpus is not None:
                length = choice(settings, 'framesizea', FRAME_SIZES, '2048')
                rows = len(corpus_cycles(corpus, length))
                parts.append(f"wavetable bank ~{_fmt_bytes(table_bytes)} ({rows:,} unique corpus cycles)")
                tips.append("Use a smaller corpus or adjust Frame Size")
            else:
                parts.append(f"wavetable bank ~{_fmt_bytes(table_bytes)}")
        elif name == 'SpectralPad':
            size = int(choice(settings, 'tablesize', FFT_SIZES[FFT_SIZES.index('4096'):], '65536'))
            pad_bytes = size * (12 * width + 64)
            parts.append(f"PADsynth tables ~{_fmt_bytes(pad_bytes)} (table size {size:,})")
            tips.append("Lower Table Size or Polyphony Voices")
        elif name in SPECTRAL or name == 'WaveScanSynth':
            effective_channels, history = output_channels, 0
            if corpus is not None:
                if name in HISTORY:
                    entry = _fixed_slice(corpus, settings)
                    slice_bytes = entry.frame_count * entry.channels * width
                    effective_channels, history = entry.channels, entry.duration
                    parts.append(f"selected corpus slice ~{_fmt_bytes(slice_bytes)} ({entry.duration:.2f}s, {entry.channels} ch)")
                else:
                    packed_channels = min(output_channels, max(entry.channels for entry in corpus.slices))
                    bank = CorpusBank(corpus, channels=packed_channels)
                    audio_bytes = bank.frames * packed_channels * width
                    parts.append(f"packed corpus audio bank ~{_fmt_bytes(audio_bytes)} ({packed_channels} ch, {len(corpus.slices):,} slices)")
                    tips.append("Use a smaller corpus or fewer output channels")
                    if name not in SPECTRAL_PAIR or {'snd1', 'snd2'} <= slots:
                        effective_channels = packed_channels
            elif name in HISTORY:
                info, frames = _input_info(inputs, 'snd')
                history = duration if routed else frames / info.sample_rate if info else 0
            if name in SPECTRAL and not _fixed_dry_delay(module, name, settings, offline):
                fft_values = FFT_SIZES[2:] if name == 'SpectralDelay' else FFT_SIZES
                size = int(choice(settings, 'fftsize', fft_values, '1024'))
                overlaps = choice(settings, 'overlaps', (1, 2, 4, 8, 16), 4)
                delay = max(slider(settings, 'maxd', 5), MAX_FFT_SIZE / rate) if name == 'SpectralDelay' else 0
                if name in HISTORY:
                    history = max(history, size / (overlaps * rate))
                spec_bytes = spectral_bytes(name, size, overlaps, effective_channels, rate, width,
                                            history=history, delay=delay)
                if spec_bytes >= 32 * 1024 ** 2:
                    extra = f", {delay:.1f}s max delay" if delay else (f", {history:.1f}s history" if history else "")
                    parts.append(f"FFT buffers ~{_fmt_bytes(spec_bytes)} (FFT {size:,}, {overlaps}x overlaps{extra})")
                    tips.append("Lower FFT Size, FFT Overlaps, or Max Delay")

        if parts:
            lines.append(f"• Mosaique{name}: " + "; ".join(parts))

    tips.append("Raise RAM Budget in Offline Render settings (or set CECILIA_RAM_BUDGET_GB) if your system has enough free memory")
    unique_tips = list(dict.fromkeys(tips))
    sections = []
    if lines:
        sections.append("Estimated usage:\n" + "\n".join(lines))
    if unique_tips:
        sections.append("Suggestions:\n" + "\n".join(f"• {tip}" for tip in unique_tips))
    return "\n\n".join(sections)
