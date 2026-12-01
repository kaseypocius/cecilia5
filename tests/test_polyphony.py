"""Tests for shared virtual-fundamental voice ratios."""

import random
import unittest

from Resources.Polyphony import hasegawa_spread


class HasegawaTests(unittest.TestCase):
    def test_fixed_anchor_can_sit_outside_the_draw_range(self):
        ratios = hasegawa_spread(5, '17', '20', '13', '1')
        self.assertEqual(ratios[0], 1.0)
        self.assertEqual(sorted(ratios[1:]), [rank / 13 for rank in range(17, 21)])

    def test_random_anchor_and_ranks_share_the_same_fundamental(self):
        ratios = hasegawa_spread(10, '13', '34', 'Random', '1')
        anchor = 17  # The first draw from the default inclusive range with seed 1.
        ranks = [round(ratio * anchor) for ratio in ratios]
        self.assertEqual(ranks[0], anchor)
        self.assertEqual(len(set(ranks)), 10)
        self.assertTrue(all(13 <= rank <= 34 for rank in ranks))
        self.assertEqual(ratios, [rank / anchor for rank in ranks])

    def test_variation_is_repeatable_and_local_to_the_voicing(self):
        state = random.getstate()
        ratios = hasegawa_spread(6, '13', '34', 'Random', '2')
        self.assertEqual(ratios, hasegawa_spread(6, '34', '13', 'Random', '2'))
        self.assertNotEqual(ratios, hasegawa_spread(6, '13', '34', 'Random', '3'))
        self.assertEqual(random.getstate(), state)

    def test_narrow_range_repeats_only_after_using_available_ranks(self):
        ratios = hasegawa_spread(7, '12', '14', '13', '1')
        for start in (1, 3, 5):
            self.assertEqual(set(ratios[start:start + 2]), {12 / 13, 14 / 13})
        self.assertEqual(hasegawa_spread(4, '8', '8', 'Random', '1'), [1.0] * 4)
        self.assertEqual(hasegawa_spread(1, '1', '34', '34', '1'), [1.0])
