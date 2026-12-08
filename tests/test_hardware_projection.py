import unittest

from scripts.hardware_projection import CAVEAT, project_candidate, render_scenarios_csv


class HardwareProjectionTest(unittest.TestCase):
    def model(self, **changes: dict) -> dict:
        model = {
            "version": 1,
            "baseline": {
                "tasks_per_hour": 22.199,
                "prefill_tps": 800.0,
                "decode_tps": 33.6,
                "prefill_fraction": 0.155,
                "decode_fraction": 0.747,
                "residual_fraction": 0.098,
            },
            "candidates": [],
        }
        model.update(changes)
        return model

    def calibration_candidate(self) -> dict:
        return {
            "name": "4060 Ti calibration",
            "corpus_row_ids": {"prefill": "MEASURED-P", "decode": "MEASURED-D"},
            "prefill_tps": [800, 800],
            "decode_tps": [33.6, 33.6],
            "batch_scaling": {"2": [1.2809432388916022, 1.2809432388916022], "4": [1.393419536357591, 1.393419536357591]},
            "overlap_credit": {"2": [1.0, 1.0], "4": [1.0, 1.0]},
            "prefill_interference": [0.0, 0.0],
            "quality_multiplier": [1.0, 1.0],
            "host_limit": {"4": [1.0, 1.0]},
            "measured": {"1": 22.199, "2": 31.281, "4": 37.039},
        }

    def test_reproduces_measured_4060_ti_rows_within_half_percent_band(self):
        scenarios = project_candidate(self.model(), self.calibration_candidate())
        for concurrency in (1, 2, 4):
            row = next(row for row in scenarios if row["concurrency"] == concurrency)
            measured = self.calibration_candidate()["measured"][str(concurrency)]
            self.assertAlmostEqual(row["low"], measured, delta=measured * 0.005)
            self.assertAlmostEqual(row["high"], measured, delta=measured * 0.005)

    def test_c2_inputs_require_corpus_row_ids_for_prefill_and_decode(self):
        candidate = self.calibration_candidate()
        candidate["corpus_row_ids"] = {"prefill": "MISSING"}
        with self.assertRaisesRegex(ValueError, "corpus_row_ids.decode"):
            project_candidate(self.model(), candidate)

    def test_sensitivity_dimensions_change_low_band_without_touching_measurement(self):
        candidate = self.calibration_candidate()
        candidate.update(
            {
                "prefill_tps": [700, 900],
                "decode_tps": [30, 40],
                "batch_scaling": {"2": [1.2, 1.8], "4": [1.8, 2.8]},
                "overlap_credit": {"2": [1.0, 1.2], "4": [1.0, 1.2]},
                "prefill_interference": [0.2, 0.0],
                "quality_multiplier": [0.85, 1.0],
                "host_limit": {"4": [0.7, 1.0]},
            }
        )
        scenarios = project_candidate(self.model(), candidate)
        self.assertTrue(all(row["low"] < row["high"] for row in scenarios if row["concurrency"] > 1))
        self.assertNotIn("measured", scenarios[0])
        for row in scenarios:
            self.assertEqual(row["label"], CAVEAT)

    def test_rendered_scenarios_are_deterministic_and_carry_caveat(self):
        rows = project_candidate(self.model(), self.calibration_candidate())
        first = render_scenarios_csv(rows)
        second = render_scenarios_csv(rows)
        self.assertEqual(first, second)
        self.assertIn(CAVEAT, first)
        self.assertIn("4060 Ti calibration,C1", first)


if __name__ == "__main__":
    unittest.main()
