import copy
import json
import unittest
from pathlib import Path

from evals.schema2 import adapt_result
from evals.viewer import ViewerIndex, ViewerLookupError, timing_breakdown
from evals.viewer_html import render_attempt, render_overview


class ViewerIndexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = ViewerIndex.from_paths(
            [Path("results/reference")],
            repo_root=Path("."),
            resident_setup_id="c96b95ba8962b7a4f8b413fff901fb47b58aa0f55e298e22590ca9f1d0eef3da",
        )

    def test_reference_index_has_suite_and_attempt_lookup_rows(self):
        caveling = self.index.suite("20261202T010000Z-caveling-q4-k-m-64k-polyglot-suite")
        self.assertEqual(caveling["record"]["record_type"], "suite_summary")
        self.assertEqual(len(caveling["tasks"]), 10)
        self.assertTrue(all(task["result_run_id"] for task in caveling["tasks"]))
        self.assertTrue(all(task["result_run_id"] in self.index.task_runs for task in caveling["tasks"]))

        run = next(iter(self.index.task_runs.values()))
        attempt = self.index.attempt(run["run_id"], 1)
        self.assertEqual(attempt["record"]["run_id"], run["run_id"])
        self.assertEqual(attempt["attempt"]["attempt"], 1)

    def test_overview_uses_normalized_suite_rows_and_reports_skipped_files(self):
        page = self.index.overview("polyglot-10", kind="", sort="")

        self.assertEqual(page["task_set"]["id"], "polyglot-10")
        self.assertTrue(any(row["passes"] == 24 and row["attempts"] == 30 for row in page["rows"]))
        self.assertTrue(all(row["mean_generated_tokens"] is not None for row in page["rows"]))
        self.assertTrue(any(row["rate_interval"]["method"] == "task-bootstrap-percentile-95" for row in page["rows"]))
        self.assertTrue(any(row["rate_interval"]["method"] == "wilson-95" for row in page["rows"]))
        self.assertEqual(page["coverage"]["failed"], 0)
        self.assertEqual(page["status"], "ok")
        json.dumps(page, allow_nan=False)

    def test_overview_without_resident_still_renders_results(self):
        index = ViewerIndex.from_paths([Path("results/reference")], repo_root=Path("."), resident_status="endpoint unreachable")
        page = index.overview("polyglot-10")

        self.assertEqual(page["status"], "resident_missing")
        html = render_overview(index, page, "set=polyglot-10")
        self.assertIn("not recognised", html)
        self.assertIn("endpoint unreachable", html)

    def test_overview_and_compare_do_not_mix_task_set_versions(self):
        records = []
        for run_id, model, version in (
            ("20260101-a", "old/model", "old"),
            ("20260102-b", "new/model", "new"),
        ):
            records.append(adapt_result({
                "record_type": "suite_summary",
                "model": model,
                "server": {"alias": model},
                "settings": {},
                "tasks": [{
                    "task": f"task-{number}", "passes": 1, "attempts": 1,
                    "mean_wall_seconds": 1.0,
                } for number in range(5)],
                "task_set": {"id": "versioned", "version": version},
            }, f"{run_id}.json"))
        index = ViewerIndex(records, {"failed": 0, "files": []}, machines={}, repo_root=Path("."))

        default_page = index.overview("versioned")
        old_page = index.overview("versioned", version="old")

        self.assertEqual({row["task_set"]["version"] for row in default_page["rows"]}, {"new"})
        self.assertEqual({row["task_set"]["version"] for row in old_page["rows"]}, {"old"})
        with self.assertRaises(ViewerLookupError):
            index.compare(
                records[0]["setup"]["id"], records[1]["setup"]["id"], "versioned"
            )

    def test_compare_marks_fewer_than_five_shared_tasks_too_few(self):
        records = []
        for name, passes in (("a/model", 1), ("b/model", 2)):
            records.append(adapt_result({
                "record_type": "suite_summary",
                "model": name,
                "server": {"alias": name},
                "settings": {},
                "tasks": [
                    {"task": f"task-{number}", "passes": passes, "attempts": 2,
                     "mean_wall_seconds": 10.0}
                    for number in range(4)
                ],
                "task_set": {"id": "small-set", "version": "v1"},
            }, f"{name.split('/')[0]}-suite.json"))
        index = ViewerIndex(records, {"failed": 0, "files": []}, machines={}, repo_root=Path("."))
        a, b = sorted(records, key=lambda record: record["setup"]["id"])

        page = index.compare(a["setup"]["id"], b["setup"]["id"], "small-set")

        self.assertEqual(page["status"], "too_few_shared_tasks")
        self.assertIsNone(page["verdict"])

    def test_compare_uses_shared_tasks_and_never_ranks_setups(self):
        polyglot = self.index.overview("polyglot-10", kind="", sort="")
        a, b = polyglot["rows"][-2:]

        page = self.index.compare(a["setup_id"], b["setup_id"], "polyglot-10")

        self.assertEqual(page["a"]["setup_id"], a["setup_id"])
        self.assertEqual(page["b"]["setup_id"], b["setup_id"])
        self.assertEqual(len(page["tasks"]), 10)
        self.assertIn(page["verdict"]["direction"], {
            "a_better", "b_better", "indistinguishable"
        })


    def test_attempt_html_escapes_untrusted_tool_count_values(self):
        record = next(iter(self.index.task_runs.values()))
        page = self.index.attempt(record["run_id"], 1)
        hostile = copy.deepcopy(page)
        hostile["attempt"]["tools_by_name"] = {"bash": "<script>alert(1)</script>"}

        html = render_attempt(self.index, hostile, "")

        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)


class TimingBreakdownTests(unittest.TestCase):
    def test_local_attempt_splits_wall_time_into_read_write_and_remainder(self):
        attempt = {
            "token_source": "llama.cpp",
            "metrics": {
                "wall_seconds": 10.0,
                "server_requests": [
                    {"payload": {"timings": {"prompt_ms": 2000, "predicted_ms": 3000}}},
                    {"payload": {"timings": {"prompt_ms": 500, "predicted_ms": 1500}}},
                ],
            },
        }

        self.assertEqual(timing_breakdown(attempt), {
            "reported": True,
            "prompt_seconds": 2.5,
            "predicted_seconds": 4.5,
            "unexplained_seconds": 3.0,
            "wall_seconds": 10.0,
            "method": "sum request prompt_ms and predicted_ms; subtract from attempt wall_seconds",
        })

    def test_hosted_attempt_does_not_invent_provider_timings(self):
        breakdown = timing_breakdown({
            "token_source": "provider",
            "metrics": {"wall_seconds": 8.0},
        })
        self.assertEqual(breakdown, {
            "reported": False,
            "prompt_seconds": None,
            "predicted_seconds": None,
            "unexplained_seconds": None,
            "wall_seconds": 8.0,
            "method": "not reported by provider",
        })


if __name__ == "__main__":
    unittest.main()
