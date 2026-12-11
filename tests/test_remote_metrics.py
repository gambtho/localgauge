import unittest

from bench.remote_metrics import (
    aggregate_decode,
    build_batched_bench_argv,
    coding_generations,
    coding_smoke_qualifies,
    expanded_fit_rows,
    fit_verdict,
    mac_64gb_annotation,
    quality_gate,
    residency_coding_generations,
    residency_verdict,
    same_context_c1_rate,
    valid_warm_rate,
)


def idle_windows(*, duration=10.0, pageins=1000, pageouts=0, swap=0):
    return [
        {
            "phase": f"idle_baseline_{index}",
            "paging": {
                "target_duration_seconds": duration,
                "duration_seconds": duration,
                "pageins_delta": pageins,
                "pageouts_delta": pageouts,
                "swap_used_bytes_delta": swap,
            },
        }
        for index in range(1, 4)
    ]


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

    def test_residency_coding_selects_one_omlx_c1_shape_without_c2(self):
        matrix = {"rows": [
            {"row": {"id": "1x32k", "context_tokens": 32768, "slots": 1},
             "warm_rate": 26.56, "verdict": {"passed": True}},
            {"row": {"id": "1x64k", "context_tokens": 65536, "slots": 1},
             "effective_context_tokens": 40960, "warm_rate": 27.31,
             "verdict": {"passed": True}},
        ]}

        self.assertEqual(residency_coding_generations(matrix), [{
            "concurrency": 1,
            "context_tokens": 40960,
            "server_ctx_size": 40960,
            "fit_id": "1x64k",
        }])

    def test_coding_smoke_requires_four_of_eight_passes(self):
        self.assertFalse(coding_smoke_qualifies({"overall": {"passes": 3, "attempts": 8}}))
        self.assertTrue(coding_smoke_qualifies({"overall": {"passes": 4, "attempts": 8}}))
        self.assertFalse(coding_smoke_qualifies({"overall": {"passes": 4, "attempts": 7}}))

    def test_residency_coding_selects_best_c1_and_matching_passing_c2(self):
        matrix = {"rows": [
            {"row": {"id": "1x32k", "context_tokens": 32768, "slots": 1}, "warm_rate": 24, "verdict": {"passed": True}},
            {"row": {"id": "1x64k", "context_tokens": 65536, "slots": 1}, "effective_context_tokens": 40960,
             "warm_rate": 25, "verdict": {"passed": True}},
            {"row": {"id": "2x32k", "context_tokens": 32768, "slots": 2}, "effective_context_tokens": 32768,
             "warm_rate": 22, "verdict": {"passed": True}},
            {"row": {"id": "2x64k", "context_tokens": 65536, "slots": 2}, "effective_context_tokens": 40960,
             "warm_rate": 26, "verdict": {"passed": True}},
        ]}

        self.assertEqual(residency_coding_generations(matrix), [
            {"concurrency": 1, "context_tokens": 40960, "server_ctx_size": 40960, "fit_id": "1x64k"},
            {"concurrency": 2, "context_tokens": 40960, "server_ctx_size": 81920, "fit_id": "2x64k"},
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

    def test_omlx_c1_matrix_preserves_requested_context_shapes(self):
        rows = expanded_fit_rows([
            {"id": "1x32k", "slots": 1, "context_tokens": 32768},
            {"id": "1x64k", "slots": 1, "context_tokens": 65536},
        ])

        self.assertEqual([row["id"] for row in rows], ["1x32k", "1x64k"])
        self.assertEqual([row["server_ctx_size"] for row in rows], [32768, 65536])

    def test_residency_matrix_preserves_the_exact_m6_order(self):
        rows = expanded_fit_rows([
            {"id": "1x32k", "slots": 1, "context_tokens": 32768},
            {"id": "1x64k", "slots": 1, "context_tokens": 65536},
            {"id": "2x32k", "slots": 2, "context_tokens": 32768},
            {"id": "2x64k", "slots": 2, "context_tokens": 65536},
        ])

        self.assertEqual([row["id"] for row in rows], ["1x32k", "1x64k", "2x32k", "2x64k"])
        self.assertEqual([row["server_ctx_size"] for row in rows], [32768, 65536, 65536, 131072])

    def test_residency_gate_uses_idle_baseline_and_repeat_stability(self):
        idle = [
            {"phase": "idle_baseline_1", "paging": {"target_duration_seconds": 10, "duration_seconds": 10, "pageins_delta": 800, "pageouts_delta": 1, "swap_used_bytes_delta": 0}},
            {"phase": "idle_baseline_2", "paging": {"target_duration_seconds": 10, "duration_seconds": 10, "pageins_delta": 900, "pageouts_delta": 2, "swap_used_bytes_delta": 1}},
            {"phase": "idle_baseline_3", "paging": {"target_duration_seconds": 10, "duration_seconds": 10, "pageins_delta": 1000, "pageouts_delta": 1, "swap_used_bytes_delta": 0}},
        ]
        paging = {
            "duration_seconds": 10,
            "pageins_delta": 1200,
            "pageouts_delta": 2,
            "swap_used_bytes_delta": 1,
            "pressure_level": "normal",
            "start": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
            "end": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
        }
        requests = [
            {"phase": "warm", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000}},
            {"phase": "warm_repeat_1", "metrics": {"generation_tokens_per_second": 20.0, "cached_tokens": 5000}, "paging": dict(paging)},
            {"phase": "warm_repeat_2", "metrics": {"generation_tokens_per_second": 20.5, "cached_tokens": 5000}, "paging": dict(paging)},
            {"phase": "warm_repeat_3", "metrics": {"generation_tokens_per_second": 21.0, "cached_tokens": 5000}, "paging": dict(paging)},
        ]

        verdict = residency_verdict(requests, idle_baseline=idle)

        self.assertTrue(verdict["passed"])
        self.assertEqual(verdict["idle_pageins_max"], 1000)
        self.assertEqual(verdict["pageins_ceiling"], 1250)
        self.assertEqual(verdict["idle_pageouts_max"], 2)
        self.assertEqual(verdict["idle_swap_growth_max_bytes"], 1)
        self.assertAlmostEqual(verdict["decode_max_to_min_ratio"], 1.05)

    def test_residency_gate_uses_process_pagein_gate_when_process_fields_present(self):
        idle = idle_windows(duration=10, pageins=1000)
        paging = {
            "duration_seconds": 10,
            "pageins_delta": 9000,
            "pageouts_delta": 0,
            "swap_used_bytes_delta": 0,
            "pressure_level": "normal",
            "start": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
            "end": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
        }
        requests = [
            {"phase": "warm", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000}},
            *[
                {
                    "phase": f"warm_repeat_{index}",
                    "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
                    "paging": {
                        **paging,
                        "process_pageins_delta": 0,
                        "process_disk_read_bytes_delta": 0,
                    },
                }
                for index in range(1, 4)
            ],
        ]

        verdict = residency_verdict(requests, idle_baseline=idle)

        self.assertTrue(verdict["passed"])
        self.assertEqual(verdict["pagein_gate"], "process")
        self.assertEqual(verdict["warm_repeat_process_pageins"], [0, 0, 0])
        self.assertEqual(verdict["warm_repeat_process_disk_read_bytes"], [0, 0, 0])

    def test_residency_gate_process_pageins_over_sixteen_fails(self):
        idle = idle_windows(duration=10, pageins=1000)
        paging = {
            "duration_seconds": 10,
            "pageins_delta": 100,
            "pageouts_delta": 0,
            "swap_used_bytes_delta": 0,
            "pressure_level": "normal",
            "start": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
            "end": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
        }
        requests = [
            {"phase": "warm", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000}},
            *[
                {
                    "phase": f"warm_repeat_{index}",
                    "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
                    "paging": {
                        **paging,
                        "process_pageins_delta": 17 if index == 2 else 0,
                        "process_disk_read_bytes_delta": 0,
                    },
                }
                for index in range(1, 4)
            ],
        ]

        verdict = residency_verdict(requests, idle_baseline=idle)

        self.assertFalse(verdict["passed"])
        self.assertIn("server page-ins exceeded 16 pages in a warm repeat", verdict["reasons"])

    def test_residency_gate_process_disk_reads_over_one_mib_fails(self):
        idle = idle_windows(duration=10, pageins=1000)
        paging = {
            "duration_seconds": 10,
            "pageins_delta": 100,
            "pageouts_delta": 0,
            "swap_used_bytes_delta": 0,
            "pressure_level": "normal",
            "start": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
            "end": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
        }
        requests = [
            {"phase": "warm", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000}},
            *[
                {
                    "phase": f"warm_repeat_{index}",
                    "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
                    "paging": {
                        **paging,
                        "process_pageins_delta": 0,
                        "process_disk_read_bytes_delta": 2097152 if index == 3 else 0,
                    },
                }
                for index in range(1, 4)
            ],
        ]

        verdict = residency_verdict(requests, idle_baseline=idle)

        self.assertFalse(verdict["passed"])
        self.assertIn("server disk reads exceeded 1 MiB in a warm repeat", verdict["reasons"])

    def test_residency_gate_can_keep_the_host_gate_when_process_reads_are_not_weights(self):
        idle = idle_windows(duration=10, pageins=1000)
        paging = {
            "duration_seconds": 10, "pageins_delta": 9000, "pageouts_delta": 0, "swap_used_bytes_delta": 0,
            "pressure_level": "normal", "process_pageins_delta": 0, "process_disk_read_bytes_delta": 0,
            "start": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
            "end": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
        }
        requests = [
            {"phase": "warm", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000}},
            *[
                {"phase": f"warm_repeat_{index}", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
                 "paging": dict(paging)}
                for index in range(1, 4)
            ],
        ]

        verdict = residency_verdict(requests, idle_baseline=idle, per_process_gate=False)

        self.assertFalse(verdict["passed"])
        self.assertEqual(verdict["pagein_gate"], "host")
        self.assertIn("idle baseline ceiling", " ".join(verdict["reasons"]))

    def test_residency_gate_without_process_fields_uses_host_gate(self):
        idle = idle_windows(duration=10, pageins=1000)
        paging = {
            "duration_seconds": 10,
            "pageins_delta": 100,
            "pageouts_delta": 0,
            "swap_used_bytes_delta": 0,
            "pressure_level": "normal",
            "start": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
            "end": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
        }
        requests = [
            {"phase": "warm", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000}},
            *[
                {
                    "phase": f"warm_repeat_{index}",
                    "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
                    "paging": dict(paging),
                }
                for index in range(1, 4)
            ],
        ]

        verdict = residency_verdict(requests, idle_baseline=idle)

        self.assertTrue(verdict["passed"])
        self.assertEqual(verdict["pagein_gate"], "host")
        self.assertIsNone(verdict["warm_repeat_process_pageins"])
        self.assertIsNone(verdict["warm_repeat_process_disk_read_bytes"])

    def test_residency_gate_rejects_mismatched_measured_idle_duration(self):
        idle = idle_windows(duration=10, pageins=1000)
        idle[0]["paging"]["duration_seconds"] = 10.6
        requests = [
            {"phase": "warm", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000}},
            *[
                {
                    "phase": f"warm_repeat_{index}",
                    "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
                    "paging": {
                        "duration_seconds": 10,
                        "pageins_delta": 100,
                        "pageouts_delta": 0,
                        "swap_used_bytes_delta": 0,
                        "pressure_level": "normal",
                        "start": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
                        "end": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
                    },
                }
                for index in range(1, 4)
            ],
        ]

        verdict = residency_verdict(requests, idle_baseline=idle)

        self.assertFalse(verdict["passed"])
        self.assertIn("measured duration", " ".join(verdict["reasons"]))

    def test_residency_gate_rejects_activity_beyond_idle_baseline_and_decode_instability(self):
        idle = [
            {"phase": f"idle_baseline_{index}", "paging": {"target_duration_seconds": 10, "duration_seconds": 10, "pageins_delta": 100, "pageouts_delta": 0, "swap_used_bytes_delta": 0}}
            for index in range(1, 4)
        ]
        requests = [
            {"phase": "warm", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000}},
            *[
                {
                    "phase": f"warm_repeat_{index}",
                    "metrics": {"generation_tokens_per_second": rate, "cached_tokens": 5000},
                    "paging": {
                        "duration_seconds": 10,
                        "pageins_delta": pageins,
                        "pageouts_delta": pageouts,
                        "swap_used_bytes_delta": swap,
                        "pressure_level": "normal",
                        "start": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
                        "end": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
                    },
                }
                for index, rate, pageins, pageouts, swap in (
                    (1, 20.0, 126, 0, 0), (2, 20.0, 100, 1, 0), (3, 18.9, 100, 0, 1)
                )
            ],
        ]

        verdict = residency_verdict(requests, idle_baseline=idle)
        reasons = " ".join(verdict["reasons"])

        self.assertFalse(verdict["passed"])
        self.assertIn("idle baseline ceiling", reasons)
        self.assertIn("pageouts exceeded", reasons)
        self.assertIn("swap growth exceeded", reasons)
        self.assertIn("more than 5%", reasons)

    def test_residency_gate_checks_only_the_three_warm_repeats(self):
        requests = [
            {"phase": "cold", "paging": {"pageins_delta": 9000}},
            {"phase": "warm", "metrics": {"generation_tokens_per_second": 10, "cached_tokens": 5000}},
            {"phase": "warm_repeat_1", "metrics": {"generation_tokens_per_second": 10, "cached_tokens": 5000},
             "paging": {"duration_seconds": 10, "pageins_delta": 900, "pageouts_delta": 0, "swap_used_bytes_delta": 0, "pressure_level": "warn",
                        "process_footprint_bytes_delta": 1000,
                        "start": {"process_physical_footprint_bytes": 9 * 1024 ** 3},
                        "end": {"process_physical_footprint_bytes": 9 * 1024 ** 3}}},
            {"phase": "warm_repeat_2", "metrics": {"generation_tokens_per_second": 10.2, "cached_tokens": 5000},
             "paging": {"duration_seconds": 10, "pageins_delta": 800, "pageouts_delta": 0, "swap_used_bytes_delta": 0, "pressure_level": "normal",
                        "process_footprint_bytes_delta": 500,
                        "start": {"process_physical_footprint_bytes": 9 * 1024 ** 3},
                        "end": {"process_physical_footprint_bytes": 9 * 1024 ** 3 + 500}}},
            {"phase": "warm_repeat_3", "metrics": {"generation_tokens_per_second": 10.5, "cached_tokens": 5000},
             "paging": {"duration_seconds": 10, "pageins_delta": 200, "pageouts_delta": 0, "swap_used_bytes_delta": 0, "pressure_level": "normal",
                        "process_footprint_bytes_delta": -400,
                        "start": {"process_physical_footprint_bytes": 9 * 1024 ** 3 + 500},
                        "end": {"process_physical_footprint_bytes": 9 * 1024 ** 3 + 100}}},
        ]

        passing = residency_verdict(requests, idle_baseline=idle_windows(duration=10, pageins=1000))

        self.assertTrue(passing["passed"])
        self.assertEqual(passing["warm_repeat_pageins_delta"], 1900)
        failing = residency_verdict(
            [*requests[:4], dict(requests[4], paging=dict(requests[4]["paging"], pageins_delta=1300),
                                 metrics={"generation_tokens_per_second": 8, "cached_tokens": 5000})],
            idle_baseline=idle_windows(duration=10, pageins=1000),
        )
        self.assertFalse(failing["passed"])
        self.assertIn("idle baseline ceiling", " ".join(failing["reasons"]))
        self.assertIn("more than 5%", " ".join(failing["reasons"]))

    def test_residency_gate_rejects_swap_pressure_and_footprint_drift(self):
        requests = [
            {"phase": "warm", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000}},
            {"phase": "warm_repeat_1", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
             "paging": {"duration_seconds": 10, "pageins_delta": 100, "pageouts_delta": 0,
                        "swap_used_bytes_delta": 1, "pressure_level": "critical",
                        "start": {"process_physical_footprint_bytes": 6 * 1024 ** 3},
                        "end": {"process_physical_footprint_bytes": 8 * 1024 ** 3}}},
            {"phase": "warm_repeat_2", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
             "paging": {"duration_seconds": 10, "pageins_delta": 100, "pageouts_delta": 0,
                        "swap_used_bytes_delta": 0, "pressure_level": "critical",
                        "start": {"process_physical_footprint_bytes": 8 * 1024 ** 3},
                        "end": {"process_physical_footprint_bytes": 9 * 1024 ** 3 + 1}}},
            {"phase": "warm_repeat_3", "metrics": {"generation_tokens_per_second": 20, "cached_tokens": 5000},
             "paging": {"duration_seconds": 10, "pageins_delta": 100, "pageouts_delta": 0,
                        "swap_used_bytes_delta": 0, "pressure_level": "critical",
                        "start": {"process_physical_footprint_bytes": 9 * 1024 ** 3 + 1},
                        "end": {"process_physical_footprint_bytes": 9 * 1024 ** 3}}},
        ]

        verdict = residency_verdict(requests, idle_baseline=idle_windows(duration=10))

        self.assertFalse(verdict["passed"])
        reasons = " ".join(verdict["reasons"])
        self.assertIn("swap growth exceeded", reasons)
        self.assertIn("critical", reasons)
        self.assertIn("footprint drifted", reasons)

    def test_residency_gate_includes_first_repeat_start_in_footprint_span(self):
        footprint = 8 * 1024 ** 3
        paging = {
            "duration_seconds": 10,
            "pageins_delta": 1,
            "pageouts_delta": 0,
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

        verdict = residency_verdict(requests, idle_baseline=idle_windows(duration=10))

        self.assertFalse(verdict["passed"])
        self.assertIn("footprint drifted", " ".join(verdict["reasons"]))

    def test_residency_gate_rejects_invalid_nonpositive_rate_cache_miss_and_missing_baseline(self):
        common_paging = {
            "duration_seconds": 10,
            "pageins_delta": 1,
            "pageouts_delta": 0,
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

        missing_baseline = residency_verdict(requests, idle_baseline=[])
        invalid_rate = residency_verdict(
            [*requests[:2], dict(requests[2], metrics={"generation_tokens_per_second": -1, "cached_tokens": 5000}), requests[3]],
            idle_baseline=idle_windows(duration=10),
        )
        invalid_zero_rate = residency_verdict(
            [*requests[:2], dict(requests[2], metrics={"generation_tokens_per_second": 0, "cached_tokens": 5000}), requests[3]],
            idle_baseline=idle_windows(duration=10),
        )

        self.assertIn("idle baseline windows", " ".join(missing_baseline["reasons"]))
        self.assertIn("warm cache was not reused", " ".join(invalid_rate["reasons"]))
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
