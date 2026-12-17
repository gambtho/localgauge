"""The tier rule's published odds, reproduced through the report's own interval."""

import unittest

from scripts.simulate_comparison import simulate

SEVENTY_PERCENT = 1


class SimulationTests(unittest.TestCase):
    def test_forty_tasks_at_the_seventy_percent_tier(self):
        above = simulate(40, SEVENTY_PERCENT, 0.80, 0.85)
        self.assertAlmostEqual(above["supported"], 0.87, delta=0.05)
        at_tier = simulate(40, SEVENTY_PERCENT, 0.70, 0.85)
        self.assertAlmostEqual(at_tier["half_width"], 0.165, delta=0.015)
        self.assertAlmostEqual(at_tier["coverage"], 0.93, delta=0.04)
        below = simulate(40, SEVENTY_PERCENT, 0.50, 0.85)
        self.assertLessEqual(below["supported"], 0.06)


if __name__ == "__main__":
    unittest.main()
