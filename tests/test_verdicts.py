import unittest

from evals.verdicts import compare_setups, detect_resident_setup, wilson_interval


class WilsonIntervalTests(unittest.TestCase):
    def test_known_five_of_ten_value(self):
        low, high = wilson_interval(5, 10)
        self.assertAlmostEqual(low, 0.2365930905, places=9)
        self.assertAlmostEqual(high, 0.7634069095, places=9)


class VerdictTests(unittest.TestCase):
    def test_paired_clear_difference_is_distinguishable_and_deterministic(self):
        left = [
            {"task": "one", "passes": 0, "attempts": 1, "mean_seconds": 10.0},
            {"task": "two", "passes": 0, "attempts": 1, "mean_seconds": 12.0},
        ]
        right = [
            {"task": "two", "passes": 1, "attempts": 1, "mean_seconds": 6.0},
            {"task": "one", "passes": 1, "attempts": 1, "mean_seconds": 5.0},
        ]

        verdict = compare_setups(left, right)

        self.assertTrue(verdict["distinguishable"])
        self.assertEqual(verdict["direction"], "b_better")
        self.assertEqual(verdict["interval"], {
            "low": 1.0,
            "high": 1.0,
            "method": "paired-task-bootstrap-percentile-95",
        })
        self.assertIsNone(verdict["speed_ratio"])
        self.assertEqual(verdict["evidence"], "derived")
        self.assertEqual(verdict, compare_setups(left, right))

    def test_speed_ratio_uses_only_five_or_more_shared_passed_tasks(self):
        left = [
            {"task": str(index), "passes": 1, "attempts": 1, "mean_seconds": 10.0}
            for index in range(5)
        ]
        right = [
            {"task": str(index), "passes": 1, "attempts": 1, "mean_seconds": 5.0}
            for index in range(5)
        ]

        verdict = compare_setups(left, right)

        self.assertEqual(verdict["speed_ratio"], 0.5)

    def test_speed_ratio_excludes_missing_or_non_positive_times(self):
        left = [
            {"task": str(index), "passes": 1, "attempts": 1, "mean_seconds": 10.0}
            for index in range(6)
        ]
        right = [
            {"task": str(index), "passes": 1, "attempts": 1, "mean_seconds": 5.0}
            for index in range(6)
        ]
        right[0]["mean_seconds"] = None
        right[1]["mean_seconds"] = -1.0

        verdict = compare_setups(left, right)

        self.assertIsNone(verdict["speed_ratio"])
        self.assertEqual(verdict["speed_unknown_reason"], "fewer than five shared passed tasks")

    def test_interval_touching_zero_is_not_distinguishable(self):
        left = [
            {"task": "one", "passes": 0, "attempts": 1},
            {"task": "two", "passes": 1, "attempts": 1},
        ]
        right = [
            {"task": "one", "passes": 1, "attempts": 1},
            {"task": "two", "passes": 1, "attempts": 1},
        ]

        verdict = compare_setups(left, right)

        self.assertFalse(verdict["distinguishable"])
        self.assertEqual(verdict["direction"], "indistinguishable")
        self.assertEqual(verdict["interval"]["low"], 0.0)
        self.assertEqual(verdict["speed_ratio"], None)
        self.assertEqual(verdict["speed_unknown_reason"], "fewer than five shared passed tasks")

    def test_rejects_unmatched_task_sets(self):
        with self.assertRaisesRegex(ValueError, "shared task set"):
            compare_setups(
                [{"task": "one", "passes": 1, "attempts": 1}],
                [{"task": "two", "passes": 1, "attempts": 1}],
            )

    def test_n_to_separate_is_explicitly_inferred(self):
        left = [{"task": str(index), "passes": 6, "attempts": 10} for index in range(10)]
        right = [{"task": str(index), "passes": 7, "attempts": 10} for index in range(10)]

        estimate = compare_setups(left, right)["n_to_separate"]

        self.assertEqual(estimate["value"], 358)
        self.assertEqual(estimate["evidence"], "inferred")
        self.assertIn("assumes", estimate["unknown_reason"])


class ResidentSetupTests(unittest.TestCase):
    def test_fake_server_alias_matches_a_known_setup(self):
        requested = []

        def fake_get(url):
            requested.append(url)
            return {"model_alias": "Inkling-64K"}

        result = detect_resident_setup(
            "http://127.0.0.1:8080/v1",
            [
                {"setup": {"id": "known"}, "server": {"launch": {"alias": "Inkling-64K"}}},
                {"setup": {"id": "other"}, "server": {"launch": {"alias": "Other"}}},
            ],
            get_json=fake_get,
        )

        self.assertEqual(requested, ["http://127.0.0.1:8080/props"])
        self.assertEqual(result, {"status": "recognised", "alias": "Inkling-64K", "setup_id": "known"})

    def test_multiple_records_for_one_setup_still_match_one_setup_id(self):
        result = detect_resident_setup(
            "http://127.0.0.1:8080/v1",
            [
                {"setup": {"id": "known"}, "server": {"launch": {"alias": "Inkling-64K"}}},
                {"setup": {"id": "known"}, "server": {"launch": {"alias": "Inkling-64K"}}},
            ],
            get_json=lambda _url: {"model_alias": "Inkling-64K"},
        )

        self.assertEqual(result["status"], "recognised")
        self.assertEqual(result["setup_id"], "known")

    def test_unknown_alias_is_reported_without_guessing(self):
        result = detect_resident_setup(
            "http://127.0.0.1:8080/v1",
            [{"setup": {"id": "known"}, "server": {"launch": {"alias": "Inkling-64K"}}}],
            get_json=lambda _url: {"model_alias": "new-alias"},
        )
        self.assertEqual(result, {
            "status": "unrecognised setup",
            "alias": "new-alias",
            "setup_id": None,
        })


if __name__ == "__main__":
    unittest.main()
