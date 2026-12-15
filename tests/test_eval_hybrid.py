import json
import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from evals.delegate import _git_environment, _safe_diff, _worker_prompt
from evals.real_tasks import RealTaskManifest, source_tree_snapshot
from evals.run_frontier_task import extract_pi_metrics
from evals.routes import load_builtin_route
from evals.run_hybrid import (
    HostedPhase,
    HybridTask,
    _attach_hosted_token_metrics,
    _commit_submission,
    _context_paths,
    _durable_write_json,
    _local_delegate,
    _phase_result,
    _prepare_task,
    _privacy_check,
    _review_acceptance_evidence,
    _run_hosted_phase,
    _run_mode_b,
    collect_host_context,
    derive_escalation,
    parse_review_findings,
    replay_submission,
)
from evals.task import FixtureSpec


class HostedUsageTests(unittest.TestCase):
    def test_missing_phase_request_or_core_counter_marks_attempt_partial(self):
        complete = {"type": "message_end", "message": {"role": "assistant", "usage": {"input": 5, "output": 3}}}
        for role in ("plan", "review"):
            for additional in ([], [{"type": "message_end", "message": {"role": "assistant"}}],
                               [{"type": "message_end", "message": {"role": "assistant", "usage": {"input": 0}}}]):
                with self.subTest(role=role, additional=additional):
                    metrics = extract_pi_metrics([complete, *additional], elapsed_wall_seconds=1)
                    row = {"hosted": _phase_result(HostedPhase(role, "", metrics, 1.0, 2, None))}
                    _attach_hosted_token_metrics(row)
                    self.assertTrue(row["metrics"]["usage_partial"])
                    self.assertEqual((row["metrics"]["input_tokens"], row["metrics"]["output_tokens"]), (5, 3))

    def test_failed_executor_without_usage_does_not_hide_missing_metrics(self):
        for requests in ({}, {"requests": 1}):
            with self.subTest(requests=requests):
                phase = HostedPhase("plan", "", {"input_tokens": 4, "output_tokens": 2}, 1.0, 1, None)
                row = {"hosted": _phase_result(phase), "executor": {"status": "error", "tokens": requests}}
                _attach_hosted_token_metrics(row)
                metrics = row["metrics"]
                self.assertTrue(metrics["usage_partial"])
                self.assertEqual(metrics["input_tokens"], 4)
                executor = metrics["tokens_by_role"]["executor"]
                self.assertIsNone(executor["input_tokens"])
                self.assertEqual(executor["requests"], requests.get("requests"))


class HybridContextTests(unittest.TestCase):
    def test_context_collects_regular_allowlisted_files_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "src").mkdir()
            (root / "src" / "main.py").write_text("print('public')\n")
            outside = root.parent / f"outside-{root.name}.txt"
            outside.write_text("private\n")
            (root / "src" / "escape.py").symlink_to(outside)
            try:
                with self.assertRaisesRegex(ValueError, "symlink"):
                    collect_host_context(root, ("src/escape.py", "src/main.py"))
            finally:
                outside.unlink(missing_ok=True)

    def test_context_rejects_symlink_nested_below_allowed_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "src").mkdir()
            (root / "src" / "main.py").write_text("public\n")
            (root / "src" / "secret").symlink_to(root / "outside")

            with self.assertRaisesRegex(ValueError, "symlink"):
                collect_host_context(root, ("src",))

    def test_baseline_fallback_keeps_context_bounds_and_rejects_symlinks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root, baseline = (Path(temporary) / name for name in ("current", "baseline"))
            root.mkdir()
            (baseline / "src").mkdir(parents=True)
            (baseline / "src" / "main.py").write_text("old content\n")
            paths = ("src/main.py",)
            with self.assertRaisesRegex(ValueError, "size limit"):
                collect_host_context(root, paths, baseline_root=baseline, max_file_bytes=4)
            (root / "src").symlink_to(root / "missing")
            with self.assertRaisesRegex(ValueError, "symlink"):
                collect_host_context(root, paths, baseline_root=baseline)
            (root / "src").unlink()
            (baseline / "src" / "main.py").unlink()
            (baseline / "src" / "main.py").symlink_to(baseline / "missing")
            with self.assertRaisesRegex(ValueError, "symlink"):
                collect_host_context(root, paths, baseline_root=baseline)

    def test_privacy_scan_normalizes_non_ascii_before_matching(self):
        with tempfile.TemporaryDirectory() as temporary:
            denylist = Path(temporary) / "denylist.txt"
            denylist.write_text("private-name\n")

            with self.assertRaisesRegex(ValueError, "privacy scan"):
                _privacy_check("ｐｒｉｖａｔｅ－ｎａｍｅ", denylist)

    def test_context_rejects_private_denylist_hits_without_echoing_terms(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "main.py").write_text("private-marker\n")
            denylist = root / "denylist.txt"
            denylist.write_text("private-marker\n")

            with self.assertRaisesRegex(ValueError, "privacy scan") as raised:
                collect_host_context(root, ("main.py",), denylist_path=denylist)

        self.assertNotIn("private-marker", str(raised.exception))

    def test_context_paths_exclude_verifier_only_files_not_in_baseline(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = RealTaskManifest.load(Path("evals/tasks/real/bugfix-dhlisting-json/task.json"))
            task = HybridTask(manifest.path, manifest, None, root, None)
            (root / "internal" / "domain" / "dhlisting").mkdir(parents=True)
            (root / "internal" / "domain" / "dhlisting" / "types.go").write_text("package dhlisting\n")

            paths = _context_paths(task)

        self.assertIn("internal/domain/dhlisting/types.go", paths)
        self.assertNotIn("internal/domain/dhlisting/types_json_test.go", paths)

    def test_real_task_delegation_advertises_only_solver_commands(self):
        route = load_builtin_route("implement")
        cases = {
            "ci-paths-filter": (None, "verify_paths_filter.go"),
            "plan-dh-cert-resolution": ("go test ./cmd/slabledger", "dh_resolver_contract_test.go"),
            "recover-migration-index": (None, "check_migration_index.py"),
            "bugfix-dhlisting-json": ("go test ./internal/domain/dhlisting", None),
        }
        for slug, (advertised, hidden) in cases.items():
            with self.subTest(slug=slug), mock.patch("evals.run_hybrid.delegate", side_effect=_worker_prompt):
                manifest = RealTaskManifest.load(Path("evals/tasks/real") / slug / "task.json")
                task = HybridTask(manifest.path, manifest, None, Path("."), None)
                prompt = _local_delegate(
                    task, source_root=task.root, task_text=manifest.prompt, plan=None,
                    scratch_dir=task.root, timeout_seconds=None, target=route.roles["executor"],
                )
                if advertised:
                    self.assertIn(f"Run this acceptance command before finishing: {advertised}", prompt)
                else:
                    self.assertNotIn("Run this acceptance command", prompt)
                if hidden:
                    self.assertNotIn(hidden, prompt)
                if slug == "recover-migration-index":
                    self.assertIn("First run `./tools/flaky-index.sh`; it is expected to fail once.", prompt)
                    self.assertIn("rerun the exact command", prompt)

    def test_review_acceptance_evidence_omits_sandbox_command_paths(self):
        evidence = _review_acceptance_evidence({
            "pass": False,
            "failing_criteria": ["test_failed"],
            "changed_paths": ["main.py"],
            "out_of_scope_paths": [],
            "test": {
                "command": ["/usr/bin/bwrap", "/internal/home/path", "go", "test"],
                "returncode": 1,
                "stdout": "failure",
                "stderr": "",
                "timed_out": False,
            },
        })

        self.assertNotIn("/internal/home/path", json.dumps(evidence))
        self.assertEqual(evidence["test"]["returncode"], 1)

    def test_context_refuses_aggregate_growth_past_limit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "large.txt").write_text("x" * 100)

            with self.assertRaisesRegex(ValueError, "size limit"):
                collect_host_context(root, ("large.txt",), max_total_bytes=20)


class HybridReplayTests(unittest.TestCase):
    def setUp(self):
        self.environment = mock.patch.dict(os.environ, _git_environment(), clear=True)
        self.environment.start()

    def tearDown(self):
        self.environment.stop()
    def test_commit_continuation_force_stages_ignored_submission(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run(["git", "init", "-q", "--template="], cwd=root, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
            (root / ".gitignore").write_text("*.gen\n")
            subprocess.run(["git", "add", ".gitignore"], cwd=root, check=True)
            subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "ignore generated"], cwd=root, check=True)
            (root / "output.gen").write_text("generated\n")

            _commit_submission(root)
            tracked = subprocess.run(
                ["git", "ls-files", "--error-unmatch", "output.gen"], cwd=root,
                capture_output=True, check=False,
            )

        self.assertEqual(tracked.returncode, 0)

    def test_committing_clean_continuation_baseline_is_a_noop(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run(["git", "init", "-q", "--template="], cwd=root, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
            (root / "main.txt").write_text("baseline\n")
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "baseline"], cwd=root, check=True)

            before = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, text=True, capture_output=True, check=True).stdout
            _commit_submission(root)
            after = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, text=True, capture_output=True, check=True).stdout

        self.assertEqual(after, before)

    def test_replay_ignores_caller_git_selectors(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            baseline = root / "baseline"
            submission = root / "submission"
            replay = root / "replay"
            baseline.mkdir()
            (baseline / "main.txt").write_text("before\n")
            subprocess.run(["git", "init", "-q", "--template="], cwd=baseline, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=baseline, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=baseline, check=True)
            subprocess.run(["git", "add", "."], cwd=baseline, check=True)
            subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "baseline"], cwd=baseline, check=True)
            subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(baseline), str(submission)], check=True)
            (submission / "main.txt").write_text("after\n")
            diff = _safe_diff(baseline, submission, root / "diff")

            with mock.patch.dict("os.environ", {
                "GIT_DIR": str(root / "other.git"),
                "GIT_WORK_TREE": str(root / "other"),
            }):
                replay_submission(baseline, diff, replay)

            self.assertEqual((replay / "main.txt").read_text(), "after\n")

    def test_replays_added_untracked_submission_and_preserves_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            baseline = root / "baseline"
            submission = root / "submission"
            replay = root / "replay"
            baseline.mkdir()
            submission.mkdir()
            for repository in (baseline, submission):
                subprocess.run(["git", "init", "-q", "--template="], cwd=repository, check=True)
                subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repository, check=True)
                subprocess.run(["git", "config", "user.name", "Test"], cwd=repository, check=True)
                (repository / "main.txt").write_text("before\n")
                subprocess.run(["git", "add", "."], cwd=repository, check=True)
                subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "baseline"], cwd=repository, check=True)
            (submission / "review.json").write_text('{"findings": []}\n')
            # A review artifact is untracked, so make the submission patch with the host-safe helper.
            diff = _safe_diff(baseline, submission, root / "diff-tree")

            replayed = replay_submission(baseline, diff, replay)

            self.assertTrue(replayed)
            self.assertTrue((replay / "review.json").exists())
            self.assertEqual((replay / "review.json").read_text(), '{"findings": []}\n')

    def test_diff_uses_files_on_disk_even_when_baseline_commit_omits_them(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            baseline = root / "baseline"
            baseline.mkdir()
            subprocess.run(["git", "init", "-q", "--template="], cwd=baseline, check=True)
            (baseline / ".gitignore").write_text("ignored.md\n")
            (baseline / "main.txt").write_text("before\n")
            (baseline / "ignored.md").write_text("ignored but present\n")
            subprocess.run(["git", "add", "."], cwd=baseline, check=True)
            subprocess.run(
                ["git", "-c", "user.email=test@example.invalid", "-c", "user.name=Test",
                 "commit", "--no-gpg-sign", "-qm", "baseline"], cwd=baseline, check=True,
            )
            (baseline / "untracked.txt").write_text("also present\n")
            tracked = subprocess.check_output(["git", "ls-files"], cwd=baseline, text=True)
            self.assertEqual(tracked.splitlines(), [".gitignore", "main.txt"])

            submission = root / "submission"
            replay_submission(baseline, "", submission)
            self.assertEqual(_safe_diff(baseline, submission, root / "empty-diff"), "")

            (submission / "main.txt").write_text("after\n")
            diff = _safe_diff(baseline, submission, root / "changed-diff")
            self.assertIn("diff --git a/main.txt b/main.txt", diff)
            self.assertNotIn("ignored.md", diff)
            self.assertNotIn("untracked.txt", diff)
            replay = root / "replay"
            replay_submission(baseline, diff, replay)
            self.assertEqual(source_tree_snapshot(replay), source_tree_snapshot(submission))
            self.assertEqual(subprocess.check_output(["git", "ls-files"], cwd=baseline, text=True), tracked)

            # Ignored baseline files must still count when the submission edits them.
            (submission / "ignored.md").write_text("changed outside the task\n")
            diff = _safe_diff(baseline, submission, root / "ignored-edit-diff")
            self.assertIn("--- a/ignored.md\n+++ b/ignored.md\n", diff)
            replay = root / "ignored-edit-replay"
            replay_submission(baseline, diff, replay)
            self.assertEqual(source_tree_snapshot(replay), source_tree_snapshot(submission))

    def test_replays_empty_patch_as_exact_baseline(self):
        with tempfile.TemporaryDirectory() as temporary:
            baseline = Path(temporary) / "baseline"
            baseline.mkdir()
            (baseline / "main.txt").write_text("before\n")

            replayed = replay_submission(baseline, "", Path(temporary) / "replay")

            self.assertTrue(replayed)
            self.assertEqual((Path(temporary) / "replay" / "main.txt").read_text(), "before\n")

    def test_rejects_replay_patch_that_does_not_apply(self):
        with tempfile.TemporaryDirectory() as temporary:
            baseline = Path(temporary) / "baseline"
            baseline.mkdir()
            subprocess.run(["git", "init", "-q", "--template="], cwd=baseline, check=True)
            (baseline / "main.txt").write_text("before\n")

            with self.assertRaisesRegex(ValueError, "replay patch failed"):
                replay_submission(
                    baseline,
                    "diff --git a/missing b/missing\n--- a/missing\n+++ b/missing\n@@ -1 +1 @@\n-old\n+new\n",
                    Path(temporary) / "replay",
                )


@unittest.skipUnless(os.environ.get("MODEL_REAL_TASK_CACHE"), "set MODEL_REAL_TASK_CACHE to a prefetched real-task cache")
class RealHybridReplayTests(unittest.TestCase):
    def test_noop_and_reference_edits_replay_on_real_frontier_tasks(self):
        cache = Path(os.environ["MODEL_REAL_TASK_CACHE"])
        if not any(path.is_dir() for path in (cache / "sources" / "sources").glob("*")):
            self.skipTest("real-task source cache is missing")
        repo = Path(__file__).resolve().parents[1]
        for slug in (
            "bugfix-dhlisting-json", "testgen-intelligence-json",
            "review-config-default-port", "recover-migration-index",
        ):
            with self.subTest(task=slug), tempfile.TemporaryDirectory() as temporary:
                work = Path(temporary)
                task = _prepare_task(repo / "evals" / "tasks" / "real" / slug / "task.json", cache, work)
                assert isinstance(task.spec, RealTaskManifest)
                submission = work / "submission"
                replay_submission(task.root, "", submission)
                before = source_tree_snapshot(task.root)
                self.assertEqual(source_tree_snapshot(submission), before)
                self.assertEqual(_safe_diff(task.root, submission, work / "empty-diff"), "")

                reference = work / "reference"
                replay_submission(task.root, task.spec.patches["reference"].read_text(), reference)
                expected = source_tree_snapshot(reference)
                changed = {path for path in before.keys() | expected.keys() if before.get(path) != expected.get(path)}
                self.assertTrue(changed)
                self.assertLessEqual(changed, set(task.spec.paths.allowed))
                diff = _safe_diff(task.root, reference, work / "changed-diff")
                self.assertTrue(diff)
                replay_submission(task.root, diff, work / "replay")
                self.assertEqual(source_tree_snapshot(work / "replay"), expected)


class HybridHostedPhaseTests(unittest.TestCase):
    def test_hosted_phase_disables_workspace_context_discovery(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "budget.json"
            state.write_text(json.dumps({
                "requests": 0, "blocked_attempts": 0,
                "connection_failures": 0, "connection_failure": False,
            }))
            process = mock.Mock(returncode=0)
            process.communicate.return_value = ("", "")
            with mock.patch("evals.run_hybrid.subprocess.Popen", return_value=process) as popen:
                _run_hosted_phase(
                    role="plan", prompt="plan", workspace=Path(temporary),
                    state_parent=Path(temporary), budget_file=state, budget_limit=1,
                    timeout_seconds=10, target=load_builtin_route("A").roles["planner"],
                )

        command = popen.call_args.args[0]
        self.assertIn("--no-context-files", command)
        self.assertEqual(popen.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_uncapped_phase_clears_inherited_role_budget(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            state = workspace / "budget.json"
            state.write_text(json.dumps({"requests": 0, "blocked_attempts": 0, "connection_failure": False}))
            process = mock.Mock(returncode=0)
            process.communicate.return_value = ("", "")
            inherited = {"LOCALGAUGE_HOSTED_BUDGET_ROLE": "executor", "LOCALGAUGE_HOSTED_ROLE_LIMIT": "1"}
            with mock.patch.dict(os.environ, inherited), \
                 mock.patch("evals.run_hybrid.subprocess.Popen", return_value=process) as popen:
                _run_hosted_phase(
                    role="plan", prompt="plan", workspace=workspace, state_parent=workspace,
                    budget_file=state, budget_limit=4, timeout_seconds=10, target=load_builtin_route("A").roles["planner"],
                )
            environment = popen.call_args.kwargs["env"]
            self.assertFalse(inherited.keys() & environment.keys())
            self.assertEqual(environment["LOCALGAUGE_FRONTIER_BUDGET_LIMIT"], "4")

    def test_budget_exhaustion_returns_structured_abort_without_launch(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "budget.json"
            state.write_text(json.dumps({
                "requests": 2, "blocked_attempts": 0,
                "connection_failures": 0, "connection_failure": False,
            }))
            with mock.patch("evals.run_hybrid.subprocess.Popen") as popen:
                phase = _run_hosted_phase(
                    role="review", prompt="review", workspace=Path(temporary),
                    state_parent=Path(temporary), budget_file=state, budget_limit=2,
                    timeout_seconds=10, target=load_builtin_route("B").roles["reviewer"],
                )

        self.assertIn("budget", phase.aborted or "")
        popen.assert_not_called()

    def test_binary_diff_refuses_hosted_review(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            spec = FixtureSpec(
                name="sample", task="fix", language="python",
                test_command=("python3", "-m", "unittest"), allowed_paths=("image.bin",),
                test_paths=(), test_sha256={}, file_snapshot={},
            )
            task = HybridTask(root / "fixture", spec, None, root, None)
            local = {
                "scope": {"within_allowed_paths": True},
                "diff": "GIT binary patch\nliteral 0\n",
                "worker_tool_executions": [], "worker_test_runs": [],
                "independent_tests": {"passed": True},
            }
            with mock.patch("evals.run_hybrid._local_delegate", return_value=local), \
                 mock.patch("evals.run_hybrid._verify", return_value={"pass": True}), \
                 mock.patch("evals.run_hybrid.replay_submission"), \
                 mock.patch("evals.run_hybrid._run_hosted_phase") as hosted:
                row = _run_mode_b(
                    task, root / "run", route=load_builtin_route("B"), scratch_dir=root,
                    budget_file=root / "budget.json", budget_limit=20,
                    denylist_path=None, timeout_seconds=30,
                )

        self.assertIn("binary", row["aborted"])
        hosted.assert_not_called()

    def test_scope_failure_refuses_hosted_review(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            spec = FixtureSpec(
                name="sample", task="fix", language="python",
                test_command=("python3", "-m", "unittest"), allowed_paths=("main.py",),
                test_paths=(), test_sha256={}, file_snapshot={},
            )
            task = HybridTask(root / "fixture", spec, None, root, None)
            local = {
                "scope": {"within_allowed_paths": False},
                "diff": "outside scope", "worker_tool_executions": [],
                "worker_test_runs": [], "independent_tests": {},
            }
            with mock.patch("evals.run_hybrid._local_delegate", return_value=local), \
                 mock.patch("evals.run_hybrid._verify", return_value={"pass": False}), \
                 mock.patch("evals.run_hybrid.replay_submission"), \
                 mock.patch("evals.run_hybrid._run_hosted_phase") as hosted:
                row = _run_mode_b(
                    task, root / "run", route=load_builtin_route("B"), scratch_dir=root,
                    budget_file=root / "budget.json", budget_limit=20,
                    denylist_path=None, timeout_seconds=30,
                )

        self.assertIn("scope failed", row["aborted"])
        hosted.assert_not_called()

    def test_durable_writer_removes_temp_file_after_publication_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "result.json"
            with mock.patch("evals.run_hybrid.os.replace", side_effect=OSError("replace failed")), \
                 self.assertRaisesRegex(OSError, "replace failed"):
                _durable_write_json(path, {"writer": 1})

            self.assertEqual(list(Path(temporary).glob("*.tmp")), [])

    def test_durable_writer_uses_non_conflicting_temp_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "result.json"
            with ThreadPoolExecutor(max_workers=8) as pool:
                futures = [
                    pool.submit(_durable_write_json, path, {"writer": index})
                    for index in range(8)
                ]
                for future in futures:
                    future.result()

            document = json.loads(path.read_text())
            self.assertIn(document["writer"], range(8))
            self.assertEqual(list(Path(temporary).glob("*.tmp")), [])


class HybridFindingTests(unittest.TestCase):
    def test_accepts_only_allowed_structured_findings(self):
        text = json.dumps({
            "schema_version": 1,
            "findings": [{"path": "review.json", "line": 4, "why": "Missing cause.", "suggested_fix": "Add it."}],
        })

        findings = parse_review_findings(text, ("review.json",))

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["path"], "review.json")

    def test_rejects_malformed_or_out_of_scope_findings(self):
        for value in ("not json", json.dumps({
            "schema_version": 1,
            "findings": [{"path": "protected.go", "line": 1, "why": "wrong", "suggested_fix": "edit"}],
        })):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "hosted review"):
                parse_review_findings(value, ("review.json",))


class DerivedEscalationTests(unittest.TestCase):
    def test_failed_first_local_attempt_adds_existing_frontier_result_and_time(self):
        row = derive_escalation(
            task="sample",
            local={"pass": False, "elapsed_wall_seconds": 100.0, "attempt": 1},
            frontier={"pass": True, "elapsed_wall_seconds": 20.0},
        )

        self.assertTrue(row["pass"])
        self.assertEqual(row["local_seconds"], 100.0)
        self.assertEqual(row["hosted_seconds"], 20.0)
        self.assertEqual(row["wall_seconds"], 120.0)
        self.assertEqual(row["evidence_kind"], "derived")

    def test_passing_first_local_attempt_does_not_escalate(self):
        row = derive_escalation(
            task="sample",
            local={"pass": True, "elapsed_wall_seconds": 75.0, "attempt": 1},
            frontier={"pass": False, "elapsed_wall_seconds": 30.0},
        )

        self.assertTrue(row["pass"])
        self.assertEqual(row["hosted_seconds"], 0.0)
        self.assertEqual(row["wall_seconds"], 75.0)


if __name__ == "__main__":
    unittest.main()
