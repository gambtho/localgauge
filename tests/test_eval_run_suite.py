import argparse
import json
import tempfile
import unittest
from pathlib import Path

from evals.run_suite import (
    default_output_dir,
    discover_fixtures,
    load_suite_metadata,
    parser,
    run,
)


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
            "server": {"n_ctx": args.context_window},
            "settings": {
                "attempts": args.attempts,
                "max_tokens": args.max_tokens,
                "timeout_seconds": args.timeout_seconds,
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
    def test_output_directory_defaults_to_timestamped_model_run(self):
        output = default_output_dir("owner/model:Q4", now="2026-12-02T03:04:05+00:00")

        self.assertEqual(output, Path("results/runs/20261202T030405Z-owner-model-Q4"))

    def test_help_exposes_required_options(self):
        help_text = parser().format_help()

        for option in ("--base-url", "--model", "--attempts", "--max-tokens", "--timeout-seconds", "--context-window", "--output-dir", "--resume"):
            with self.subTest(option=option):
                self.assertIn(option, help_text)


if __name__ == "__main__":
    unittest.main()
