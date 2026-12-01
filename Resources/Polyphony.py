"""Virtual-fundamental voicing for Cecilia's polyphony controls."""

from random import Random


HASEGAWA_MODE = '18 - Hasegawa'
HARMONIC_RANKS = tuple(map(str, range(1, 35)))
HASEGAWA_POPUPS = (
    ('low', 'Low Harmonic', HARMONIC_RANKS, '13'),
    ('high', 'High Harmonic', HARMONIC_RANKS, '34'),
    ('anchor', 'Series Anchor', ('Random', *HARMONIC_RANKS), 'Random'),
    ('variation', 'Variation', tuple(map(str, range(1, 33))), '1'),
)


def hasegawa_spread(voices, low, high, anchor, variation):
    """Treat the original voice as the anchor and tune all voices to rank/anchor."""
    low, high = sorted((int(low), int(high)))
    ranks = range(low, high + 1)
    rng = Random(int(variation))
    anchor = rng.choice(ranks) if anchor == 'Random' else int(anchor)
    pool = [rank for rank in ranks if rank != anchor] or list(ranks)

    voicing = [1.0]
    while len(voicing) < voices:
        count = min(voices - len(voicing), len(pool))
        voicing.extend(rank / anchor for rank in rng.sample(pool, count))
    return voicing
