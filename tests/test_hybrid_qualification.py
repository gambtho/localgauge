import unittest

from bench.hybrid_qualification import MiB, percentile, qualify


def make_run(*, decode=None, swap=None, trunk_step=0, engram_step=20 * MiB, minutes=31, samples=True):
    start = 1000.0
    count = 20
    decode = decode or [40.0] * count
    step = minutes * 60 / len(decode)
    requests = [{"phase": "warmup", "start": start - 60, "end": start - 1, "status": 200, "ttft_s": 99.0,
                 "timings": {"predicted_per_second": 1.0}}]
    for index, rate in enumerate(decode):
        begin = start + index * step
        requests.append({"phase": "gated", "start": begin, "end": begin + step, "status": 200,
                         "ttft_s": 2.0, "timings": {"predicted_per_second": rate}})
    points = []
    if samples:
        total = int(minutes * 60 / 2) + 1
        for index in range(total):
            points.append({
                "t": start + index * 2,
                "disks": {"disk6": {"read": 10**9 + index * trunk_step},
                          "disk0": {"read": 10**9 + index * engram_step}},
                "swap_used_mib": (swap(index) if swap else 1146.56),
                "pressure_level": 1,
                "compressor_pages": 50000,
            })
    return {"gated_start": start, "requests": requests, "samples": points, "aborted": None,
            "healthy_at_end": True, "same_pid": True, "log_errors": []}


class HybridQualificationTests(unittest.TestCase):
    def test_all_gates_pass(self):
        verdict = qualify(make_run(), trunk_disk="disk6", engram_disk="disk0")
        self.assertTrue(verdict["passed"], verdict["gates"])
        self.assertEqual(verdict["label"], "controlled hybrid")
        self.assertEqual(verdict["summary"]["gated_requests"], 20)

    def test_label_never_says_resident(self):
        for run in (make_run(), make_run(trunk_step=MiB)):
            self.assertNotIn("resident", qualify(run, trunk_disk="disk6", engram_disk="disk0")["label"])

    def test_slower_last_quarter_fails_drift(self):
        verdict = qualify(make_run(decode=[40.0] * 15 + [30.0] * 5), trunk_disk="disk6", engram_disk="disk0")
        self.assertFalse(verdict["gates"]["decode_drift"]["passed"])
        self.assertFalse(verdict["passed"])

    def test_drift_quarters_follow_soak_time_not_request_count(self):
        run = make_run()
        gated = [item for item in run["requests"] if item["phase"] == "gated"]
        start = run["gated_start"]
        # 18 quick requests over 22 minutes, then 2 slow ones over the last 9 minutes.
        for index, item in enumerate(gated):
            if index < 18:
                item["start"], item["end"] = start + index * 22 * 60 / 18, start + (index + 1) * 22 * 60 / 18
                item["timings"]["predicted_per_second"] = 40.0
            else:
                offset = 22 * 60 + (index - 18) * 4.5 * 60
                item["start"], item["end"] = start + offset, start + offset + 4.5 * 60
                item["timings"]["predicted_per_second"] = 20.0
        verdict = qualify(run, trunk_disk="disk6", engram_disk="disk0")
        self.assertFalse(verdict["gates"]["decode_drift"]["passed"])

    def test_faster_last_quarter_passes_drift(self):
        verdict = qualify(make_run(decode=[30.0] * 15 + [45.0] * 5), trunk_disk="disk6", engram_disk="disk0")
        self.assertTrue(verdict["gates"]["decode_drift"]["passed"])

    def test_swap_growth_fails(self):
        run = make_run(swap=lambda index: 1146.56 + (1.0 if index > 100 else 0.0))
        verdict = qualify(run, trunk_disk="disk6", engram_disk="disk0")
        self.assertFalse(verdict["gates"]["swap"]["passed"])
        self.assertEqual(verdict["gates"]["swap"]["reason"], "grew 1 MiB")

    def test_swap_shrink_passes(self):
        run = make_run(swap=lambda index: 1699.0 - (48.0 if index > 100 else 0.0))
        verdict = qualify(run, trunk_disk="disk6", engram_disk="disk0")
        gate = verdict["gates"]["swap"]
        self.assertTrue(gate["passed"], gate)
        self.assertEqual(gate["value"]["delta_mib"], -48.0)
        self.assertEqual(gate["reason"], "no growth (shrank 48 MiB)")
        self.assertTrue(verdict["passed"], verdict["gates"])

    def test_swap_unchanged_passes(self):
        verdict = qualify(make_run(), trunk_disk="disk6", engram_disk="disk0")
        gate = verdict["gates"]["swap"]
        self.assertTrue(gate["passed"], gate)
        self.assertEqual(gate["value"]["delta_mib"], 0.0)

    def test_swap_peak_above_start_fails_even_when_end_is_lower(self):
        run = make_run(swap=lambda index: 1146.56 + (64.0 if 100 < index < 200 else 0.0) - (32.0 if index >= 200 else 0.0))
        verdict = qualify(run, trunk_disk="disk6", engram_disk="disk0")
        gate = verdict["gates"]["swap"]
        self.assertFalse(gate["passed"], gate)
        self.assertLess(gate["value"]["delta_mib"], 0)
        self.assertEqual(gate["reason"], "peaked 64 MiB above start")

    def test_trunk_reads_over_budget_fail(self):
        verdict = qualify(make_run(trunk_step=MiB), trunk_disk="disk6", engram_disk="disk0")
        self.assertFalse(verdict["gates"]["uncontrolled_reads"]["passed"])

    def test_same_device_counts_engram_reads_as_uncontrolled(self):
        verdict = qualify(make_run(), trunk_disk="disk0", engram_disk="disk0")
        self.assertIsNone(verdict["gates"]["engram_reads"]["passed"])
        self.assertFalse(verdict["gates"]["uncontrolled_reads"]["passed"])

    def test_missing_samples_fail(self):
        verdict = qualify(make_run(samples=False), trunk_disk="disk6", engram_disk="disk0")
        for name in ("uncontrolled_reads", "swap", "pressure", "compressor"):
            self.assertFalse(verdict["gates"][name]["passed"], name)
        self.assertFalse(verdict["passed"])

    def test_short_soak_fails(self):
        verdict = qualify(make_run(minutes=10), trunk_disk="disk6", engram_disk="disk0")
        self.assertFalse(verdict["gates"]["soak_duration"]["passed"])

    def test_gated_request_without_measurements_fails_speed_gates(self):
        run = make_run()
        gated = [item for item in run["requests"] if item["phase"] == "gated"]
        del gated[3]["timings"]
        del gated[5]["ttft_s"]
        verdict = qualify(run, trunk_disk="disk6", engram_disk="disk0")
        for name in ("decode_drift", "decode_speed", "ttft"):
            self.assertFalse(verdict["gates"][name]["passed"], name)
        self.assertFalse(verdict["passed"])

    def test_truncated_telemetry_fails(self):
        run = make_run()
        run["samples"] = run["samples"][:2]
        verdict = qualify(run, trunk_disk="disk6", engram_disk="disk0")
        self.assertFalse(verdict["gates"]["telemetry"]["passed"])
        self.assertEqual(verdict["label"], "not qualified")

    def test_gap_in_telemetry_fails(self):
        run = make_run()
        run["samples"] = run["samples"][:200] + run["samples"][230:]
        verdict = qualify(run, trunk_disk="disk6", engram_disk="disk0")
        self.assertFalse(verdict["gates"]["telemetry"]["passed"])

    def test_nearest_rank_percentile(self):
        self.assertEqual(percentile([5, 1, 3, 2, 4], 0.5), 3)
        self.assertEqual(percentile(list(range(1, 21)), 0.05), 1)
        self.assertEqual(percentile(list(range(1, 21)), 0.95), 19)


if __name__ == "__main__":
    unittest.main()
