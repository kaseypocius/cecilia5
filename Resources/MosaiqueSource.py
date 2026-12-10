"""Use Mosaïque slices as oscillator tables and inputs to Cecilia DSP graphs."""

import os
import random
from functools import wraps

from . import MosaiqueBridge, MosaiqueCorpus, MosaiqueGranular
from .API_interface import cfilein, cgen, cpopup, cslider, ctoggle


SPECTRAL_PAIR = ("CrossSynth", "CrossSynth2", "Morphing")
SPECTRAL_SINGLE = ("AddResynth", "BinModulator", "BinWarper", "Shifter", "SpectralDelay",
                   "SpectralFilter", "SpectralGate", "SpectralWarper", "Transpose", "Vectral")
AXES = ("x", "y", "z")


def corpus_input(*, optional=False):
    return cfilein(name="manifest", label="Corpus JSON", file_type="json", corpus=True, optional=optional)


def controls(*, live=True, pair=False, neighbors=1):
    choices = [cslider(name=axis, label=axis.upper(), min=-1, max=1, init=0, unit="",
                      half=live, up=not live, col="green" if live else "grey",
                      help="Coordinate used when playback starts." if not live else "Coordinate in the corpus.")
               for axis in AXES]
    choices += [ctoggle(name="warp" + axis, label="Warp " + axis.upper(), init=False,
                        rate="k" if live else "i", col="green1",
                        help=f"Evenly redistribute corpus slices along {axis.upper()}.") for axis in AXES]
    if pair:
        choices.append(cpopup(name="corpusinput", label="Corpus Input", value=["First", "Second", "Both"],
                              init="Both", rate="i",
                              help="Choose which input(s) are supplied by Corpus JSON vs. external audio."))
    if live:
        choices += [
            cslider(name="neighbors", label="Neighbors", min=1, max=16, init=neighbors, res="int", unit="", half=True, col="green",
                    help="Number of nearest corpus slices kept in the match pool."),
            cslider(name="matchrate", label="Match Rate", min=.5, max=40, init=6, rel="log", unit="Hz", col="green",
                    help="How often the corpus is queried for a new slice match."),
            cpopup(name="neighbormode", label="Neighbor Choice", value=["Closest", "Cycle", "Random"],
                   init="Closest", rate="k",
                   help="Select the closest slice, cycle through neighbors, or pick randomly."),
            ctoggle(name="hold", label="Hold Match", init=False, col="green1",
                    help="Freeze the current corpus slice match."),
            cpopup(name="matchsource", label="Match Source", value=["Local Corpus", "Live Max"],
                   init="Local Corpus", rate="i",
                   help="Query the local Corpus JSON or receive live slice IDs from Max over OSC."),
            cgen(name="bridgeports", label="Bridge Ports", init=list(MosaiqueBridge.DEFAULT_PORTS), rate="i",
                 help="Two UDP ports (send, receive) for Live Max OSC bridge, e.g. 9001, 9002."),
        ]
    return choices


def paired_inputs(index):
    return (("snd1",), ("snd2",), ("snd1", "snd2"))[max(0, min(2, int(index)))]


def corpus_variant_base(path):
    """Identify the processor behind a corpus variant, including saved names."""
    parts = os.fspath(path).replace("\\", "/").split("/")[-2:]
    if len(parts) == 2 and parts[0] == "Mosaique":
        return os.path.splitext(parts[1])[0].removeprefix("Mosaique")
    return ""


def replaced_inputs(module, *, is_source):
    """Audio slots supplied by the corpus in a serialized render snapshot."""
    settings = module.get("settings", {})
    inputs = settings.get("userInputs", {})
    if not module.get("builtin") or not inputs.get("manifest", {}).get("path"):
        return ()
    name = corpus_variant_base(module["module_path"])
    if name in SPECTRAL_PAIR:
        return paired_inputs(settings.get("userTogglePopups", {}).get("corpusinput", 2))
    if name == "WaveScanSynth":
        return ("table",)
    if name == "SinusoidalNoiseResynth":
        return ("recording",)
    return ("snd",) if is_source and name in SPECTRAL_SINGLE else ()


def initial_matches(corpus, state, count):
    sliders = {widget.getName(): widget.getValue() for widget in state["userSliders"]}
    popups = {widget.getName(): widget.getValue() for widget in state["userTogglePopups"]}
    point = tuple(sliders.get(axis, 0) for axis in AXES)
    warp = tuple(bool(popups.get("warp" + axis, False)) for axis in AXES)
    return tuple(entry for entry, _ in corpus.nearest(point, count, warp_axes=warp))


def prepare_warp_for_playback(corpus, axes):
    # Live toggles must take effect at the next match without a sort on the
    # audio thread. Offline workers already run in parallel across jobs.
    offline = os.environ.get("CECILIA_OFFLINE_WORKER") == "1"
    if any(axes) or not offline:
        corpus.prepare_warp(parallel=not offline)
    if not offline:
        corpus.prepare_spatial_index(axes)


def prepared_corpus(state, path):
    checked = state.pop('_prepared_corpus', None)
    if checked is not None and checked[0] == path:
        return checked[1]
    return MosaiqueCorpus.load_corpus(path)


def prepare_spectral_slice(instance, report=None):
    """Resolve one bounded source before planning a spectral-history warmup."""
    path = instance.state["userInputs"].get("manifest", {}).get("path")
    if not path or not getattr(instance.module_class, "uses_corpus_spectrum", False):
        return None
    if report is not None:
        report("Reading corpus index")
    corpus = prepared_corpus(instance.state, path)
    return initial_matches(corpus, instance.state, 1)[0]


class SliceSelection:
    """Move among preloaded slice readers without rebuilding DSP on a match."""

    def __init__(self, module, corpus, *, minimum_neighbors=1):
        from .audio import CeciliaLib, Metro, TrigFunc

        self.module = module
        self.corpus = corpus
        self.minimum_neighbors = minimum_neighbors
        self.warp = [bool(getattr(module, "warp" + axis + "_value")) for axis in AXES]
        prepare_warp_for_playback(corpus, self.warp)
        self.held = bool(module.hold_value)
        self.mode = module.neighbormode_index
        self.random = random.Random(0x4D4F53)
        self.event = 0
        self.query = None
        self.bridge = None
        self.pending = None
        self.bindings = []
        count = max(minimum_neighbors, round(module._sliders["neighbors"].widget.getValue()))
        self.matches = initial_matches(corpus, CeciliaLib.moduleOwner().state, count)
        self.selected = self._pair(self.matches, 0)
        offline = os.environ.get("CECILIA_OFFLINE_WORKER") == "1"
        if module.matchsource_value == "Live Max" and not corpus.native and not offline:
            ports = MosaiqueBridge.validate_ports(module.bridgeports_value)
            try:
                self.bridge = MosaiqueBridge.BridgeClient(*ports)
            except OSError as error:
                print(f"Mosaïque bridge unavailable ({error}). Using Local Corpus.")

        fixed_query = offline and (
            self.held or (self.mode == 0 and module._offline_fixed_values("x", "y", "z", "neighbors") is not None)
        )
        self._static_offline = fixed_query
        if fixed_query:
            self.clock = None
            self.trigger = None
        else:
            self.clock = Metro(time=1 / module.matchrate).stop()
            self.trigger = TrigFunc(self.clock, self._advance)
            delay = getattr(CeciliaLib.getVar("audioServer"), "analysis_warmup", 0.0)
            self.clock.play(delay=delay)

    @staticmethod
    def _pair(matches, index):
        return matches[index], matches[(index + 1) % len(matches)]

    def _advance(self):
        if self.held:
            return
        point = tuple(getattr(self.module, axis).get() for axis in AXES)
        count = max(self.minimum_neighbors, round(self.module.neighbors.get()))
        warp = tuple(self.warp)
        query = point, count, warp
        if self.query != query:
            self.matches = tuple(entry for entry, _ in self.corpus.nearest(point, count, warp_axes=warp))
            self.query = query
        matches = self.matches
        if self.bridge is not None and not any(warp):
            reply = self.bridge.result
            if reply is not None and reply[0] == self.pending:
                returned = tuple(entry for key in dict.fromkeys(reply[1])
                                 if (entry := self.corpus.get(*key)) is not None)
                if returned:
                    matches = returned + tuple(entry for entry in matches if entry not in returned)
                    matches = matches[:count]
            self.pending = self.bridge.request(point, count)
        else:
            self.pending = None
        if self.mode == 1:
            index = self.event % len(matches)
        elif self.mode == 2:
            index = self.random.randrange(len(matches))
        else:
            index = 0
        self.event += 1
        selected = self._pair(matches, index)
        if self.selected != selected:
            self.selected = selected
            for update in self.bindings:
                update(selected)

    def read(self, describe, render):
        from .audio import Sig

        def reader(value):
            region = Sig(value)
            return render(region), lambda target: setattr(region, 'value', target)

        return self.crossfade(describe, reader)

    def crossfade(self, describe, reader):
        from .audio import Interp, SigTo

        value = describe(self.selected)
        if self._static_offline:
            signal, _ = reader(value)
            return signal
        signals, select = zip(reader(value), reader(value))
        fade = SigTo(0, time=.012, init=0)
        lane = 0

        def update(selected):
            nonlocal lane, value
            target = describe(selected)
            if value != target:
                lane = 1 - lane
                select[lane](target)
                fade.value = lane
                value = target

        self.bindings.append(update)
        return Interp(signals[0], signals[1], fade)

    def close(self):
        if self.clock is not None:
            self.clock.stop()
        if self.trigger is not None:
            self.trigger.stop()
        self.bindings.clear()
        if self.bridge is not None:
            self.bridge.close()


class SliceSources:
    def open_corpus(self):
        from .audio import CeciliaLib

        path, _ = self.getFileinSource("manifest")
        if path:
            self.reportPreparation("Reading corpus index")
            return prepared_corpus(CeciliaLib.moduleOwner().state, path)
        return None

    def live_slices(self, corpus, *, minimum_neighbors=1):
        self._slice_selection = SliceSelection(self, corpus, minimum_neighbors=minimum_neighbors)
        return self._slice_selection

    def fixed_slices(self, corpus, count):
        from .audio import CeciliaLib

        return initial_matches(corpus, CeciliaLib.moduleOwner().state, count)

    def warpx(self, value):
        self._warp_axis(0, value)

    def warpy(self, value):
        self._warp_axis(1, value)

    def warpz(self, value):
        self._warp_axis(2, value)

    def _warp_axis(self, axis, value):
        if (selection := getattr(self, "_slice_selection", None)) is not None:
            selection.warp[axis] = bool(value)
            selection.pending = None

    def hold(self, value):
        if (selection := getattr(self, "_slice_selection", None)) is not None:
            selection.held = bool(value)
            selection.pending = None

    def neighbormode(self, index, value):
        if (selection := getattr(self, "_slice_selection", None)) is not None:
            selection.mode = index

    def _cleanup(self):
        if (selection := getattr(self, "_slice_selection", None)) is not None:
            selection.close()
        super()._cleanup()


class PackedSlices:
    def __init__(self, module, corpus):
        from .audio import DataTable

        channels = min(module.nchnls, max(entry.channels for entry in corpus.slices))
        self.bank = MosaiqueGranular.CorpusBank(corpus, channels=channels)
        self.table = self.bank.load_data_table(DataTable, progress=module.reportPreparation,
                                               detail="Loading corpus slice table")

    def region(self, entry):
        return [self.bank.offset(entry) / self.bank.frames, max(0, entry.frame_count - 1) / self.bank.frames,
                entry.duration, entry.frame_count]


def loop_region(table, region):
    from .audio import Clip, Phasor, Pointer2, Sig

    start, span, duration = (Sig(region[index]) for index in range(3))
    phase = Phasor(1 / duration)
    edge = Clip(duration * 200, min=8, max=400)
    fade = Clip(phase * edge, min=0, max=1) * Clip((1 - phase) * edge, min=0, max=1)
    position = start + Clip(phase * (span + 1 / table.getSize()), min=0, max=span)
    return Pointer2(table, position, interp=2, autosmooth=False, mul=fade), phase


def guard_fft_resize(method):
    """Leave the current live FFT installed if replacement buffers won't fit."""
    control = method.__name__

    @wraps(method)
    def resize(module, index, value):
        from .audio import CeciliaLib
        from .MosaiqueMemory import processor_name, spectral_bytes
        from .RenderMemory import process_rss, require_memory, sample_width

        engine = CeciliaLib.getVar('audioServer')
        analyzer = getattr(module, 'fin', None)
        if analyzer is None:
            analyzer = getattr(module, 'fin1', None)
        if analyzer is None:
            return method(module, index, value)
        size, overlaps = int(analyzer.size), int(analyzer.overlaps)
        requested = (int(value), overlaps) if control == 'fftsize' else (size, int(value))
        if requested == (size, overlaps):
            return
        reservation = getattr(engine, '_live_corpus_memory', None)
        if reservation is None:
            return method(module, index, value)

        budget, allocated, baseline = reservation
        context = module._cecilia_owner
        name = processor_name(context.path)
        channels = max(len(getattr(module, attr, ())) for attr in ('snd', 'snd1', 'snd2'))
        width = sample_width()
        delay = getattr(getattr(module, 'dls', None), '_maxdelay', 0)
        previous = spectral_bytes(name, size, overlaps, channels, module.sr, width, delay=delay)
        replacement = spectral_bytes(name, *requested, channels, module.sr, width, delay=delay)
        resident = process_rss(os.getpid())
        growth = max(0, resident - baseline) if resident is not None and baseline is not None else 0
        try:
            require_memory(replacement, budget - max(allocated, growth), 'Mosaïque FFT resize')
        except MemoryError as error:
            widget = next(widget for widget in context.state['userTogglePopups'] if widget.getName() == control)
            previous_index = getattr(module, control + '_index')
            if hasattr(widget, 'setValue'):
                widget.setValue(previous_index)
            CeciliaLib.showErrorDialog('Playback RAM budget', str(error))
            return

        method(module, index, value)
        setattr(module, control + '_index', index)
        engine._live_corpus_memory = (budget, allocated - previous + replacement, baseline)

    return resize


class SpectralInputs(SliceSources):
    uses_corpus_spectrum = True

    def addSampler(self, name, pitch=1, amp=1):
        from .audio import CeciliaLib, DataTable, Sig

        instance = CeciliaLib.moduleOwner()
        if instance.upstream is not None and name == instance.primary_input:
            return super().addSampler(name, pitch, amp)
        path, _ = self.getFileinSource("manifest")
        inputs = paired_inputs(self.corpusinput_index) if hasattr(self, "corpusinput_index") else ("snd",)
        if not path or name not in inputs:
            if not path and not hasattr(self, "corpusinput_index"):
                raise ValueError("Build or select a Mosaïque corpus in Corpus JSON.")
            return super().addSampler(name, pitch, amp)
        if getattr(self, "spectral_buffer_input", None):
            entry = instance.state["_corpus_spectral_slice"]
            self._corpus_spectral_table = MosaiqueGranular.load_audio_table(
                DataTable, entry.path, start=entry.start_frame, frames=entry.frame_count,
                progress=self.reportPreparation, detail="Loading selected spectral slice",
            )
            size = self._corpus_spectral_table.getSize()
            region = Sig([0, (size - 1) / size, entry.duration])
            signal, self._corpus_spectral_phase = loop_region(self._corpus_spectral_table, region)
            self._corpus_spectral_duration = entry.duration
        else:
            if not hasattr(self, "_corpus_spectral_bank"):
                corpus = self.open_corpus()
                self._corpus_spectral_bank = PackedSlices(self, corpus)
                self.live_slices(corpus, minimum_neighbors=len(inputs))
            bank = self._corpus_spectral_bank
            rank = inputs.index(name)
            signal = self._slice_selection.read(lambda pair: bank.region(pair[rank]),
                                                lambda region: loop_region(bank.table, region)[0])
        return Sig(signal, mul=amp)

    def getSamplerDur(self, name):
        if hasattr(self, "_corpus_spectral_duration"):
            return self._corpus_spectral_duration
        return super().getSamplerDur(name)
