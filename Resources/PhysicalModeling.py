"""Shared physical models for the synthesis and audio-input modules."""

from functools import lru_cache
from math import cos, tau

import numpy as np

from .API_interface import cpopup, cslider, csplitter
from .constants import MODAL_PERCUSSION_MATERIALS


MATERIALS = {
    **MODAL_PERCUSSION_MATERIALS,
    "Ceramic": [(1, 1, 0.65), (2.43, 0.79, 0.56), (4.34, 0.46, 0.43),
                (6.12, 0.27, 0.30), (8.71, 0.14, 0.20)],
    "Glass": [(1, 0.8, 1.2), (2.32, 0.98, 1.12), (4.53, 0.40, 0.90),
              (6.74, 0.28, 0.76), (9.2, 0.23, 0.51)],
    "Membrane": [(1, 1, 0.48), (1.59, 0.68, 0.30), (2.14, 0.48, 0.24),
                 (2.30, 0.34, 0.17), (2.65, 0.24, 0.13)],
}
RING_NODES = 64
RING_STIFFNESS = {"Flexible": 3.5, "Balanced": 8, "Rigid": 16}
RING_DAMPING = {"Light": 0.65, "Medium": 1.6, "Heavy": 3.8}
RING_EXCITATION = {"Point": 0.9, "Mallet": 3.1, "Double Strike": 1.6}
STRING_MINIMUM = 15


def string_modes(excitation, pitch, damping, pick, stiffness, sympathetic, channels, mul=1, *,
                 stiffness_fixed=None, sympathetic_fixed=None):
    from .audio import AllpassWG, ButHP, Delay, Exp, Interp, Mix, Sig, Waveguide

    reflected = Delay(excitation, delay=pick / pitch, maxdelay=0.5 / STRING_MINIMUM)
    pluck = Sig(excitation, add=-reflected)
    if stiffness_fixed == 0:
        main = Waveguide(pluck, freq=pitch, dur=damping, minfreq=STRING_MINIMUM)
    elif stiffness_fixed == 1:
        feedback = Exp(Sig(-4.60517 / (pitch * damping)))
        main = AllpassWG(pluck, freq=pitch, feed=feedback, detune=0.65, minfreq=STRING_MINIMUM)
    else:
        string = Waveguide(pluck, freq=pitch, dur=damping, minfreq=STRING_MINIMUM)
        feedback = Exp(Sig(-4.60517 / (pitch * damping)))
        stiff = AllpassWG(pluck, freq=pitch, feed=feedback, detune=0.65, minfreq=STRING_MINIMUM)
        main = Interp(string, stiff, stiffness)
    if sympathetic_fixed == 0:
        return Mix([main], voices=channels, mul=mul)
    bridge = ButHP(main, freq=pitch, mul=0.25)
    octave = Waveguide(bridge, freq=2.003 * pitch, dur=0.65 * damping,
                       minfreq=2.003 * STRING_MINIMUM, mul=sympathetic)
    return Mix([main, octave], voices=channels, mul=mul)


def material_modes(excitation, pitch, decay, morph, endpoints, sample_rate, channels, mul=1):
    from .audio import Clip, ComplexRes, Mix

    limit = 0.48 * sample_rate
    modes = []
    for a, b in zip(MATERIALS[endpoints[0]], MATERIALS[endpoints[1]]):
        ratio_a, level_a, decay_a = a
        ratio_b, level_b, decay_b = b
        frequency = pitch * (ratio_a + morph * (ratio_b - ratio_a))
        duration = decay * (decay_a + morph * (decay_b - decay_a))
        level = level_a + morph * (level_b - level_a)
        fade = Clip((limit - frequency) / (0.04 * sample_rate), min=0, max=1, mul=level)
        modes.append(ComplexRes(excitation, freq=Clip(frequency, min=1, max=limit), decay=duration, mul=fade))
    return Mix(modes, voices=channels, mul=mul)


@lru_cache(maxsize=32)
def ring_modes(stiffness, damping, excitation):
    """Return the damped normal-mode frequencies and spatial force coefficients."""
    node = np.arange(RING_NODES)
    distance = np.minimum(node, RING_NODES - node)
    impulse = np.exp(-0.5 * (distance / RING_EXCITATION[excitation]) ** 2)
    if excitation == "Double Strike":
        impulse += 0.75 * np.roll(impulse, RING_NODES // 3)
    shape = np.fft.rfft(impulse) / RING_NODES
    shape[0] = 0
    shape[-1] *= 0.5
    modes = np.arange(len(shape))
    # The circular Laplacian contributes 4 k sin²(pi m / N) to each mode.
    omega = np.sqrt((tau * 3.4) ** 2 + (2 * tau * stiffness * np.sin(np.pi * modes / RING_NODES)) ** 2
                    - damping ** 2)
    return omega, shape


def driven_string(module, signal, frequency):
    from .audio import ButLP, Clip

    pitch = Clip(frequency, min=STRING_MINIMUM, max=0.12 * module.sr)
    excitation = ButLP(signal, freq=Clip(module.brightness, min=100, max=0.45 * module.sr), mul=module.drive)
    trim = Clip(12 / (pitch * module.damping), min=0.015, max=0.65)
    stiff_fixed = module._offline_fixed_values("stiffness")
    symp_fixed = module._offline_fixed_values("sympathetic")
    return string_modes(
        excitation, pitch, module.damping, module.pick, module.stiffness,
        module.sympathetic, len(signal), mul=trim,
        stiffness_fixed=stiff_fixed[0] if stiff_fixed is not None else None,
        sympathetic_fixed=symp_fixed[0] if symp_fixed is not None else None,
    )


def driven_material(module, signal, frequency):
    from .audio import ButHP, ButLP, Selector, Sig

    direct = Sig(signal, mul=module.drive)
    tex_fixed = module._offline_fixed_values("texture")
    if tex_fixed == (0,):
        excitation = direct
    elif tex_fixed == (1,):
        excitation = ButHP(direct, freq=650)
    elif tex_fixed == (2,):
        excitation = ButLP(direct, freq=1400)
    else:
        brushed = ButHP(direct, freq=650)
        soft = ButLP(direct, freq=1400)
        excitation = Selector([direct, brushed, soft], voice=module.texture)
        excitation.setMode(1)
    return material_modes(excitation, frequency, module.decay, module.material,
                          (module.materiala_value, module.materialb_value), module.sr, len(signal), mul=0.08)


def driven_ring(module, signal, frequency):
    from .audio import Clip, ComplexRes, Cos, Mix, Phasor, Sig

    stiffness = RING_STIFFNESS[module.stiffness_value]
    damping = RING_DAMPING[module.damping_value]
    omega, force = ring_modes(stiffness, damping, module.excitation_value)
    # Keep the lowest 12 nonuniform modes. Their frequencies and pickup
    # weights come from the same ring as the scanned oscillator.
    response = force[1:13] / omega[1:13]
    levels = np.abs(response)
    levels /= levels.sum()
    ratios = (omega[1:13] / omega[1]).tolist()
    phases = np.angle(response).tolist()
    fixed_scan = module._offline_fixed_values("scanrate", "pickup")
    static_pickup = fixed_scan[1] if (fixed_scan is not None and fixed_scan[0] == 0) else None
    pickup = None if static_pickup is not None else Sig(Phasor(module.scanrate), add=module.pickup)
    excitation = Sig(signal, mul=module.drive)
    duration = module.ringtime * (RING_DAMPING["Medium"] / damping)
    limit = 0.48 * module.sr
    modes = []
    for mode, (ratio, level, phase) in enumerate(zip(ratios, levels.tolist(), phases), start=1):
        pitch = frequency * ratio
        if static_pickup is not None:
            radiated = cos(tau * mode * static_pickup + phase) * level
        else:
            radiated = Cos(Sig(pickup, mul=tau * mode, add=phase), mul=level)
        fade = Clip((limit - pitch) / (0.04 * module.sr), min=0, max=1, mul=radiated)
        modes.append(ComplexRes(excitation, freq=Clip(pitch, min=1, max=limit), decay=duration, mul=fade))
    return Mix(modes, voices=len(signal), mul=0.18)


def process(module, model, *, multiband=False):
    from .audio import Clip, DCBlock, FourBand, Interp, Mix, Sig, Tanh

    dry = module.addSampler("snd")
    if module._offline_fixed_values("mix") == (0,):
        return Sig(dry, mul=module.env)
    module.reportPreparation("Building multiband resonators" if multiband else "Building resonator bank")
    if not multiband:
        wet = Tanh(DCBlock(model(module, dry, module.frequency)), mul=0.85)
        return Interp(dry, wet, module.mix, mul=module.env)

    controls = [Clip(Sig(module.splitter[i]), min=20, max=module.sr * limit)
                for i, limit in enumerate((0.42, 0.44, 0.46))]
    split = FourBand(dry, *controls)
    channels = len(dry)
    pitches = [module.band1pitch, module.band2pitch, module.band3pitch, module.band4pitch]
    amounts = [module.band1mix, module.band2mix, module.band3mix, module.band4mix]
    wet = Tanh(DCBlock(model(module, split, Sig(module.duplicate(pitches, channels)))), mul=0.85)
    bands = Interp(split, wet, Sig(module.duplicate(amounts, channels)))
    return Interp(dry, Mix(bands, voices=channels), module.mix, mul=module.env)


def frequency_control(default):
    return cslider(name="frequency", label="Frequency", min=25, max=5500, init=default,
                   rel="log", unit="Hz", col="blue")


def band_controls():
    controls = [csplitter(name="splitter", label="Crossovers", min=20, max=16000,
                          init=[150, 600, 2200], rel="log", gliss=0.15, unit="Hz", col="blue")]
    for band, (label, frequency) in enumerate(zip(("Low", "Low Mid", "High Mid", "High"),
                                                  (100, 330, 1100, 3100)), start=1):
        controls.extend((
            cslider(name=f"band{band}pitch", label=f"{label} Frequency", min=25, max=5500, init=frequency,
                    rel="log", unit="Hz", half=True, col="blue", help="Tune this band's lowest mode."),
            cslider(name=f"band{band}mix", label=f"{label} Mix", min=0, max=1, init=0.75, unit="",
                    half=True, col="green", help="Blend this band's dry signal and resonator output."),
        ))
    return controls


def mix_control():
    return cslider(name="mix", label="Dry / Wet", min=0, max=1, init=0.65, unit="", col="green")


def string_controls():
    return [
        cslider(name="pick", label="Pick Position", min=0.05, max=0.5, init=0.2, half=True, col="blue"),
        cslider(name="brightness", label="Brightness", min=200, max=16000, init=11500,
                rel="log", unit="Hz", half=True, col="orange"),
        cslider(name="damping", label="Damping Time", min=0.06, max=6, init=0.8,
                rel="log", unit="sec", col="blue"),
        cslider(name="stiffness", label="Stiffness", min=0, max=1, init=0.1, half=True, col="green"),
        cslider(name="sympathetic", label="Sympathetic", min=0, max=1, init=0.2, half=True, col="green"),
        cslider(name="drive", label="Input Drive", min=0.1, max=4, init=1, rel="log", col="orange"),
    ]


def material_controls():
    return [
        cslider(name="material", label="Material Morph", min=0, max=1, init=0.35, col="green"),
        cslider(name="texture", label="Input Texture", min=0, max=2, init=0, col="orange",
                help="Blend direct input at 0, brushed high-pass at 1, and soft low-pass at 2."),
        cslider(name="decay", label="Decay", min=0.05, max=3, init=0.45,
                rel="log", unit="sec", half=True, col="blue"),
        cslider(name="drive", label="Input Drive", min=0.1, max=4, init=1,
                rel="log", half=True, col="orange"),
        cpopup(name="materiala", label="Material A", value=list(MATERIALS), init="Wood", rate="i"),
        cpopup(name="materialb", label="Material B", value=list(MATERIALS), init="Bell", rate="i"),
    ]


def ring_controls():
    return [
        cslider(name="pickup", label="Pickup Position", min=0, max=1, init=0, half=True, col="green"),
        cslider(name="scanrate", label="Pickup Rate", min=-8, max=8, init=0.45,
                unit="Hz", half=True, col="green"),
        cslider(name="ringtime", label="Ring Time", min=0.02, max=3, init=0.45,
                rel="log", unit="sec", half=True, col="blue"),
        cslider(name="drive", label="Input Drive", min=0.1, max=4, init=1,
                rel="log", half=True, col="orange"),
        cpopup(name="stiffness", label="Stiffness", value=list(RING_STIFFNESS), init="Balanced", rate="i"),
        cpopup(name="damping", label="Damping", value=list(RING_DAMPING), init="Medium", rate="i"),
        cpopup(name="excitation", label="Excitation", value=list(RING_EXCITATION), init="Point", rate="i"),
    ]
