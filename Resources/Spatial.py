"""Circular routing in Cecilia output-channel order."""


CHANNEL_LAYOUTS = ["Distributed", "Stereo Pairs"]


def rotate_channels(signal, position, rate):
    from .audio import Phasor, Selector, Sig, Wrap

    count = len(signal)
    if count == 1:
        return signal
    offset = (Phasor(rate) + position) * -count
    indices = Wrap(Sig(list(range(count)), add=offset), min=0, max=count)
    lanes = [Sig(signal[channel]) for channel in range(count)]
    rotation = Selector(lanes + lanes[:1], voice=indices)
    rotation.setMode(1)
    return rotation
