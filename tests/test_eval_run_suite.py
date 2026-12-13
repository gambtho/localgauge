import argparse
import io
import json
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from evals.run_suite import (
    REPO_ROOT,
    default_output_dir,
    discover_fixtures,
    load_suite_metadata,
    main,
    parser,
    run,
)
from evals.run_task import make_result_portable
from evals.schema2 import adapt_result


class SuiteMetadataTests(unittest.TestCase):
    def test_discovers_every_polyglot_fixture_in_stable_order(self):
        fixtures = discover_fixtures()

        self.assertEqual(len(fixtures), 10)
        self.assertEqual(fixtures[0].name, "go-alphametics")
        self.assertEqual(fixtures[-1].name, "python-zipper")

    def test_loads_commit_and_seed_from_fixture_metadata(self):
        metadata = load_suite_metadata(discover_fixtures())

        self.assertEqual(metadata["benchmark_commit"], "7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f")
        self.assertEqual(metadata["selection_seed"], 20261130)

    def test_loads_metadata_for_all_real_tasks(self):
        fixtures = sorted(Path("evals/tasks/real").glob("*/task.json"))

        metadata = load_suite_metadata(fixtures)

        self.assertEqual(metadata["task_set_id"], "real-tasks")
        self.assertEqual(metadata["benchmark_commit"], metadata["task_set_version"])
        self.assertEqual(len(metadata["task_names"]), len(fixtures))
        self.assertIn("recover-migration-index", metadata["task_names"])
        self.assertIn("toml-local-times", metadata["task_names"])

    def test_real_suite_version_changes_when_referenced_task_assets_change(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task = root / "real-task"
            task.mkdir()
            (task / "TASK.md").write_text("First prompt\n")
            (task / "hidden.patch").write_text("first patch\n")
            (task / "reference.patch").write_text("reference\n")
            (task / "task.json").write_text(json.dumps({
                "schema_version": 1,
                "name": "real-task",
                "prompt_file": "TASK.md",
                "patches": {"hidden": "hidden.patch", "reference": "reference.patch"},
            }))
            with mock.patch("evals.run_suite.REAL_TASKS_ROOT", root):
                before = load_suite_metadata([task / "task.json"])["task_set_version"]
                (task / "TASK.md").write_text("Second prompt\n")
                after = load_suite_metadata([task / "task.json"])["task_set_version"]

            self.assertNotEqual(before, after)

    def test_rejects_a_fixture_with_conflicting_source_commit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = root / "task"
            fixture.mkdir()
            (fixture / "TASK.md").write_text("Fix it\n")
            (fixture / "acceptance.json").write_text(json.dumps({
                "name": "task",
                "language": "python",
                "test_paths": [],
                "allowed_paths": [],
                "source": {"commit": "different"},
            }))
            metadata_path = root / "metadata.json"
            metadata_path.write_text(json.dumps({
                "schema_version": 1,
                "benchmark_commit": "expected",
                "selection_seed": 7,
            }))

            with self.assertRaisesRegex(ValueError, "source commit"):
                load_suite_metadata([fixture], metadata_path=metadata_path)


class SuiteRunnerTests(unittest.TestCase):
    def _args(self, output_dir: Path, *, resume: bool = False) -> argparse.Namespace:
        args = parser().parse_args([
            "evals/tasks/polyglot/go-alphametics",
            "evals/tasks/polyglot/python-zipper",
            "--base-url", "http://127.0.0.1:9999/v1",
            "--model", "owner/model:Q4",
            "--attempts", "2",
            "--max-tokens", "8192",
            "--timeout-seconds", "321",
            "--context-window", "32768",
            "--output-dir", str(output_dir),
        ])
        args.resume = resume
        return args

    @staticmethod
    def _fake_task_result(args: argparse.Namespace) -> int:
        fixture = Path(args.fixture)
        document = {
            "task": fixture.name,
            "language": "go" if fixture.name.startswith("go-") else "python",
            "fixture": str(fixture),
            "base_url": args.base_url,
            "model": args.model,
            "server": {
                "n_ctx": args.context_window,
                "total_slots": getattr(args, "concurrency", 1),
                "command": getattr(args, "server_command", None),
            },
            "settings": {
                "attempts": args.attempts,
                "max_tokens": args.max_tokens,
                "timeout_seconds": args.timeout_seconds,
                **({"concurrency": args.concurrency} if getattr(args, "concurrency", 1) > 1 else {}),
            },
            "attempts": [
                {"attempt": number, "pass": True, "elapsed_wall_seconds": 1.0}
                for number in range(1, args.attempts + 1)
            ],
            "aborted": None,
        }
        Path(args.output_dir).mkdir(parents=True, exist_ok=True)
        (Path(args.output_dir) / f"{fixture.name}.json").write_text(json.dumps(document))
        return 0

    def test_forwards_runner_settings_and_writes_suite_outputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary) / "run"
            seen = []

            def evaluator(args):
                seen.append(args)
                return self._fake_task_result(args)

            exit_code = run(self._args(output_dir), evaluator=evaluator)

            self.assertEqual(exit_code, 0)
            self.assertEqual([Path(item.fixture).name for item in seen], ["go-alphametics", "python-zipper"])
            for item in seen:
                self.assertEqual(item.base_url, "http://127.0.0.1:9999/v1")
                self.assertEqual(item.model, "owner/model:Q4")
                self.assertEqual(
                    (item.attempts, item.max_tokens, item.timeout_seconds, item.context_window),
                    (2, 8192, 321, 32768),
                )
            self.assertTrue((output_dir / "summary.json").is_file())
            self.assertTrue((output_dir / "summary.md").is_file())
            manifest = json.loads((output_dir / "suite-run.json").read_text())
            self.assertEqual(len(manifest["completed_results"]), 2)
            summary = json.loads((output_dir / "summary.json").read_text())
            self.assertEqual(summary["schema_version"], 2)
            self.assertEqual(summary["record_type"], "suite_summary")
            self.assertEqual(summary["setup"]["model"], "owner/model:Q4")
            self.assertEqual(summary["task_set"], {
                "id": "polyglot-10",
                "version": "7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f",
            })

    def test_real_repository_set_writes_a_real_tasks_summary(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary) / "run"
            fixtures = sorted(Path("evals/tasks/real").glob("*/task.json"))[:2]
            args = parser().parse_args([
                *(str(path) for path in fixtures),
                "--base-url", "http://127.0.0.1:9999/v1",
                "--model", "owner/model:Q4",
                "--attempts", "3",
                "--max-tokens", "8192",
                "--timeout-seconds", "900",
                "--context-window", "32768",
                "--output-dir", str(output_dir),
            ])

            self.assertEqual(run(args, evaluator=self._fake_task_result), 0)
            summary = json.loads((output_dir / "summary.json").read_text())

            self.assertEqual(summary["task_set"]["id"], "real-tasks")
            self.assertTrue(summary["task_set"]["version"])
            self.assertEqual(summary["task_count"], 2)
            self.assertIn("started_at", summary)
            self.assertIn("finished_at", summary)

    def test_parallel_run_rejects_incomplete_completed_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary) / "run"
            args = self._args(output_dir)
            args.concurrency = 2

            with mock.patch("evals.run_suite.ensure_slot_available"):
                exit_code = run(args, evaluator=lambda _args: 0)

            self.assertEqual(exit_code, 1)

    def test_parallel_run_is_bounded_and_forwards_owned_slot_budget(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary) / "run"
            args = self._args(output_dir)
            args.concurrency = 2
            active = 0
            peak = 0
            lock = threading.Lock()
            seen = []

            def evaluator(task_args):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                    seen.append((Path(task_args.fixture).name, task_args.concurrency, task_args._skip_slot_check))
                time.sleep(0.03)
                result = self._fake_task_result(task_args)
                with lock:
                    active -= 1
                return result

            with mock.patch("evals.run_suite.ensure_slot_available", create=True) as preflight:
                exit_code = run(args, evaluator=evaluator)

            self.assertEqual(exit_code, 0)
            self.assertEqual(peak, 2)
            self.assertEqual(seen, [
                ("go-alphametics", 2, True),
                ("python-zipper", 2, True),
            ])
            self.assertGreaterEqual(preflight.call_count, 1)
            for call in preflight.call_args_list:
                self.assertEqual(call.kwargs["required_slots"], 2)
                self.assertTrue(call.kwargs["fail_closed"])
            manifest = json.loads((output_dir / "suite-run.json").read_text())
            self.assertEqual(manifest["settings"]["concurrency"], 2)
            summary = json.loads((output_dir / "summary.json").read_text())
            serial_dir = Path(temporary) / "serial"
            self.assertEqual(run(self._args(serial_dir), evaluator=self._fake_task_result), 0)
            serial = json.loads((serial_dir / "summary.json").read_text())
            self.assertNotEqual(summary["setup"]["id"], serial["setup"]["id"])
            self.assertEqual(summary["server"]["launch"]["concurrency"], 2)

    def test_summary_preserves_member_launch_facts_when_adapted_again(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary) / "run"
            args = self._args(output_dir)
            args.server_command = (
                "llama serve -hf owner/model:Q4 --ctx-size 32768 --parallel 1 "
                "--n-cpu-moe 5 --batch-size 2048 --ubatch-size 64 --flash-attn on"
            )

            def evaluator(task_args):
                status = self._fake_task_result(task_args)
                result_path = Path(task_args.output_dir) / f"{Path(task_args.fixture).name}.json"
                document = json.loads(result_path.read_text())
                adapted = adapt_result(
                    document,
                    result_path,
                    server_command=task_args.server_command,
                )
                (adapted.get("server") or {}).pop("command", None)
                result_path.write_text(json.dumps(adapted))
                return status

            self.assertEqual(run(args, evaluator=evaluator), 0)
            summary = json.loads((output_dir / "summary.json").read_text())

            self.assertEqual(summary["server"]["launch"]["cpu_moe"], 5)
            self.assertEqual(summary["server"]["launch"]["batch"], 2048)
            self.assertEqual(summary["server"]["launch"]["ubatch"], 64)
            self.assertTrue(summary["server"]["launch"]["flash_attention"])

    def test_parallel_interrupt_cancels_worker_control_and_waits_for_cleanup(self):
        with self.subTest("during admission"):
            with tempfile.TemporaryDirectory() as temporary:
                output_dir = Path(temporary) / "run"
                args = self._args(output_dir)
                args.concurrency = 2

                with mock.patch(
                    "evals.run_suite.ensure_slot_available",
                    side_effect=[None, KeyboardInterrupt],
                ):
                    exit_code = run(args, evaluator=lambda _args: 0)

                self.assertEqual(exit_code, 130)

        with self.subTest("during worker wait"):
            with tempfile.TemporaryDirectory() as temporary:
                output_dir = Path(temporary) / "run"
                args = self._args(output_dir)
                args.concurrency = 2
                started = threading.Event()
                finished = threading.Event()

                def evaluator(task_args):
                    started.set()
                    task_args._run_control.cancelled.wait(0.25)
                    finished.set()
                    return 0

                with mock.patch("evals.run_suite.ensure_slot_available"), \
                     mock.patch(
                         "evals.run_suite.wait",
                         side_effect=[KeyboardInterrupt, (set(), set())],
                     ):
                    exit_code = run(args, evaluator=evaluator)

                self.assertEqual(exit_code, 130)
                self.assertTrue(started.is_set())
                self.assertTrue(finished.is_set())

    def test_resume_rejects_concurrency_mismatch(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary) / "run"
            concurrent = self._args(output_dir)
            concurrent.concurrency = 2
            with mock.patch("evals.run_suite.ensure_slot_available", create=True):
                self.assertEqual(run(concurrent, evaluator=self._fake_task_result), 0)

            serial = self._args(output_dir, resume=True)
            with self.assertRaisesRegex(ValueError, "resume settings"):
                run(serial, evaluator=lambda args: self.fail("changed concurrency reran"))

    def test_frozen_eight_task_subset_has_distinct_identity_at_concurrency_one(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary) / "run"
            fixtures = [
                "evals/tasks/polyglot/go-alphametics",
                "evals/tasks/polyglot/go-octal",
                "evals/tasks/polyglot/go-paasio",
                "evals/tasks/polyglot/go-poker",
                "evals/tasks/polyglot/python-list-ops",
                "evals/tasks/polyglot/python-pig-latin",
                "evals/tasks/polyglot/python-two-bucket",
                "evals/tasks/polyglot/python-zipper",
            ]
            args = parser().parse_args([
                *fixtures,
                "--attempts", "1",
                "--max-tokens", "8192",
                "--timeout-seconds", "900",
                "--context-window", "32768",
                "--output-dir", str(output_dir),
            ])
            self.assertEqual(run(args, evaluator=self._fake_task_result), 0)
            summary = json.loads((output_dir / "summary.json").read_text())
            self.assertEqual(summary["task_set"]["id"], "polyglot-8-concurrency")
            self.assertNotEqual(
                summary["task_set"]["version"],
                "7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f",
            )

    def test_resume_skips_finished_tasks_and_rejects_changed_settings(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary) / "run"
            self.assertEqual(run(self._args(output_dir), evaluator=self._fake_task_result), 0)

            resumed = self._args(output_dir, resume=True)
            resumed.model = "different/model"
            with self.assertRaisesRegex(ValueError, "resume settings"):
                run(resumed, evaluator=lambda args: self.fail("changed run must be rejected"))

            self.assertEqual(
                run(self._args(output_dir, resume=True), evaluator=lambda args: self.fail("completed task reran")),
                0,
            )

    def test_resume_matches_results_when_settings_come_from_config_and_detection(self):
        from evals import settings

        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / "config.json"
            config.write_text(json.dumps({
                "endpoint": {"base_url": "http://127.0.0.1:9999/v1", "context_window": 32768},
                "machine_id": "cfg-machine",
            }))
            environ = {"LOCALGAUGE_CONFIG": str(config)}
            served = lambda url, **_kwargs: {"data": [{"id": "owner/model:Q4"}]}
            output_dir = Path(temporary) / "run"

            def resolved_args(*extra: str) -> argparse.Namespace:
                args = parser().parse_args([
                    "evals/tasks/polyglot/go-alphametics",
                    "evals/tasks/polyglot/python-zipper",
                    "--attempts", "2",
                    "--output-dir", str(output_dir),
                    *extra,
                ])
                settings.apply(args, environ=environ, get_json=served)
                return args

            first = resolved_args()
            self.assertEqual((first.model, first.context_window, first.machine_id), ("owner/model:Q4", 32768, "cfg-machine"))
            self.assertEqual(run(first, evaluator=self._fake_task_result), 0)

            self.assertEqual(
                run(resolved_args("--resume"), evaluator=lambda args: self.fail("completed task reran")),
                0,
            )
            self.assertEqual(
                run(
                    resolved_args("--resume", "--model", "owner/model:Q4", "--context-window", "32768"),
                    evaluator=lambda args: self.fail("completed task reran"),
                ),
                0,
            )

    def _portable_task_result(self, model_on_disk: str | None = None):
        """Write results the way run_task does: with home paths redacted."""

        def evaluator(args: argparse.Namespace) -> int:
            fixture = Path(args.fixture).resolve()
            args = argparse.Namespace(**{
                **vars(args),
                "fixture": str(fixture.relative_to(REPO_ROOT)),
                **({"model": model_on_disk} if model_on_disk is not None else {}),
            })
            self._fake_task_result(args)
            path = Path(args.output_dir) / f"{Path(args.fixture).name}.json"
            document = make_result_portable(
                json.loads(path.read_text()),
                repo_root=REPO_ROOT,
                scratch_root=Path(args.output_dir) / "scratch",
            )
            path.write_text(json.dumps(document))
            return 0

        return evaluator

    def test_home_path_model_counts_finished_tasks_and_runs_every_fixture(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary) / "run"
            args = self._args(output_dir)
            args.model = str(Path.home().resolve() / "models" / "model-Q4.gguf")
            seen = []
            portable = self._portable_task_result()

            def evaluator(task_args):
                seen.append(Path(task_args.fixture).name)
                return portable(task_args)

            self.assertEqual(run(args, evaluator=evaluator), 0)

            self.assertEqual(seen, ["go-alphametics", "python-zipper"])
            stored = json.loads((output_dir / "go-alphametics.json").read_text())
            self.assertEqual(stored["model"], "<home>/models/model-Q4.gguf")
            manifest = json.loads((output_dir / "suite-run.json").read_text())
            self.assertEqual(len(manifest["completed_results"]), 2)

            resumed = self._args(output_dir, resume=True)
            resumed.model = args.model
            self.assertEqual(
                run(resumed, evaluator=lambda task_args: self.fail("completed task reran")),
                0,
            )

    def test_home_path_model_still_rejects_results_from_another_model(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary) / "run"
            home = Path.home().resolve()
            args = self._args(output_dir)
            args.model = str(home / "models" / "model-Q4.gguf")
            seen = []
            other = self._portable_task_result(str(home / "models" / "other-Q8.gguf"))

            def evaluator(task_args):
                seen.append(Path(task_args.fixture).name)
                return other(task_args)

            self.assertEqual(run(args, evaluator=evaluator), 1)

            self.assertEqual(seen, ["go-alphametics"])
            manifest = json.loads((output_dir / "suite-run.json").read_text())
            self.assertEqual(manifest["completed_results"], {})

    def test_resume_ignores_unlisted_results_for_the_same_fixture(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary) / "run"
            self.assertEqual(run(self._args(output_dir), evaluator=self._fake_task_result), 0)
            fixture = Path("evals/tasks/polyglot/python-zipper")
            rogue = {
                "task": fixture.name,
                "language": "python",
                "fixture": str(fixture),
                "base_url": "http://127.0.0.1:9999/v1",
                "model": "owner/model:Q4",
                "server": {"n_ctx": 32768},
                "settings": {"attempts": 2, "max_tokens": 8192, "timeout_seconds": 321},
                "attempts": [{"attempt": 1, "pass": False}, {"attempt": 2, "pass": False}],
                "aborted": None,
            }
            (output_dir / "newer-python-zipper.json").write_text(json.dumps(rogue))

            self.assertEqual(
                run(self._args(output_dir, resume=True), evaluator=lambda args: self.fail("completed task reran")),
                0,
            )
            summary = json.loads((output_dir / "summary.json").read_text())
            self.assertTrue(all(row["task"] != "python-zipper" or row["result"] == "python-zipper.json" for row in summary["tasks"]))

    def test_resume_rejects_server_context_mismatch_when_autodetected(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary) / "run"
            args = self._args(output_dir)
            args.context_window = None
            self.assertEqual(run(args, evaluator=self._fake_task_result), 0)
            manifest_path = output_dir / "suite-run.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["resolved_context_window"] = 65536
            manifest_path.write_text(json.dumps(manifest))

            resumed = self._args(output_dir, resume=True)
            resumed.context_window = None
            with self.assertRaisesRegex(ValueError, "server context"):
                run(resumed, evaluator=lambda args: self.fail("mismatched context reran"))

    def test_main_reports_evaluator_runtime_error_as_suite_failure(self):
        stdout = io.StringIO()
        with mock.patch("sys.argv", ["evals.run_suite", "evals/tasks/polyglot/go-alphametics", "--model", "owner/model:Q4"]), \
             mock.patch.dict("os.environ", {"LOCALGAUGE_CONFIG": "/nonexistent/localgauge/config.json"}), \
             mock.patch("evals.run_suite.run", side_effect=RuntimeError("missing prerequisite")), \
             redirect_stdout(stdout):
            exit_code = main()

        self.assertEqual(exit_code, 2)
        self.assertIn("suite stopped: RuntimeError: missing prerequisite", stdout.getvalue())

    def test_ctrl_c_preserves_completed_results_and_partial_summary(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary) / "run"
            calls = 0

            def evaluator(args):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return self._fake_task_result(args)
                raise KeyboardInterrupt

            exit_code = run(self._args(output_dir), evaluator=evaluator)

            self.assertEqual(exit_code, 130)
            self.assertTrue((output_dir / "go-alphametics.json").is_file())
            summary = json.loads((output_dir / "summary.json").read_text())
            self.assertEqual(summary["task_count"], 1)
            manifest = json.loads((output_dir / "suite-run.json").read_text())
            self.assertEqual(manifest["interrupted_fixture"], "evals/tasks/polyglot/python-zipper")


class SuiteCliTests(unittest.TestCase):
    def test_defaults_match_published_budgets(self):
        args = parser().parse_args([])

        self.assertEqual(args.max_tokens, 8192)
        self.assertEqual(args.timeout_seconds, 900)

    def test_output_directory_defaults_to_timestamped_model_run(self):
        output = default_output_dir("owner/model:Q4", now="2026-12-02T03:04:05+00:00")

        self.assertEqual(output, Path("results/runs/20261202T030405Z-owner-model-Q4"))

    def test_help_exposes_required_options(self):
        help_text = parser().format_help()

        for option in ("--base-url", "--model", "--attempts", "--max-tokens", "--timeout-seconds", "--context-window", "--concurrency", "--output-dir", "--resume"):
            with self.subTest(option=option):
                self.assertIn(option, help_text)


if __name__ == "__main__":
    unittest.main()
