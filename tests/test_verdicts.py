import unittest

from evals.verdicts import (
    compare_setups,
    detect_resident_setup,
    rate_interval,
    wilson_interval,
)


class WilsonIntervalTests(unittest.TestCase):
    def test_known_five_of_ten_value(self):
        low, high = wilson_interval(5, 10)
        self.assertAlmostEqual(low, 0.2365930905, places=9)
        self.assertAlmostEqual(high, 0.7634069095, places=9)


class RateIntervalTests(unittest.TestCase):
    def test_one_attempt_rate_uses_wilson_over_tasks(self):
        interval = rate_interval([
            {"task": "one", "passes": 1, "attempts": 1},
            {"task": "two", "passes": 0, "attempts": 1},
        ])

        self.assertEqual(interval["method"], "wilson-95")
        self.assertAlmostEqual(interval["low"], 0.094531205734, places=9)
        self.assertAlmostEqual(interval["high"], 0.905468794266, places=9)

    def test_multi_attempt_rate_resamples_whole_tasks(self):
        interval = rate_interval([
            {"task": "one", "passes": 0, "attempts": 3},
            {"task": "two", "passes": 3, "attempts": 3},
        ])

        self.assertEqual(interval["method"], "task-bootstrap-percentile-95")
        self.assertEqual(interval["low"], 0.0)
        self.assertEqual(interval["high"], 1.0)


class VerdictTests(unittest.TestCase):
    def test_one_attempt_pairs_use_a_wilson_based_difference_interval(self):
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
        self.assertAlmostEqual(verdict["interval"]["low"], 0.069985198855, places=12)
        self.assertAlmostEqual(verdict["interval"]["high"], 1.0, places=12)
        self.assertEqual(verdict["interval"]["method"], "newcombe-wilson-paired-difference-95")
        self.assertIsNone(verdict["speed_ratio"])
        self.assertEqual(verdict["evidence"], "derived")
        self.assertEqual(verdict, compare_setups(left, right))

    def test_wilson_paired_interval_changes_with_task_pairing(self):
        left = [
            {"task": str(index), "passes": int(index < 5), "attempts": 1}
            for index in range(10)
        ]
        concordant = [dict(row) for row in left]
        discordant = [
            {"task": str(index), "passes": int(index >= 5), "attempts": 1}
            for index in range(10)
        ]

        concordant_interval = compare_setups(left, concordant)["interval"]
        discordant_interval = compare_setups(left, discordant)["interval"]

        self.assertNotEqual(concordant_interval, discordant_interval)
        self.assertEqual(concordant_interval["low"], 0.0)
        self.assertEqual(concordant_interval["high"], 0.0)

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

    def test_speed_gap_reports_median_difference_and_deterministic_bootstrap(self):
        left = [
            {"task": str(index), "passes": 1, "attempts": 1, "mean_seconds": 10.0}
            for index in range(5)
        ]
        right = [
            {"task": str(index), "passes": 1, "attempts": 1, "mean_seconds": seconds}
            for index, seconds in enumerate((11.0, 11.0, 13.0, 13.0, 13.0))
        ]

        verdict = compare_setups(left, right)

        self.assertEqual(verdict["speed_gap_seconds"], {
            "estimate": 3.0,
            "low": 1.0,
            "high": 3.0,
            "method": "paired-task-bootstrap-median-percentile-95",
            "shared_passed_tasks": 5,
            "unknown_reason": None,
        })
        self.assertEqual(verdict, compare_setups(left, right))

    def test_speed_gap_marks_fewer_than_five_shared_passed_tasks_too_few(self):
        left = [
            {"task": str(index), "passes": 1, "attempts": 1, "mean_seconds": 10.0}
            for index in range(4)
        ]
        right = [
            {"task": str(index), "passes": 1, "attempts": 1, "mean_seconds": 5.0}
            for index in range(4)
        ]

        gap = compare_setups(left, right)["speed_gap_seconds"]

        self.assertIsNone(gap["estimate"])
        self.assertIsNone(gap["low"])
        self.assertIsNone(gap["high"])
        self.assertEqual(gap["shared_passed_tasks"], 4)
        self.assertEqual(gap["unknown_reason"], "fewer than five shared passed tasks")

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
            {"task": "one", "passes": 0, "attempts": 3},
            {"task": "two", "passes": 3, "attempts": 3},
        ]
        right = [
            {"task": "one", "passes": 3, "attempts": 3},
            {"task": "two", "passes": 3, "attempts": 3},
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
            return {"model_alias": "Inkling-64K", "n_ctx": 65536}

        result = detect_resident_setup(
            "http://127.0.0.1:8080/v1",
            [
                {"setup": {"id": "known", "context": 65536}, "server": {"launch": {"alias": "Inkling-64K", "n_ctx": 65536}}},
                {"setup": {"id": "other", "context": 65536}, "server": {"launch": {"alias": "Other", "n_ctx": 65536}}},
            ],
            get_json=fake_get,
        )

        self.assertEqual(requested, ["http://127.0.0.1:8080/props"])
        self.assertEqual(result, {"status": "recognised", "alias": "Inkling-64K", "setup_id": "known"})

    def test_selects_the_requested_model_when_detecting_a_resident_setup(self):
        requested = []

        def fake_get(url):
            requested.append(url)
            return {"model_alias": "Inkling-64K", "n_ctx": 65536}

        detect_resident_setup(
            "http://127.0.0.1:8080/v1",
            [
                {"setup": {"id": "known", "context": 65536}, "server": {"launch": {"alias": "Inkling-64K", "n_ctx": 65536}}},
            ],
            model="org/example:model",
            get_json=fake_get,
        )

        self.assertEqual(
            requested,
            ["http://127.0.0.1:8080/props?model=org%2Fexample%3Amodel"],
        )

    def test_multiple_records_for_one_setup_still_match_one_setup_id(self):
        result = detect_resident_setup(
            "http://127.0.0.1:8080/v1",
            [
                {"setup": {"id": "known", "context": 65536}, "server": {"launch": {"alias": "Inkling-64K", "n_ctx": 65536}}},
                {"setup": {"id": "known", "context": 65536}, "server": {"launch": {"alias": "Inkling-64K", "n_ctx": 65536}}},
            ],
            get_json=lambda _url: {"model_alias": "Inkling-64K", "n_ctx": 65536},
        )

        self.assertEqual(result["status"], "recognised")
        self.assertEqual(result["setup_id"], "known")

    def test_props_slot_count_disambiguates_same_alias_and_context(self):
        result = detect_resident_setup(
            "http://127.0.0.1:8080/v1",
            [
                {
                    "setup": {"id": "one-slot", "context": 65536},
                    "server": {"launch": {"alias": "same", "n_ctx": 65536, "slots": 1}},
                },
                {
                    "setup": {"id": "two-slots", "context": 65536},
                    "server": {"launch": {"alias": "same", "n_ctx": 65536, "slots": 2}},
                },
            ],
            get_json=lambda _url: {
                "model_alias": "same",
                "default_generation_settings": {"n_ctx": 65536},
                "total_slots": 2,
            },
        )

        self.assertEqual(result["setup_id"], "two-slots")

    def test_missing_props_context_is_unrecognised(self):
        result = detect_resident_setup(
            "http://127.0.0.1:8080/v1",
            [{
                "setup": {"id": "known", "context": 65536},
                "server": {"launch": {"alias": "Inkling-64K", "n_ctx": 65536}},
            }],
            get_json=lambda _url: {"model_alias": "Inkling-64K"},
        )

        self.assertEqual(result, {
            "status": "unrecognised setup",
            "alias": "Inkling-64K",
            "setup_id": None,
        })

    def test_props_context_disambiguates_an_alias_with_multiple_setups(self):
        result = detect_resident_setup(
            "http://127.0.0.1:8080/v1",
            [
                {"setup": {"id": "thirty-two", "context": 32768}, "server": {"launch": {"alias": "same", "n_ctx": 32768}}},
                {"setup": {"id": "sixty-four", "context": 65536}, "server": {"launch": {"alias": "same", "n_ctx": 65536}}},
            ],
            get_json=lambda _url: {"model_alias": "same", "default_generation_settings": {"n_ctx": 65536}},
        )

        self.assertEqual(result, {
            "status": "recognised",
            "alias": "same",
            "setup_id": "sixty-four",
        })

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
