import threading
import unittest

from bench.interference_probe import barrier_pair, safe_result, summarize_interference


class InterferenceProbeTests(unittest.TestCase):
    def test_barrier_pair_starts_short_and_long_requests_together(self):
        barrier_seen = []
        calls_lock = threading.Lock()

        def operation(kind, barrier):
            with calls_lock:
                barrier_seen.append(kind)
            barrier.wait()
            return {"wall_seconds": 1.0 if kind == "short" else 2.0, "payload": {}}

        result = barrier_pair(operation)

        self.assertEqual(set(barrier_seen), {"short", "long"})
        self.assertEqual(result["short"]["wall_seconds"], 1.0)
        self.assertEqual(result["long"]["wall_seconds"], 2.0)

    def test_preserves_infrastructure_failure_as_a_row_result(self):
        result = safe_result(lambda: (_ for _ in ()).throw(ValueError("endpoint failed")))

        self.assertEqual(result["status"], "error")
        self.assertIn("endpoint failed", result["error"])
        self.assertEqual(result["metrics"], {})

    def test_summary_keeps_control_and_interference_wall_and_rate(self):
        rows = [{
            "control": {"metrics": {"generation_tokens_per_second": 40, "wall_seconds": 2}},
            "interference": {
                "short": {"metrics": {"generation_tokens_per_second": 10, "wall_seconds": 8}},
                "long": {"metrics": {"prefill_tokens_per_second": 700, "wall_seconds": 12}},
            },
        }]

        summary = summarize_interference(rows)

        self.assertEqual(summary["control_short_generation_median"], 40)
        self.assertEqual(summary["interference_short_generation_median"], 10)
        self.assertEqual(summary["short_wall_ratio_median"], 4.0)
        self.assertEqual(summary["long_prefill_median"], 700)


if __name__ == "__main__":
    unittest.main()
