import unittest

from bench.remote_metrics import (
    aggregate_decode,
    build_batched_bench_argv,
    coding_generations,
    expanded_fit_rows,
    fit_verdict,
    mac_64gb_annotation,
    quality_gate,
    residency_verdict,
    same_context_c1_rate,
    valid_warm_rate,
)


class RemoteMetricsTests(unittest.TestCase):
    def test_aggregate_decode_uses_union_of_exact_request_intervals(self):
        records = [
            {
                "started_at": "2026-12-06T00:00:00+00:00",
                "payload": {"timings": {"prompt_ms": 1000, "predicted_ms": 5000, "predicted_n": 100}},
            },
            {
                "started_at": "2026-12-06T00:00:02+00:00",
                "payload": {"timings": {"prompt_ms": 1000, "predicted_ms": 5000, "predicted_n": 50}},
            },
        ]

        aggregate = aggregate_decode(records, slots=2)

        self.assertAlmostEqual(aggregate["decode_seconds"], 7.0)
        self.assertEqual(aggregate["generated_tokens"], 150)
        self.assertAlmostEqual(aggregate["tokens_per_second"], 150 / 7)

    def test_rejects_queueing_that_would_overstate_decode_union(self):
        records = [
            {
                "started_at": "2026-12-06T00:00:00+00:00",
                "payload": {"timings": {"prompt_ms": 1000, "predicted_ms": 5000, "predicted_n": 100}},
            },
            {
                "started_at": "2026-12-06T00:00:00+00:00",
                "payload": {"timings": {"prompt_ms": 1000, "predicted_ms": 5000, "predicted_n": 100}},
            },
        ]

        with self.assertRaisesRegex(ValueError, "slot wait"):
            aggregate_decode(records, slots=1)

    def test_rejects_missing_timestamps_instead_of_substituting_whole_wall(self):
        with self.assertRaisesRegex(ValueError, "started_at"):
            aggregate_decode([{"payload": {"timings": {"predicted_n": 2, "predicted_ms": 100}}}], slots=1)

    def test_quality_gate_requires_same_context_and_refuses_bad_pass_rate(self):
        baseline = {
            "settings": {"context_window": 65536},
            "server": {"n_ctx": 65536},
            "overall": {"passes": 23, "attempts": 24},
        }
        passing = {
            "settings": {"context_window": 65536, "concurrency": 2},
            "server": {"n_ctx": 65536},
            "overall": {"passes": 22, "attempts": 24},
            "concurrency": {"accepted_tasks_per_hour": 33.17},
        }
        poor = dict(passing, overall={"passes": 16, "attempts": 24})
        wrong_context = dict(passing, server={"n_ctx": 32768})

        qualified = quality_gate(baseline, passing)
        self.assertTrue(qualified["quality_qualified"])
        self.assertEqual(qualified["raw_tasks_per_hour"], 33.17)
        self.assertFalse(quality_gate(baseline, poor)["quality_qualified"])
        with self.assertRaisesRegex(ValueError, "context"):
            quality_gate(baseline, wrong_context)

    def test_fit_fails_sustained_mac_decode_pageins_but_not_initial_load_alone(self):
        common = {
            "load": {"pageins_delta": 100, "duration_seconds": 20, "swap_used_bytes_delta": 0},
            "memory": {"pressure": "normal", "process_physical_footprint_bytes": 20_000_000_000},
            "warm_reference_tokens_per_second": 40,
        }
        passing = dict(common, sustained={
            "pageins_delta": 0, "pageouts_delta": 0, "swap_used_bytes_delta": 0,
            "compressor_pages_delta": 0, "iostat_read_mb_per_second": 0.1,
            "major_faults_delta": None, "warm_tokens_per_second": 35,
        })
        paged = dict(common, sustained=dict(passing["sustained"], pageins_delta=3, iostat_read_mb_per_second=8.5))
        self.assertTrue(fit_verdict(passing, platform="mac")["passed"])
        verdict = fit_verdict(paged, platform="mac")
        self.assertFalse(verdict["passed"])
        self.assertIn("sustained page-ins", " ".join(verdict["reasons"]))

    def test_fit_requires_flat_linux_major_faults_and_85_percent_warm_rate(self):
        passing = {
            "load": {"major_faults_delta": 20},
            "sustained": {"major_faults_delta": 0, "warm_tokens_per_second": 34},
            "warm_reference_tokens_per_second": 40,
            "memory": {"vram_free_mib": 320},
        }
        slow = dict(passing, sustained=dict(passing["sustained"], warm_tokens_per_second=33.9))
        faulty = dict(passing, sustained=dict(passing["sustained"], major_faults_delta=7))
        noise = dict(passing, sustained=dict(passing["sustained"], major_faults_delta=1))

        self.assertTrue(fit_verdict(passing, platform="linux")["passed"])
        self.assertTrue(fit_verdict(noise, platform="linux")["passed"])
        self.assertFalse(fit_verdict(slow, platform="linux")["passed"])
        self.assertFalse(fit_verdict(faulty, platform="linux")["passed"])

    def test_coding_generations_follow_passing_fit_rows(self):
        matrix = {"rows": [
            {"row": {"id": "1x32k", "context_tokens": 32768, "slots": 1}, "verdict": {"passed": True}},
            {"row": {"id": "1x64k", "context_tokens": 65536, "slots": 1}, "verdict": {"passed": True}},
            {"row": {"id": "2x64k", "context_tokens": 65536, "slots": 2}, "verdict": {"passed": True}},
            {"row": {"id": "4x32k", "context_tokens": 32768, "slots": 4}, "verdict": {"passed": True}},
            {"row": {"id": "4x64k", "context_tokens": 65536, "slots": 4}, "verdict": {"passed": False}},
        ]}

        generations = coding_generations(matrix, [1, 2, 4])

        self.assertEqual(generations, [
            {"concurrency": 1, "context_tokens": 65536, "server_ctx_size": 65536, "fit_id": "1x64k"},
            {"concurrency": 2, "context_tokens": 65536, "server_ctx_size": 131072, "fit_id": "2x64k"},
            {"concurrency": 1, "context_tokens": 32768, "server_ctx_size": 32768, "fit_id": "1x32k"},
            {"concurrency": 4, "context_tokens": 32768, "server_ctx_size": 131072, "fit_id": "4x32k"},
        ])

    def test_fit_matrix_adds_the_same_context_c1_32k_denominator(self):
        rows = expanded_fit_rows([
            {"id": "1x64k", "slots": 1, "context_tokens": 65536},
            {"id": "2x64k", "slots": 2, "context_tokens": 65536},
            {"id": "4x32k", "slots": 4, "context_tokens": 32768},
            {"id": "4x64k", "slots": 4, "context_tokens": 65536},
        ])

        self.assertEqual([row["id"] for row in rows], ["1x32k", "1x64k", "2x64k", "4x32k", "4x64k"])
        self.assertEqual(rows[0]["server_ctx_size"], 32768)
        self.assertEqual(rows[2]["server_ctx_size"], 131072)
        self.assertEqual(rows[4]["server_ctx_size"], 262144)

    def test_residency_matrix_preserves_the_exact_m6_order(self):
        rows = expanded_fit_rows([
            {"id": "1x32k", "slots": 1, "context_tokens": 32768},
            {"id": "1x64k", "slots": 1, "context_tokens": 65536},
            {"id": "2x32k", "slots": 2, "context_tokens": 32768},
            {"id": "2x64k", "slots": 2, "context_tokens": 65536},
        ])

        self.assertEqual([row["id"] for row in rows], ["1x32k", "1x64k", "2x32k", "2x64k"])
        self.assertEqual([row["server_ctx_size"] for row in rows], [32768, 65536, 65536, 131072])

    def test_residency_gate_checks_only_the_three_warm_repeats(self):
        requests = [
            {"phase": "cold", "paging": {"pageins_delta": 9000}},
            {"phase": "warm", "metrics": {"generation_tokens_per_second": 10, "cached_tokens": 5000}},
            {"phase": "warm_repeat_1", "metrics": {"generation_tokens_per_second": 10, "cached_tokens": 5000},
             "paging": {"pageins_delta": 900, "swap_used_bytes_delta": 0, "pressure_level": "warn",
                        "process_footprint_bytes_delta": 1000,
                        "start": {"process_physical_footprint_bytes": 9 * 1024 ** 3},
                        "end": {"process_physical_footprint_bytes": 9 * 1024 ** 3}}},
            {"phase": "warm_repeat_2", "metrics": {"generation_tokens_per_second": 11, "cached_tokens": 5000},
             "paging": {"pageins_delta": 800, "swap_used_bytes_delta": 0, "pressure_level": "normal",
                        "process_footprint_bytes_delta": 500,
                        "start": {"process_physical_footprint_bytes": 9 * 1024 ** 3},
                        "end": {"process_physical_footprint_bytes": 9 * 1024 ** 3 + 500}}},
            {"phase": "warm_repeat_3", "metrics": {"generation_tokens_per_second": 12, "cached_tokens": 5000},
             "paging": {"pageins_delta": 200, "swap_used_bytes_delta": 0, "pressure_level": "normal",
                        "process_footprint_bytes_delta": -400,
                        "start": {"process_physical_footprint_bytes": 9 * 1024 ** 3 + 500},
                        "end": {"process_physical_footprint_bytes": 9 * 1024 ** 3 + 100}}},
        ]

        passing = residency_verdict(requests, warm_reference_tokens_per_second=10)

        self.assertTrue(passing["passed"])
        self.assertEqual(passing["warm_repeat_pageins_delta"], 1900)
        failing = residency_verdict(
            [*requests[:4], dict(requests[4], paging=dict(requests[4]["paging"], pageins_delta=900))],
            warm_reference_tokens_per_second=20,
        )
        self.assertFalse(failing["passed"])
        self.assertIn("warm page-ins rose", " ".join(failing["reasons"]))
        self.assertIn("below 85%", " ".join(failing["reasons"]))

    def test_residency_gate_rejects_swap_pressure_and_footprint_drift(self):
        requests = [
            {"phase": "warm", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000}},
            {"phase": "warm_repeat_1", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
             "paging": {"pageins_delta": 100, "swap_used_bytes_delta": 1, "pressure_level": "critical",
                        "start": {"process_physical_footprint_bytes": 6 * 1024 ** 3},
                        "end": {"process_physical_footprint_bytes": 8 * 1024 ** 3}}},
            {"phase": "warm_repeat_2", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
             "paging": {"pageins_delta": 100, "swap_used_bytes_delta": 0, "pressure_level": "critical",
                        "start": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
                        "end": {"process_physical_footprint_bytes": 9 * 1024 ** 3 + 1}}},
            {"phase": "warm_repeat_3", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
             "paging": {"pageins_delta": 100, "swap_used_bytes_delta": 0, "pressure_level": "critical",
                        "start": {"process_physical_footprint_bytes": 9 * 1024 ** 3 + 1},
                        "end": {"process_physical_footprint_bytes": 9 * 1024 ** 3}}},
        ]

        verdict = residency_verdict(requests, warm_reference_tokens_per_second=20)

        self.assertFalse(verdict["passed"])
        reasons = " ".join(verdict["reasons"])
        self.assertIn("swap grew", reasons)
        self.assertIn("critical", reasons)
        self.assertIn("footprint drifted", reasons)

    def test_residency_gate_includes_first_repeat_start_in_footprint_span(self):
        footprint = 8 * 1024 ** 3
        paging = {
            "pageins_delta": 1,
            "swap_used_bytes_delta": 0,
            "pressure_level": "normal",
            "start": {"process_physical_footprint_bytes": footprint},
            "end": {"process_physical_footprint_bytes": footprint},
        }
        requests = [
            {"phase": "warm", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000}},
            {"phase": "warm_repeat_1", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
             "paging": dict(paging, start={"process_physical_footprint_bytes": 6 * 1024 ** 3})},
            {"phase": "warm_repeat_2", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
             "paging": dict(paging)},
            {"phase": "warm_repeat_3", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
             "paging": dict(paging)},
        ]

        verdict = residency_verdict(requests, warm_reference_tokens_per_second=20)

        self.assertFalse(verdict["passed"])
        self.assertIn("footprint drifted", " ".join(verdict["reasons"]))

    def test_residency_gate_rejects_invalid_reference_nonpositive_rate_and_cache_miss(self):
        common_paging = {
            "pageins_delta": 1,
            "swap_used_bytes_delta": 0,
            "pressure_level": "normal",
            "start": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
            "end": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
        }
        requests = [
            {"phase": "warm", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000}},
            {"phase": "warm_repeat_1", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
             "paging": dict(common_paging)},
            {"phase": "warm_repeat_2", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
             "paging": dict(common_paging)},
            {"phase": "warm_repeat_3", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 0},
             "paging": dict(common_paging)},
        ]

        invalid_reference = residency_verdict(requests, warm_reference_tokens_per_second=0)
        invalid_negative_reference = residency_verdict(requests, warm_reference_tokens_per_second=-1)
        invalid_rate = residency_verdict(
            [*requests[:2], dict(requests[2], metrics={"generation_tokens_per_second": -1, "cached_tokens": 5000}), requests[3]],
            warm_reference_tokens_per_second=20,
        )
        invalid_zero_rate = residency_verdict(
            [*requests[:2], dict(requests[2], metrics={"generation_tokens_per_second": 0, "cached_tokens": 5000}), requests[3]],
            warm_reference_tokens_per_second=20,
        )

        self.assertIn("reference is missing", " ".join(invalid_reference["reasons"]))
        self.assertIn("reference is missing", " ".join(invalid_negative_reference["reasons"]))
        self.assertIn("warm cache was not reused", " ".join(invalid_reference["reasons"]))
        self.assertIn("warm decode rate is invalid", " ".join(invalid_rate["reasons"]))
        self.assertIn("warm decode rate is invalid", " ".join(invalid_zero_rate["reasons"]))

    def test_warm_reference_rejects_cache_miss_samples(self):
        document = {"medians": {}, "runs": [{
            "configuration": "direct_warm",
            "prompt_target_tokens": 5000,
            "status": "warm_cache_miss",
            "metrics": {"generation_tokens_per_second": 99},
        }]}
        self.assertIsNone(valid_warm_rate(document, 5000))
        document["runs"][0]["status"] = "ok"
        self.assertEqual(valid_warm_rate(document, 5000), 99)

    def test_selects_same_context_c1_rate_instead_of_self_comparison(self):
        matrix = {"rows": [
            {"row": {"id": "1x32k", "slots": 1, "context_tokens": 32768}, "warm_rate": 30, "verdict": {"passed": False}},
            {"row": {"id": "1x64k", "slots": 1, "context_tokens": 65536}, "warm_rate": 40, "verdict": {"passed": True}},
        ]}

        self.assertEqual(same_context_c1_rate(matrix, 65536), 40)
        self.assertIsNone(same_context_c1_rate(matrix, 32768))
        self.assertIsNone(same_context_c1_rate(matrix, 16384))

    def test_128gb_mac_rows_are_marked_against_a_64gb_budget(self):
        inside = mac_64gb_annotation(131072, {"process_physical_footprint_bytes": 60 * 1024 ** 3})
        outside = mac_64gb_annotation(131072, {"process_physical_footprint_bytes": 65 * 1024 ** 3})
        small = mac_64gb_annotation(24576, {"process_physical_footprint_bytes": 15 * 1024 ** 3})

        self.assertTrue(inside["applicable"])
        self.assertTrue(inside["fits"])
        self.assertFalse(outside["fits"])
        self.assertFalse(small["applicable"])
        self.assertIsNone(small["fits"])

    def test_batched_bench_command_freezes_prompt_generation_and_parallel_rows(self):
        argv = build_batched_bench_argv(
            binary="llama-batched-bench",
            model="Qwen4.gguf",
            prompt_tokens=8192,
            generated_tokens=256,
            parallel=(1, 2, 4),
            context_tokens=65536,
            batch_size=2048,
            ubatch_size=512,
        )

        self.assertIn("-npp", argv)
        self.assertEqual(argv[argv.index("-npp") + 1], "8192")
        self.assertEqual(argv[argv.index("-ntg") + 1], "256")
        self.assertEqual(argv[argv.index("-npl") + 1], "1,2,4")
        self.assertEqual(argv[-1], "jsonl")


if __name__ == "__main__":
    unittest.main()
