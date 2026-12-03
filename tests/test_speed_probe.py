import unittest

from bench.speed_probe import (
    build_probe_prompt,
    direct_speed_plan,
    parser,
    portable_base_url,
    summarize_speed_runs,
)


class SpeedProbePlanTests(unittest.TestCase):
    def test_records_nonzero_server_reasoning_budget_as_provenance(self):
        args = parser().parse_args(["--server-reasoning-budget", "-1"])

        self.assertEqual(args.server_reasoning_budget, -1)

    def test_redacts_non_loopback_result_endpoint(self):
        self.assertEqual(
            portable_base_url("http://100.117.61.118:8080/v1"),
            "http://<endpoint-host>:8080/v1",
        )
        self.assertEqual(portable_base_url("http://127.0.0.1:8080/v1"),
                         "http://127.0.0.1:8080/v1")

    def test_builds_repeatable_prompt_at_requested_word_target(self):
        first = build_probe_prompt(1000, "run-a")
        second = build_probe_prompt(1000, "run-a")

        self.assertEqual(first, second)
        self.assertTrue(first.startswith("run-a "))
        self.assertIn("answer briefly", first.lower())
        self.assertGreaterEqual(len(first.split()), 1000)

    def test_direct_plan_pairs_cold_then_warm_for_each_size_and_repetition(self):
        seen = []

        def operation(prompt, cache_prompt):
            seen.append((prompt, cache_prompt))
            return {
                "payload": {"usage": {"prompt_tokens": 10, "completion_tokens": 1},
                            "timings": {"cache_n": 0 if not cache_prompt else 10,
                                        "prompt_n": 10 if not cache_prompt else 0,
                                        "prompt_per_second": 10 if not cache_prompt else 0,
                                        "predicted_n": 1,
                                        "predicted_per_second": 2}},
                "wall_seconds": 0.5,
                "ttft_seconds": 0.25,
            }

        runs = direct_speed_plan(operation, [1000, 5000], 2, nonce="stable")

        self.assertEqual([run["prompt_target_tokens"] for run in runs], [1000] * 4 + [5000] * 4)
        self.assertEqual(
            [run["configuration"] for run in runs],
            ["direct_cold", "direct_warm"] * 4,
        )
        self.assertEqual([cache for _, cache in seen], [False, True] * 4)
        self.assertTrue(all(run["status"] == "ok" for run in runs))

    def test_preserves_completed_runs_when_a_later_request_fails(self):
        completed = []
        attempts = 0

        def operation(_prompt, _cache_prompt):
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                raise RuntimeError("warm request failed")
            return {
                "payload": {
                    "usage": {"prompt_tokens": 10, "completion_tokens": 1},
                    "timings": {
                        "cache_n": 0,
                        "prompt_n": 10,
                        "prompt_per_second": 10,
                        "predicted_n": 1,
                        "predicted_per_second": 2,
                    },
                },
                "wall_seconds": 0.5,
                "ttft_seconds": 0.25,
            }

        with self.assertRaisesRegex(RuntimeError, "warm request failed"):
            direct_speed_plan(operation, [1000], 1, nonce="stable", completed=completed)

        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0]["configuration"], "direct_cold")

    def test_derives_ttft_from_server_timings_when_stream_has_no_visible_text(self):
        from bench.metrics import extract_metrics

        metrics = extract_metrics({
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            "timings": {
                "cache_n": 0,
                "prompt_n": 10,
                "prompt_ms": 250.0,
                "prompt_per_second": 40.0,
                "predicted_n": 2,
                "predicted_ms": 100.0,
                "predicted_per_token_ms": 50.0,
                "predicted_per_second": 20.0,
            },
        }, wall_seconds=0.4, ttft_seconds=None)

        self.assertEqual(metrics["time_to_first_token_seconds"], 0.3)

    def test_summary_separates_prompt_sizes_and_configurations(self):
        runs = [
            {"prompt_target_tokens": 1000, "configuration": "direct_cold", "status": "ok",
             "metrics": {"wall_seconds": 4, "prefill_tokens_per_second": 2}},
            {"prompt_target_tokens": 1000, "configuration": "direct_cold", "status": "ok",
             "metrics": {"wall_seconds": 2, "prefill_tokens_per_second": 6}},
            {"prompt_target_tokens": 5000, "configuration": "direct_cold", "status": "ok",
             "metrics": {"wall_seconds": 10, "prefill_tokens_per_second": 1}},
        ]

        self.assertEqual(
            summarize_speed_runs(runs),
            {
                "1000": {"direct_cold": {"wall_seconds": 3.0,
                                             "prefill_tokens_per_second": 4.0}},
                "5000": {"direct_cold": {"wall_seconds": 10,
                                             "prefill_tokens_per_second": 1}},
            },
        )


if __name__ == "__main__":
    unittest.main()
