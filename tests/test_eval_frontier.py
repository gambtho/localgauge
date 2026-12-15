import hashlib
import json
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals import run_frontier_task, run_task
from evals.run_frontier_task import (
    _stop_process,
    _verify,
    extract_pi_metrics,
    load_frontier_subset,
    validate_frontier_fixture,
)
from evals.sandbox import SandboxPaths
from evals.task import FixtureSpec, load_fixture_spec


class FrontierSubsetTests(unittest.TestCase):
    def test_rejects_fixture_outside_approved_subset_before_a_request(self):
        with self.assertRaisesRegex(ValueError, "approved frontier subset"):
            validate_frontier_fixture(Path("evals/tasks/polyglot/python-pig-latin"))

    def test_accepts_real_task_directory_as_equivalent_to_approved_manifest(self):
        path = validate_frontier_fixture(Path("evals/tasks/real/bugfix-dhlisting-json"))

        self.assertEqual(path.name, "task.json")

    def test_fixed_subset_has_exactly_the_approved_eight_tasks(self):
        tasks = load_frontier_subset()

        self.assertEqual(tasks, (
            "evals/tasks/polyglot/go-robot-simulator",
            "evals/tasks/polyglot/python-bowling",
            "evals/tasks/polyglot/python-two-bucket",
            "evals/tasks/polyglot/go-octal",
            "evals/tasks/real/bugfix-dhlisting-json/task.json",
            "evals/tasks/real/testgen-intelligence-json/task.json",
            "evals/tasks/real/review-config-default-port/task.json",
            "evals/tasks/real/recover-migration-index/task.json",
        ))


class FrontierTaskSetTests(unittest.TestCase):
    def test_new_records_keep_the_legacy_default_and_stamp_explicit_sets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "set.json"
            path.write_text(json.dumps({"schema_version": 1, "id": "fixture-calibration", "selection_reason": "Fixture",
                                        "tasks": ["evals/tasks/polyglot/go-poker"]}))
            process = mock.Mock(returncode=0, communicate=mock.Mock(return_value=("", "")))

            def prepare(_fixture, _spec, destination, _cache):
                destination.mkdir()
                return None, destination, None

            for selector, identity in (
                (["--fixture", "evals/tasks/real/bugfix-dhlisting-json"],
                 {"id": "frontier-subset-8", "version": "632d3a7519c7436892899963729eddcf7c9cecca3c06d3f1b3bd3e63dd68e634"}),
                (["--fixture", "evals/tasks/polyglot/go-octal"],
                 {"id": "polyglot-10", "version": "7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f"}),
                (["--task-set", str(path), "--task", "go-poker"],
                 {"id": "fixture-calibration", "version": hashlib.sha256(path.read_bytes()).hexdigest()}),
            ):
                with self.subTest(selector=selector):
                    output = Path(tempfile.mkdtemp(dir=root))
                    args = run_frontier_task.parser().parse_args([
                        *selector, "--model", "example/model", "--scratch-dir", str(root), "--output-dir", str(output),
                    ])
                    with mock.patch.object(run_frontier_task.subprocess, "Popen", return_value=process) as launch, \
                         mock.patch.object(run_frontier_task, "_prepare_task", side_effect=prepare), \
                         mock.patch.object(run_frontier_task, "_verify", return_value={"pass": True, "failing_criteria": []}), \
                         mock.patch.object(run_frontier_task, "_stop_process"), mock.patch("builtins.print"):
                        self.assertEqual(run_frontier_task.run_one(args), 0)
                    launch.assert_called_once()
                    self.assertEqual(launch.call_args.kwargs["stdin"], subprocess.DEVNULL)
                    record, = output.glob("*.json")
                    self.assertEqual(json.loads(record.read_text())["task_set"], identity)

    def test_invalid_set_and_nonmember_fail_before_launch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "set.json"
            for tasks, selector, error in (
                (["evals/tasks/polyglot/go-poker"], ["--task", "go-octal"], "not in the selected task set"),
                (["evals/tasks/polyglot/go-poker"], ["--fixture", "evals/tasks/polyglot/go-octal"], "outside the selected task set"),
                (["evals/tasks/polyglot/go-poker", "evals/tasks/not-found"], ["--task", "go-poker"], "unknown task"),
            ):
                with self.subTest(tasks=tasks, selector=selector):
                    path.write_text(json.dumps({"schema_version": 1, "id": "fixture-calibration",
                                                "selection_reason": "Fixture", "tasks": tasks}))
                    args = run_frontier_task.parser().parse_args([
                        *selector, "--task-set", str(path), "--model", "example/model", "--scratch-dir", str(root),
                        "--output-dir", str(root / "out"),
                    ])
                    with mock.patch.object(run_frontier_task.subprocess, "Popen") as launch, \
                         self.assertRaisesRegex(ValueError, error):
                        run_frontier_task.run_one(args)
                    launch.assert_not_called()
                    self.assertFalse((root / "out").exists())


class FrontierProcessTests(unittest.TestCase):
    def test_stop_process_reaps_a_live_process_group(self):
        process = mock.Mock(pid=1234)
        process.poll.return_value = None
        with mock.patch("evals.run_frontier_task.os.killpg") as kill, \
             mock.patch("evals.run_frontier_task.signal.SIGKILL", 9):
            _stop_process(process)

        kill.assert_called_once_with(1234, 9)
        process.communicate.assert_called_once_with(timeout=5)

    def test_stop_process_targets_surviving_children_after_leader_exit(self):
        process = mock.Mock(pid=1234)
        process.poll.return_value = 0
        with mock.patch("evals.run_frontier_task.os.killpg") as kill:
            _stop_process(process)

        kill.assert_called_once_with(1234, signal.SIGKILL)

    def test_stop_process_never_blocks_result_cleanup_after_kill(self):
        process = mock.Mock(pid=1234)
        process.poll.return_value = None
        process.communicate.side_effect = subprocess.TimeoutExpired("pi", 5)
        with mock.patch("evals.run_frontier_task.os.killpg"):
            _stop_process(process)


class FrontierVerificationTests(unittest.TestCase):
    def test_both_legacy_verifiers_reject_explicit_empty_test_command(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = root / "fixture"
            state = root / "state"
            fixture.mkdir()
            state.mkdir()
            (fixture / "TASK.md").write_text("Fix it.\n")
            solution = fixture / "solution.go"
            solution.write_text("original\n")
            acceptance = fixture / "acceptance.json"
            metadata = {"name": "sample", "allowed_paths": [solution.name], "test_paths": []}
            acceptance.write_text(json.dumps(metadata))
            self.assertEqual(load_fixture_spec(fixture).test_command, ("go", "test", "./..."))
            acceptance.write_text(json.dumps({**metadata, "test_command": []}))
            spec = load_fixture_spec(fixture)
            self.assertEqual(spec.test_command, ())
            solution.write_text("changed\n")
            paths = SandboxPaths(bwrap=root / "bwrap", profile_dir=root, bench_dir=root, pi_release=root,
                                 node_root=root, go_root=root, python_root=root)
            verifiers = {
                "run_task": lambda: run_task.verify_submission(
                    spec, fixture, state, prepared=None, module_cache=None, tool_executions=(), paths=paths,
                ),
                "run_frontier_task": lambda: _verify(spec, None, fixture, None, state, []),
            }
            for runner, verify in verifiers.items():
                with self.subTest(runner=runner), \
                     mock.patch.object(SandboxPaths, "from_repo", return_value=paths), \
                     mock.patch("evals.task._run_bounded", return_value=(0, "", "", False)) as test, \
                     mock.patch("evals.task.subprocess.run", return_value=mock.Mock(stdout="")) as git:
                    with self.assertRaisesRegex(ValueError, "inner_command must be a non-empty string command"):
                        verify()
                    test.assert_not_called()
                    git.assert_not_called()

    def test_polyglot_git_evidence_commands_are_sandboxed(self):
        spec = FixtureSpec(
            name="sample", task="fix", language="go", test_command=("go", "test", "./..."),
            allowed_paths=(), test_paths=(), test_sha256={}, file_snapshot={},
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            attempt = root / "attempt"
            state = root / "state"
            attempt.mkdir()
            state.mkdir()
            with mock.patch("evals.run_frontier_task.SandboxPaths.from_repo", return_value=mock.Mock()), \
                 mock.patch("evals.run_frontier_task.build_bwrap_command",
                            side_effect=lambda *a, **kw: ["bwrap", str(state), "--", *kw["inner_command"]]) as build, \
                 mock.patch("evals.task._run_bounded", return_value=(0, "", "", False)) as test, \
                 mock.patch("evals.task.subprocess.run", return_value=mock.Mock(stdout="")) as git:
                result = _verify(spec, None, attempt, None, state, [])

        self.assertEqual(build.call_count, 3)
        prefix = ["bwrap", str(state), "--"]
        self.assertEqual(test.call_args.args[0], [*prefix, *spec.test_command])
        diff, stat = [call.args[0] for call in git.call_args_list]
        self.assertEqual(diff[:3], prefix)
        self.assertEqual(stat[:3], prefix)
        self.assertEqual(diff[-3:], ["--binary", "HEAD", "--"])
        self.assertEqual(stat[-3:], ["--stat", "HEAD", "--"])
        self.assertEqual(result["test"]["command"], list(spec.test_command))


class FrontierMetricsTests(unittest.TestCase):
    def test_extracts_usage_retries_and_tool_calls_from_pi_events(self):
        events = [
            {"type": "message_end", "message": {"role": "assistant", "usage": {
                "input": 100, "output": 40, "cacheRead": 20, "cacheWrite": 5,
                "totalTokens": 140, "cost": {"total": 0},
                "reasoning": 12,
            }}},
            {"type": "tool_execution_start", "toolCallId": "one", "toolName": "bash", "args": {"command": "go test ./..."}},
            {"type": "tool_execution_end", "toolCallId": "one", "isError": True},
            {"type": "auto_retry_start", "attempt": 1, "maxAttempts": 3, "delayMs": 10, "errorMessage": "temporary"},
            {"type": "auto_retry_end", "success": True, "attempt": 2},
            {"type": "agent_settled", "aborted": False},
        ]

        metrics = extract_pi_metrics(events, elapsed_wall_seconds=2.345)

        self.assertEqual(metrics["input_tokens"], 100)
        self.assertEqual(metrics["output_tokens"], 40)
        self.assertEqual(metrics["reasoning_tokens"], 12)
        self.assertEqual(metrics["cache_read_tokens"], 20)
        self.assertEqual(metrics["cache_write_tokens"], 5)
        self.assertEqual(metrics["requests"], 1)
        self.assertEqual(metrics["tool_calls"], 1)
        self.assertEqual(metrics["tool_errors"], 1)
        self.assertEqual(metrics["retries"], 1)
        self.assertEqual(metrics["wall_seconds"], 2.345)
        self.assertFalse(metrics["needed_intervention"])

    def test_compaction_usage_counts_and_missing_compaction_usage_marks_partial(self):
        events = [{"type": "message_end", "message": {"role": "assistant", "usage": {"input": 5, "output": 2}}},
                  {"type": "compaction_end", "result": {"usage": {"input": 7, "output": 4, "cacheRead": 3}}}]
        metrics = extract_pi_metrics(events, elapsed_wall_seconds=1)
        self.assertEqual((metrics["requests"], metrics["input_tokens"], metrics["output_tokens"], metrics["cache_read_tokens"]),
                         (2, 12, 6, 3))
        self.assertFalse(metrics["usage_partial"])
        events[-1]["result"] = None
        metrics = extract_pi_metrics(events, elapsed_wall_seconds=1)
        self.assertEqual((metrics["requests"], metrics["input_tokens"], metrics["output_tokens"]), (2, 5, 2))
        self.assertTrue(metrics["usage_partial"])

    def test_normalizes_jsonl_strings_before_counting_retries_and_errors(self):
        metrics = extract_pi_metrics([
            '{"type":"auto_retry_start","attempt":1}',
            '{"type":"auto_retry_end","success":false,"finalError":"temporary failure"}',
            '{"type":"extension_error","error":"extension failed"}',
            '{"type":"agent_settled","aborted":false}',
        ], elapsed_wall_seconds=0.5)

        self.assertEqual(metrics["retries"], 1)
        self.assertIn("temporary failure", metrics["errors"])
        self.assertIn("extension failed", metrics["errors"])

    def test_marks_connection_failures_without_inventing_usage(self):
        events = [
            {"type": "auto_retry_end", "success": False, "finalError": "OAuth refresh failed"},
            {"type": "agent_settled", "aborted": True},
        ]

        metrics = extract_pi_metrics(events, elapsed_wall_seconds=0.5)

        self.assertTrue(metrics["needed_intervention"])
        self.assertIn("OAuth refresh failed", metrics["errors"])
        self.assertIsNone(metrics["input_tokens"])


if __name__ == "__main__":
    unittest.main()
