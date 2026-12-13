import copy
import json
import re
import tempfile
import unittest
from pathlib import Path

from evals.bench_control import load_presets
from evals.schema2 import adapt_result
from evals.verdicts import detect_resident_setup
from evals.viewer import ViewerIndex, ViewerLookupError, timing_breakdown
from evals.viewer_html import (
    _interval_strip,
    render_attempt,
    render_bench,
    render_compare,
    render_machines_index,
    render_overview,
    render_suites_index,
)


class ViewerIndexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = ViewerIndex.from_paths(
            [Path("results/reference")],
            repo_root=Path("."),
            resident_setup_id="68c06ed55849418308bd0809240101716a5259a37b2a86d875f46594b256cede",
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

    def test_multi_root_suite_reconciliation_uses_its_own_member_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "first"
            second = root / "second"
            first.mkdir()
            second.mkdir()
            common = {
                "record_type": "task_run",
                "run_id": "member",
                "task": "same-task",
                "attempts": [{"attempt": 1, "pass": True}],
            }
            (first / "member.json").write_text(json.dumps({
                **common,
                "model": "first/model",
                "server": {"alias": "first"},
                "settings": {"max_tokens": 100, "timeout_seconds": 10},
            }))
            (second / "member.json").write_text(json.dumps({
                **common,
                "model": "second/model",
                "server": {"alias": "second"},
                "settings": {"max_tokens": 200, "timeout_seconds": 20},
            }))
            (first / "suite.json").write_text(json.dumps({
                "record_type": "suite_summary",
                "model": "unrecorded/model",
                "task_set": {"id": "first-set", "version": "v1"},
                "tasks": [{
                    "task": "same-task",
                    "result": "member.json",
                    "passes": 1,
                    "attempts": 1,
                }],
            }))

            index = ViewerIndex.from_paths([first, second], repo_root=root)

            self.assertEqual(index.suites["suite"]["setup"]["model"], "first/model")
            self.assertIn("max 100 · 10 s", index.suite("suite")["label"])

    def test_suite_display_record_is_stable_for_one_index_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "member.json").write_text(json.dumps({
                "record_type": "task_run",
                "run_id": "member",
                "task": "same-task",
                "model": "same/model",
                "server": {"alias": "same"},
                "settings": {"max_tokens": 100, "timeout_seconds": 10},
                "attempts": [{"attempt": 1, "pass": True}],
            }))
            (root / "suite.json").write_text(json.dumps({
                "record_type": "suite_summary",
                "model": "same/model",
                "server": {"alias": "same"},
                "task_set": {"id": "stable-display", "version": "v1"},
                "tasks": [{"task": "same-task", "result": "member.json", "passes": 1, "attempts": 1}],
            }))
            index = ViewerIndex.from_paths([root], repo_root=root)
            before = index.suite("suite")
            index.task_runs["member"]["settings"]["max_tokens"] = 9999
            after = index.suite("suite")

            self.assertEqual(before["label"], after["label"])
            self.assertEqual(before["setup_slug"], after["setup_slug"])
            self.assertIn("max 100 · 10 s", after["label"])

    def test_null_member_settings_do_not_abort_viewer_indexing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "member.json").write_text(json.dumps({
                "record_type": "task_run",
                "run_id": "member",
                "task": "same-task",
                "model": "same/model",
                "server": {"alias": "same"},
                "settings": None,
                "attempts": [{"attempt": 1, "pass": True}],
            }))
            (root / "suite.json").write_text(json.dumps({
                "record_type": "suite_summary",
                "model": "same/model",
                "server": {"alias": "same"},
                "task_set": {"id": "null-settings", "version": "v1"},
                "tasks": [{"task": "same-task", "result": "member.json", "passes": 1, "attempts": 1}],
            }))

            index = ViewerIndex.from_paths([root], repo_root=root)

            self.assertEqual(index.suite("suite")["status"], "ok")

    def test_display_settings_do_not_fall_back_to_an_unresolved_member_stem(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "first"
            second = root / "second"
            first.mkdir()
            second.mkdir()
            (first / "suite.json").write_text(json.dumps({
                "record_type": "suite_summary",
                "model": "first/model",
                "server": {"alias": "first"},
                "settings": {},
                "task_set": {"id": "first-set", "version": "v1"},
                "tasks": [{
                    "task": "same-task",
                    "result": "missing/member.json",
                    "passes": 1,
                    "attempts": 1,
                }],
            }))
            (second / "member.json").write_text(json.dumps({
                "record_type": "task_run",
                "run_id": "member",
                "task": "same-task",
                "model": "unrelated/model",
                "server": {"alias": "unrelated"},
                "settings": {"max_tokens": 200, "timeout_seconds": 20},
                "attempts": [{"attempt": 1, "pass": True}],
            }))

            index = ViewerIndex.from_paths([first, second], repo_root=root)

            self.assertNotIn("max 200", index.suite("suite")["label"])

    def test_provider_launch_gaps_do_not_make_viewer_coverage_partial(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result = root / "hosted.json"
            result.write_text(json.dumps({
                "record_type": "task_run",
                "model": "provider/model",
                "provider": "example",
                "task": "hosted-task",
                "task_set": {"id": "hosted-set", "version": "v1"},
                "attempts": [{"attempt": 1, "pass": True}],
            }))

            index = ViewerIndex.from_paths([result], repo_root=root)

            self.assertEqual(index.coverage["clean"], 1)
            self.assertEqual(index.coverage["partial"], 0)

    def test_real_reference_resident_and_suite_members_share_one_setup_identity(self):
        index = ViewerIndex.from_paths([Path("results/reference")], repo_root=Path("."))
        resident = detect_resident_setup(
            "http://127.0.0.1:8080/v1",
            index.records,
            get_json=lambda _url: {
                "model_alias": "caveman-so/caveling-2-mini-GGUF:Q4_K_M",
                "n_ctx": 65536,
                "total_slots": 1,
            },
        )
        index.resident_setup_id = resident["setup_id"]

        page = index.overview("polyglot-10")
        resident_rows = [row for row in page["rows"] if row["is_resident"]]

        self.assertEqual(resident["status"], "recognised")
        self.assertEqual(len(resident_rows), 1)
        self.assertIsNotNone(page["resident"])
        self.assertEqual(page["resident"]["setup_id"], resident_rows[0]["setup_id"])
        self.assertEqual(resident_rows[0]["run_id"], "20261202T010000Z-caveling-q4-k-m-64k-polyglot-suite")

    def test_resident_groups_omitted_and_null_standard_launch_keys(self):
        source = {"record_type": "suite_summary", "model": "example/local", "tasks": [],
                  "server": {"alias": "resident", "n_ctx": 8192}}
        full = adapt_result(source, "full.json", use_reference_launch=False)
        launch = full["server"]["launch"]
        self.assertIsNone(launch["draft"])
        sparse = {**full, "server": {**full["server"], "launch": {k: v for k, v in launch.items() if k != "draft"}}}

        def resident(*records):
            return detect_resident_setup("http://127.0.0.1:8080/v1", records,
                                         get_json=lambda _: {"model_alias": "resident", "n_ctx": 8192})

        self.assertEqual(resident(full, sparse)["setup_id"], full["setup"]["id"])
        other = adapt_result(source, "other.json", server_command="llama-server --draft-max 3",
                             use_reference_launch=False)
        self.assertEqual(other["server"]["launch"]["draft"], 3)
        self.assertEqual(resident(full, other)["status"], "unrecognised setup")

    def test_route_variants_and_legacy_hybrid_share_the_concurrent_local_resident(self):
        local = {"endpoint_class": "local", "model": "example/local"}
        hosted = {"endpoint_class": "hosted", "model": "example/hosted"}
        source = {"model": local["model"], "server": {"alias": "resident", "n_ctx": 8192, "total_slots": 2},
                  "task_set": {"id": "example", "version": "1"}, "tasks": []}
        hybrid = {**source, "record_type": "hybrid_comparison"}
        suite = {**source, "record_type": "suite_summary",
                 "tasks": [{"task": "example-task", "passes": 1, "attempts": 1, "mean_wall_seconds": 1.0}]}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            records = [adapt_result({**suite, "settings": {"concurrency": 2}}, "suite.json"),
                       adapt_result({**suite, "server": {**source["server"], "total_slots": 1}}, "one-slot.json"),
                       {**hybrid, "run_id": "legacy", "settings": {"temperature": 0}}]
            for number, (name, executor) in enumerate([
                ("plan-implement", local), ("implement-review-fix", local),
                ("plan-implement", local), ("plan-implement", hosted),
            ], 1):
                records.append(adapt_result(
                    {**hybrid, "model": executor["model"]}, f"route-{number}.json",
                    route={"id": name, "sha256": str(number) * 64}, roles={"executor": executor},
                ))
            for record in records:
                (root / (record["run_id"] + ".json")).write_text(json.dumps(record))
            index = ViewerIndex.from_paths([root], repo_root=root)
        self.assertEqual(len({r["setup"]["id"] for r in index.records if r["record_type"] == "hybrid_comparison"}), 5)
        resident = detect_resident_setup(
            "http://127.0.0.1:8080/v1", index.records,
            get_json=lambda _: {"model_alias": "resident", "n_ctx": 8192, "total_slots": 2},
        )
        self.assertEqual(resident["status"], "recognised")
        index.resident_setup_id = resident["setup_id"]
        self.assertEqual(index.overview("example")["resident"]["run_id"], "suite")

    def test_polyglot_suites_reuse_member_task_setup_ids_and_models(self):
        index = ViewerIndex.from_paths([Path("results/reference")], repo_root=Path("."))
        suite_prefixes = (
            "20261130T190520Z-polyglot-suite",
            "20261201T024500Z-q3-k-xl-64k-polyglot-suite",
            "20261201T050100Z-iq4-xs-64k-polyglot-suite",
            "20261201T103500Z-q4-k-m-32k-polyglot-suite",
            "20261201T121000Z-q4-k-m-64k-budget4096-polyglot-suite",
            "20261202T010000Z-caveling-q4-k-m-64k-polyglot-suite",
        )

        for run_id in suite_prefixes:
            with self.subTest(run_id=run_id):
                suite = index.suites[run_id]
                member_ids = {
                    index.task_runs[Path(str(task["result"])).stem]["setup"]["id"]
                    for task in suite["tasks"]
                }
                member_models = {
                    index.task_runs[Path(str(task["result"])).stem]["setup"]["model"]
                    for task in suite["tasks"]
                }
                self.assertEqual(member_ids, {suite["setup"]["id"]})
                self.assertEqual(member_models, {suite["setup"]["model"]})
                self.assertEqual(suite["server"]["evidence"], "derived")

        overview = index.overview("polyglot-10")
        self.assertFalse(any(row["label"].startswith("unknown") for row in overview["rows"]))

    def test_bench_does_not_mix_unknown_live_identity_with_previous_results(self):
        index = ViewerIndex.from_paths(
            [Path("results/reference")],
            repo_root=Path("."),
            resident_setup_id="68c06ed55849418308bd0809240101716a5259a37b2a86d875f46594b256cede",
        )

        page = index.bench(
            {
                "reachable": True,
                "setup_id": None,
                "setup_label": "new/unknown:model",
                "status": "unrecognised setup",
                "slots": 1,
            },
            {"runs": [], "queue_depth": 0},
            {},
            control_token="token",
            control_reason=None,
        )

        self.assertIsNone(page["resident"]["setup_id"])
        self.assertEqual(page["resident"]["results"], [])
        self.assertEqual(page["recent_tasks"], [])

    def test_bench_distinguishes_slots_concurrency_and_machine_in_other_setups(self):
        records = []
        for run_id, slots, concurrency, machine_id, finished_at in (
            ("c2", 2, 2, "personal-4060ti", "2026-01-02T00:00:00Z"),
            ("c4", 4, 4, "personal-4060ti", "2026-01-03T00:00:00Z"),
            ("mac", 1, 1, "apple-m6-mac-mini-24gb", "2026-01-04T00:00:00Z"),
        ):
            records.append(adapt_result({
                "schema_version": 2,
                "record_type": "suite_summary",
                "run_id": run_id,
                "model": "example/model:Q4_K_M",
                "machine_id": machine_id,
                "server": {
                    "n_ctx": 65536,
                    "launch": {
                        "alias": "example/model:Q4_K_M",
                        "n_ctx": 65536,
                        "slots": slots,
                        "concurrency": concurrency,
                    },
                },
                "settings": {"concurrency": concurrency},
                "started_at": finished_at,
                "finished_at": finished_at,
                "tasks": [{"task": "task-1", "passes": 1, "attempts": 1}],
                "task_set": {"id": "distinctions", "version": "v1"},
            }, f"{run_id}.json", machine_id=machine_id))
        index = ViewerIndex(records, {"failed": 0, "files": []}, machines={}, repo_root=Path("."))

        page = index.bench(
            {"reachable": True, "setup_id": None, "setup_label": "unknown", "slots": 1},
            {"runs": [], "queue_depth": 0},
            {},
            control_token="token",
            control_reason=None,
        )

        rows = {row["run_id"]: row for row in page["other_setups"]}
        self.assertEqual((rows["c2"]["slots"], rows["c2"]["concurrency"]), (2, 2))
        self.assertEqual((rows["c4"]["slots"], rows["c4"]["concurrency"]), (4, 4))
        self.assertEqual(rows["mac"]["machine_id"], "apple-m6-mac-mini-24gb")
        html = render_bench(index, page, "")
        self.assertIn("2 slots · concurrency 2", html)
        self.assertIn("4 slots · concurrency 4", html)
        self.assertIn("Apple M6 Mac mini", html)

    def test_bench_uses_latest_real_suite_for_recent_tasks(self):
        record = adapt_result({
            "record_type": "suite_summary",
            "run_id": "real-suite",
            "model": "real/model",
            "server": {"alias": "real-model", "n_ctx": 4096, "total_slots": 1},
            "settings": {},
            "started_at": "2026-01-01T00:00:00Z",
            "finished_at": "2026-01-01T00:01:00Z",
            "tasks": [{
                "task": "real-task",
                "passes": 1,
                "attempts": 1,
                "result": "real-task.json",
            }],
            "task_set": {"id": "real-tasks", "version": "v1"},
        }, "real-suite.json")
        index = ViewerIndex([record], {"failed": 0, "files": []}, machines={}, repo_root=Path("."))
        setup_id = record["setup"]["id"]

        page = index.bench(
            {"reachable": True, "setup_id": setup_id, "setup_label": "Real model", "slots": 1},
            {"runs": [], "queue_depth": 0},
            {},
            control_token="token",
            control_reason=None,
        )

        self.assertEqual([task["task"] for task in page["recent_tasks"]], ["real-task"])
        self.assertEqual([row["task_set"]["id"] for row in page["resident"]["results"]], ["real-tasks"])

    def test_bench_resident_chips_and_preset_separator_follow_mockup(self):
        record = adapt_result({
            "schema_version": 2,
            "record_type": "suite_summary",
            "run_id": "resident-suite",
            "model": "owner/model:Q4_K_M",
            "machine_id": "personal-4060ti",
            "server": {
                "launch": {
                    "alias": "owner/model:Q4_K_M",
                    "n_ctx": 65536,
                    "slots": 1,
                    "kv_type_k": "q8_0",
                    "cpu_moe": 5,
                    "draft": None,
                    "build": "b1",
                },
            },
            "settings": {},
            "started_at": "2026-01-01T00:00:00Z",
            "finished_at": "2026-01-01T00:01:00Z",
            "tasks": [{"task": "task-1", "passes": 1, "attempts": 1}],
            "task_set": {"id": "polyglot-10", "version": "v1"},
        }, "resident-suite.json")
        index = ViewerIndex([record], {"failed": 0, "files": []}, machines={}, repo_root=Path("."))
        page = index.bench(
            {
                "reachable": True,
                "setup_id": record["setup"]["id"],
                "setup_label": "Example Q4_K_M 64K",
                "context": 65536,
                "slots": 1,
            },
            {"runs": [], "queue_depth": 0},
            {"polyglot-10": {
                "id": "polyglot-10", "label": "Polyglot 10", "fixtures": ["evals/tasks/polyglot/a"],
                "attempts": 3, "max_tokens": 8192, "timeout_seconds": 900,
            }},
            control_token="token",
            control_reason=None,
        )

        html = render_bench(index, page, "")

        self.assertIn("1 slot × 64K context", html)
        self.assertIn("KV q8_0", html)
        self.assertIn("CPU-MoE 5", html)
        self.assertIn("no draft model", html)
        self.assertIn("llama.cpp b1", html)
        self.assertIn("Polyglot 10 · 1 task × 3 · <span", html)

    def test_latest_suite_uses_completion_time_instead_of_run_id_lexical_order(self):
        records = []
        for run_id, finished_at in (("ffff-newer-name", "2026-01-01T00:00:00Z"), ("aaaa-actually-newer", "2026-01-02T00:00:00Z")):
            records.append(adapt_result({
                "record_type": "suite_summary",
                "run_id": run_id,
                "model": "same/model",
                "server": {"alias": "same"},
                "settings": {},
                "started_at": "2026-01-01T00:00:00Z",
                "finished_at": finished_at,
                "tasks": [{"task": f"task-{number}", "passes": 1, "attempts": 1} for number in range(5)],
                "task_set": {"id": "ordered", "version": "v1"},
            }, f"{run_id}.json"))
        index = ViewerIndex(records, {"failed": 0, "files": []}, machines={}, repo_root=Path("."))

        row = index.overview("ordered")["rows"][0]

        self.assertEqual(row["run_id"], "aaaa-actually-newer")
        self.assertEqual(row["record"]["finished_at"], "2026-01-02T00:00:00Z")

    def test_overview_groups_hardware_and_derives_unique_setup_names(self):
        page = self.index.overview("polyglot-10")
        rows = page["rows"]

        self.assertEqual(page["comparison_machine_id"], "personal-4060ti")
        self.assertEqual(page["other_machine_rows"][0]["machine_id"], "apple-m6-mac-mini-24gb")
        self.assertIsNone(page["other_machine_rows"][0]["verdict"])
        self.assertEqual(len({row["label"] for row in rows}), len(rows))
        self.assertEqual(len({row["setup_slug"] for row in rows}), len(rows))
        qwen = [row for row in rows if "Qwen4-35B" in row["label"]]
        self.assertTrue(any("max 8K · 900 s" in row["label"] for row in qwen))
        self.assertTrue(any("max 32K · 1800 s" in row["label"] for row in qwen))
        self.assertTrue(all("RTX 4060 Ti" not in row["label"] for row in rows))
        budgeted = next(row for row in rows if "budget4096" in row["run_id"])
        self.assertIn("reasoning budget 4096", budgeted["label"])
        compared = next(row for row in rows if row.get("verdict"))
        self.assertIn(compared["verdict"]["direction"], {"a_better", "b_better", "indistinguishable"})
        self.assertIn(compared["verdict_display"], {"clearly above the resident", "clearly below the resident", "not yet separated"})
        self.assertIn("point", compared["verdict"])
        out_of_tokens = next(row for row in rows if "out_of_tokens" in row["failure_categories"])
        self.assertIn("Out of tokens", out_of_tokens["failure_categories_display"])

        json.dumps(page, allow_nan=False)

    def test_overview_html_uses_plain_verdicts_group_rows_and_readable_strip(self):
        page = self.index.overview("polyglot-10")

        html = render_overview(self.index, page, "set=polyglot-10")

        for label in ("Running now", "Better", "Too close to call", "Worse", "Other hardware"):
            self.assertIn(f'<span class="label">{label}</span>', html)
        self.assertIn("tasks in common", html)
        self.assertIn("Difference from the running model, in points", html)
        self.assertIn(
            "No model beat Caveling-2-mini Q4_K_M. 8 are too close to call and 1 did worse. 4 models finish the tasks both passed about 3 minutes sooner (median).",
            html,
        )
        self.assertIn("Running now: Caveling-2-mini Q4_K_M, 64K", html)
        self.assertNotIn("finish median task-time savings", html)
        self.assertIn("Reading", html)
        self.assertIn('title="Derived: calculated from the result files."', html)
        main_text = html.split('<main id="main">')[1].split("How these numbers are made")[0]
        visible = re.sub(r"<[^>]+>", " ", main_text).lower()
        for old_term in ("resident", "not separated", "setup(s)", "derived", "measured"):
            self.assertNotIn(old_term, visible)
        self.assertNotRegex(visible, r"(?<!\d)1 tool errors")
        self.assertNotIn('class="evidence', main_text)
        self.assertIn('class="paired-axis"', html)
        self.assertIn('class="paired-point"', html)
        self.assertNotIn("a better", html)
        self.assertNotIn("b_better", html)
        self.assertNotIn("indistinguishable", html)
        self.assertNotIn("a_better", html)
        self.assertNotIn("ran_out_of_tokens_or_turns", html)

    def test_resident_status_dot_matches_reachability_and_recognition(self):
        page = self.index.overview("polyglot-10")
        unavailable = copy.deepcopy(page)
        unavailable["resident_status"] = "endpoint unreachable"
        recognised = copy.deepcopy(page)
        recognised["resident_status"] = "recognised"

        unavailable_html = render_overview(self.index, unavailable, "set=polyglot-10")
        recognised_html = render_overview(self.index, recognised, "set=polyglot-10")

        self.assertIn('<span class="caution">●</span> endpoint unreachable', unavailable_html)
        self.assertNotIn('<span class="good">●</span> endpoint unreachable', unavailable_html)
        self.assertIn('<span class="good">●</span> recognised', recognised_html)

    def test_overview_without_resident_does_not_claim_a_comparison(self):
        index = ViewerIndex.from_paths([Path("results/reference")], repo_root=Path("."), resident_status="endpoint unreachable")
        page = index.overview("polyglot-10")

        self.assertEqual(page["status"], "resident_missing")
        html = render_overview(index, page, "set=polyglot-10")
        self.assertIn("Can&#x27;t tell which model is running now", html)
        self.assertIn("endpoint unreachable", html)
        self.assertNotIn("No setup is clearly above the resident", html)
        self.assertNotIn("differs from resident", html)

    def test_compare_options_use_the_same_unique_setup_labels(self):
        page = self.index.overview("polyglot-10")
        first, second = page["rows"][:2]
        compared = self.index.compare(first["setup_id"], second["setup_id"], "polyglot-10")

        html = render_compare(self.index, compared, "set=polyglot-10")

        for row in page["rows"]:
            self.assertIn(row["label"], html)
        self.assertRegex(html, r"Pass rate: (too close to call|B is better|B is worse) \(B is ")
        self.assertIn('title="Derived: calculated from the result files."', html)
        self.assertNotIn("never a ranking", html)
        self.assertIn("Speed:", html)
        self.assertNotIn("indistinguishable", html)
        self.assertNotIn("a_better", html)
        self.assertNotIn("b_better", html)
        self.assertNotIn("distinguishable</span>", html)

    def test_bench_preset_and_remove_actions_require_inline_confirmation(self):
        page = self.index.bench(
            {
                "reachable": True,
                "setup_id": self.index.resident_setup_id,
                "setup_label": "Resident",
                "status": "recognised",
                "slots": 1,
            },
            {"runs": [{"id": "queued-run", "preset_id": "polyglot-10", "label": "Polyglot 10", "state": "queued"}], "queue_depth": 1},
            {
                "polyglot-10": {
                    "id": "polyglot-10",
                    "label": "Polyglot 10",
                    "fixtures": ["evals/tasks/polyglot/go-alphametics"],
                    "attempts": 3,
                    "max_tokens": 8192,
                    "timeout_seconds": 900,
                }
            },
            control_token="token",
            control_reason=None,
        )

        html = render_bench(self.index, page, "")

        self.assertIn('data-preset="polyglot-10"', html)
        self.assertIn('data-confirm-preset="polyglot-10"', html)
        self.assertIn('data-resident-id="', html)
        self.assertIn('data-remove="queued-run"', html)
        self.assertIn('data-confirm-remove="queued-run"', html)
        self.assertIn("Run Polyglot 10", html)
        self.assertIn("starting after any run already queued", html)
        self.assertIn("Remove Polyglot 10 on Resident", html)
        self.assertIn("about 9 min", html)
        self.assertNotIn("about ~", html)
        self.assertEqual(html.count("The model server keeps running."), 1)
        self.assertNotIn("never restarts", html)
        self.assertNotIn("if(preset){{post('/queue_run'", html)
        self.assertNotIn("if(remove){{post('/remove_run'", html)
        self.assertNotIn('data-confirm-stop=', html)
        self.assertIn("confirmPreset.disabled=true", html)
        self.assertIn("panel.querySelectorAll('button').forEach", html)
        self.assertIn("fetch('/bench.json')", html)
        self.assertIn("closest('.inline-confirm').hidden=true", html)
        self.assertIn("data-preset-estimates", html)
        self.assertIn("body.dataset.queueSignature=signature", html)
        self.assertIn("panel.hidden=true;return refresh()", html)

    def test_bench_estimates_count_only_preset_tasks(self):
        page = self.index.bench(
            {
                "reachable": True,
                "setup_id": self.index.resident_setup_id,
                "setup_label": "Resident",
                "status": "recognised",
                "slots": 1,
            },
            {"runs": [], "queue_depth": 0},
            load_presets(Path(".")),
            control_token="token",
            control_reason=None,
        )

        estimates = {preset["id"]: preset["estimated_seconds"] for preset in page["presets"]}
        resident_rows = self.index._rows_for_set("polyglot-10")
        resident_row = next(row for row in resident_rows if row["setup_id"] == self.index.resident_setup_id)
        go_octal = next(task for task in resident_row["tasks"] if task["task"] == "go-octal")

        self.assertEqual(estimates["smoke"], round(float(go_octal["mean_seconds"])))
        self.assertLess(estimates["smoke"], estimates["polyglot-10"])

    def test_overview_escapes_compare_aria_labels(self):
        page = copy.deepcopy(self.index.overview("polyglot-10"))
        row = next(row for row in page["rows"] if row.get("verdict"))
        row["setup"]["model"] = 'Qwen" onfocus="alert(1)'

        html = render_overview(self.index, page, "set=polyglot-10")

        self.assertIn('aria-label="Compare Qwen&quot; onfocus=&quot;alert(1) with the running model"', html)
        self.assertNotIn('aria-label="Compare Qwen" onfocus=', html)

    def test_overview_preserves_speed_interval_signs_and_marks_clipping(self):
        page = self.index.overview("polyglot-10")
        crossing = next(row for row in page["rows"] if "IQ4_XS" in row["label"])
        html = render_overview(self.index, page, "set=polyglot-10")

        self.assertIn("(-158 to +123)", html)
        strip = _interval_strip({"low": 0.5, "high": 1.0}, 1.0, ruler=True)
        self.assertIn("chart stops at +50 points", strip)
        self.assertIn("+100 pts", strip)

    def test_index_links_encode_ids_and_overview_handles_unknown_version(self):
        suites = render_suites_index(self.index, {"rows": [{"run_id": "trial#1", "label": "Trial #1", "machine_label": "machine"}]}, "")
        machines = render_machines_index(self.index, {"rows": [{"machine_id": "host#1", "record": {"name": "Host #1"}, "record_count": 1}]}, "")
        page = self.index.overview("polyglot-10")
        page["task_set"]["version"] = None

        overview = render_overview(self.index, page, "set=polyglot-10")

        self.assertIn('/suites/trial%231', suites)
        self.assertIn('/machines/host%231', machines)
        self.assertNotIn("version=None", overview)
        self.assertIn('id="overview-set"', overview)
        self.assertIn("overviewVersion", overview)

    def test_overview_hides_zero_reasoning_budget_without_aborting(self):
        page = copy.deepcopy(self.index.overview("polyglot-10"))
        row = next(row for row in page["rows"] if "budget4096" in row["run_id"])
        row["run_id"] = "example-budget0"
        row["reasoning_budget"] = 0
        row["label"] = "Example · max 8K · reasoning budget 0"
        row["record"]["server"]["launch"].pop("reasoning_budget", None)

        html = render_overview(self.index, page, "set=polyglot-10")

        self.assertNotIn("reason 0", html)
        self.assertNotIn("differs from resident", html)

    def test_overview_renders_reasoning_budget_and_concurrency_chips(self):
        page = copy.deepcopy(self.index.overview("polyglot-10"))
        row = next(row for row in page["rows"] if "budget4096" in row["run_id"])
        row["reasoning_budget"] = 8192
        row["record"]["server"]["launch"].update({"reasoning_budget": 8192, "slots": 2})
        row["display_settings"]["concurrency"] = 2

        html = render_overview(self.index, page, "set=polyglot-10")

        self.assertIn("reason 8K", html)
        self.assertIn("2 slots", html)
        self.assertIn("conc 2", html)

    def test_overview_headline_does_not_infer_equal_rates_from_speed(self):
        page = copy.deepcopy(self.index.overview("polyglot-10"))
        qwen = next(row for row in page["rows"] if "Qwen4" in row["label"])
        qwen["verdict"]["direction"] = "a_better"

        html = render_overview(self.index, page, "set=polyglot-10")

        self.assertNotIn("Qwen4 setups score about the same", html)

    def test_reference_differences_report_the_shared_task_count(self):
        page = self.index.overview("polyglot-10")
        dirk = next(row for row in page["rows"] if "Dirk-Qwen3.8" in row["label"])

        self.assertEqual(dirk["verdict"]["shared_tasks"], 5)
        self.assertIn("5 tasks in common", render_overview(self.index, page, "set=polyglot-10"))

    def test_interval_strip_covers_full_paired_range_and_zero(self):
        strip = _interval_strip({"low": -1, "high": 1}, 1, ruler=True)

        self.assertIn('left:0.00%;width:100.00%', strip)
        self.assertIn('left:100.00%', strip)
        self.assertIn("+50 pts", strip)
        self.assertIn("<b>0</b>", strip)

    def test_overview_preserves_token_order_inside_comparison_groups(self):
        page = self.index.overview("polyglot-10", sort="tokens")
        expected = [row["run_id"] for row in page["rows"] if row.get("comparison_group") == "not_separated"]

        html = render_overview(self.index, page, "set=polyglot-10&sort=tokens")
        positions = [html.index(label) for label in expected]

        self.assertEqual(positions, sorted(positions))

    def test_attempt_collapses_logs_marks_current_and_states_token_limit(self):
        record = next(iter(self.index.task_runs.values()))
        page = self.index.attempt(record["run_id"], 1)
        page["attempt"]["max_tokens"] = 8192
        page["attempt"]["metrics"] = {
            **page["attempt"].get("metrics", {}),
            "generated_tokens": 7341,
        }

        html = render_attempt(self.index, page, "")

        self.assertNotIn("<details open>", html)
        self.assertIn("Tokens generated 7,341 total; 8,192 max per request", html)
        self.assertIn('class="btn current"', html)
        self.assertIn("overflow-wrap:anywhere", html)

    def test_compare_refuses_cross_machine_model_verdicts(self):
        records = []
        for number, machine_id in enumerate(("machine-a", "machine-b")):
            records.append(adapt_result({
                "record_type": "suite_summary",
                "run_id": f"compare-machine-{number}",
                "model": f"model-{number}",
                "machine_id": machine_id,
                "server": {"alias": f"model-{number}"},
                "settings": {},
                "tasks": [{
                    "task": f"task-{task}",
                    "passes": 1,
                    "attempts": 1,
                    "mean_wall_seconds": 1.0,
                } for task in range(5)],
                "task_set": {"id": "cross-machine", "version": "v1"},
            }, f"compare-machine-{number}.json", machine_id=machine_id))
        index = ViewerIndex(records, {"failed": 0, "files": []}, machines={}, repo_root=Path("."))

        page = index.compare(records[0]["setup"]["id"], records[1]["setup"]["id"], "cross-machine")
        html = render_compare(index, page, "set=cross-machine")

        self.assertEqual(page["status"], "different_machines")
        self.assertIsNone(page["verdict"])
        self.assertIn("different machines", html)

    def test_setup_row_ids_do_not_collapse_distinct_machine_ids(self):
        records = []
        for number, machine_id in enumerate(("personal-4060ti", "personal_4060ti")):
            records.append(adapt_result({
                "record_type": "suite_summary",
                "run_id": f"machine-slug-{number}",
                "model": "same/model:Q4_K_M",
                "machine_id": machine_id,
                "server": {"alias": "same", "n_ctx": 8192, "total_slots": 1},
                "settings": {"max_tokens": 100, "timeout_seconds": 10},
                "tasks": [{"task": f"task-{task}", "passes": 1, "attempts": 1} for task in range(5)],
                "task_set": {"id": "machine-slugs", "version": "v1"},
            }, f"machine-slug-{number}.json", machine_id=machine_id))
        index = ViewerIndex(records, {"failed": 0, "files": []}, machines={}, repo_root=Path("."))

        rows = index.overview("machine-slugs")["rows"]

        self.assertNotEqual(rows[0]["row_id"], rows[1]["row_id"])

    def test_overview_keeps_same_setup_on_different_machines(self):
        records = []
        for machine_id, finished_at in (
            ("personal-4060ti", "2026-01-01T00:00:00Z"),
            ("apple-m6-mac-mini-24gb", "2026-01-02T00:00:00Z"),
        ):
            records.append(adapt_result({
                "record_type": "suite_summary",
                "run_id": machine_id,
                "model": "same/model:Q4_K_M",
                "machine_id": machine_id,
                "server": {"alias": "same", "n_ctx": 8192, "total_slots": 1},
                "settings": {"max_tokens": 100, "timeout_seconds": 10},
                "started_at": finished_at,
                "finished_at": finished_at,
                "tasks": [{"task": f"task-{number}", "passes": 1, "attempts": 1} for number in range(5)],
                "task_set": {"id": "two-machines", "version": "v1"},
            }, f"{machine_id}.json", machine_id=machine_id))
        index = ViewerIndex(
            records,
            {"failed": 0, "files": []},
            machines={},
            repo_root=Path("."),
            resident_setup_id=records[0]["setup"]["id"],
        )

        page = index.overview("two-machines")

        self.assertEqual(page["status"], "resident_ambiguous")
        self.assertIsNone(page["resident"])
        self.assertEqual(len(page["rows"]), 2)
        self.assertEqual({row["machine_id"] for row in page["rows"]}, {record["machine_id"] for record in records})
        self.assertNotEqual(page["rows"][0]["setup_slug"], page["rows"][1]["setup_slug"])
        self.assertNotEqual(page["rows"][0]["label"], page["rows"][1]["label"])

    def test_overview_does_not_compare_without_five_shared_tasks(self):
        records = []
        task_names = (("a", "b", "c", "d", "e"), ("a", "b", "c", "d", "f"))
        for number, (model, names) in enumerate(zip(("resident/model", "other/model"), task_names)):
            records.append(adapt_result({
                "record_type": "suite_summary",
                "run_id": f"coverage-{number}",
                "model": model,
                "machine_id": "personal-4060ti",
                "server": {"alias": model, "n_ctx": 8192, "total_slots": 1},
                "settings": {"max_tokens": 100, "timeout_seconds": 10},
                "tasks": [{"task": task, "passes": 1, "attempts": 1} for task in names],
                "task_set": {"id": "coverage", "version": "v1"},
            }, f"coverage-{number}.json"))
        index = ViewerIndex(
            records,
            {"failed": 0, "files": []},
            machines={},
            repo_root=Path("."),
            resident_setup_id=records[0]["setup"]["id"],
        )

        page = index.overview("coverage")
        other = next(row for row in page["rows"] if not row["is_resident"])

        self.assertIsNone(other["verdict"])
        self.assertEqual(other["comparison_group"], "not_compared")
        self.assertEqual(other["comparison_unknown_reason"], "fewer than five shared tasks")

        disjoint = []
        for number, names in enumerate((("x", "y"), ("m", "n"))):
            disjoint.append(adapt_result({
                "record_type": "suite_summary",
                "run_id": f"disjoint-{number}",
                "model": f"model-{number}",
                "machine_id": "personal-4060ti",
                "server": {"alias": f"model-{number}", "n_ctx": 8192, "total_slots": 1},
                "settings": {"max_tokens": 100, "timeout_seconds": 10},
                "tasks": [{"task": task, "passes": 1, "attempts": 1} for task in names],
                "task_set": {"id": "disjoint", "version": "v1"},
            }, f"disjoint-{number}.json"))
        disjoint_index = ViewerIndex(
            disjoint,
            {"failed": 0, "files": []},
            machines={},
            repo_root=Path("."),
            resident_setup_id=disjoint[0]["setup"]["id"],
        )

        disjoint_page = disjoint_index.overview("disjoint")
        self.assertTrue(all(row["verdict"] is None for row in disjoint_page["rows"]))

    def test_overview_token_sort_uses_displayed_mean(self):
        records = []
        for number, (model, generated_tokens, attempts) in enumerate((
            ("higher-mean/model", 20, 1),
            ("higher-total/model", 40, 3),
        )):
            records.append(adapt_result({
                "record_type": "suite_summary",
                "run_id": f"token-order-{number}",
                "model": model,
                "machine_id": "personal-4060ti",
                "server": {"alias": model, "n_ctx": 8192, "total_slots": 1},
                "settings": {"max_tokens": 100, "timeout_seconds": 10},
                "tasks": [{"task": f"task-{task}", "passes": 1, "attempts": attempts, "generated_tokens": generated_tokens} for task in range(5)],
                "task_set": {"id": "token-order", "version": "v1"},
            }, f"token-order-{number}.json"))
        index = ViewerIndex(
            records,
            {"failed": 0, "files": []},
            machines={},
            repo_root=Path("."),
            resident_setup_id=records[0]["setup"]["id"],
        )

        rows = index.overview("token-order", sort="tokens")["rows"]

        self.assertEqual([row["mean_generated_tokens"] for row in rows], [13, 20])

    def test_overview_and_compare_do_not_mix_task_sets_or_versions(self):
        records = []
        for run_id, model, set_id, version in (
            ("20260101-a", "old/model", "versioned", "old"),
            ("20260102-b", "new/model", "versioned", "new"),
            ("20260103-c", "other/model", "other-set", "new"),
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
                "task_set": {"id": set_id, "version": version},
            }, f"{run_id}.json"))
        index = ViewerIndex(records, {"failed": 0, "files": []}, machines={}, repo_root=Path("."))

        default_page = index.overview("versioned")
        old_page = index.overview("versioned", version="old")

        self.assertEqual([row["run_id"] for row in default_page["rows"]], ["20260102-b"])
        self.assertEqual([row["run_id"] for row in old_page["rows"]], ["20260101-a"])
        for other in (records[0], records[2]):
            with self.assertRaises(ViewerLookupError):
                index.compare(other["setup"]["id"], records[1]["setup"]["id"], "versioned")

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
