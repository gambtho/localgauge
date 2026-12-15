import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from evals import settings
from evals.delegate import (
    DEFAULT_LOCAL_MODEL,
    DelegationRequest,
    _copy_submission_overlay,
    _delegation_result,
    _git_environment,
    _public_clone_arguments,
    _safe_diff,
    _supervise_worker,
    _validate_tree_path,
    _worker_test_runs,
    delegate,
    main,
    parser,
    prepare_repository,
)
from evals.run_task import _popen_with_proxy_token
from tests.stdinfixtures import READ_STDIN, open_caller_stdin
from tests.test_eval_sandbox import SANDBOX_INTEGRATION_MISSING
from tests.test_settings import _SingleModelServer, _unreachable


class DelegateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git_environment = _git_environment()
        self.git_environment = git_environment
        subprocess.run(["git", "init", "-q", "--template="], cwd=self.repo, env=git_environment, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=self.repo, env=git_environment, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=self.repo, env=git_environment, check=True)
        (self.repo / "calc.py").write_text("def answer():\n    return 1\n")
        (self.repo / "test_calc.py").write_text(
            "import unittest\nimport calc\n\n"
            "class CalcTests(unittest.TestCase):\n"
            "    def test_answer(self):\n"
            "        self.assertEqual(calc.answer(), 2)\n"
        )
        subprocess.run(["git", "add", "calc.py", "test_calc.py"], cwd=self.repo, env=git_environment, check=True)
        subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "baseline"], cwd=self.repo, env=git_environment, check=True)
        self.request = DelegationRequest(
            repo=self.repo,
            task="Fix answer() to return 2.",
            allowed_paths=("calc.py",),
            test_command=("python3", "-m", "unittest"),
            timeout_seconds=30,
            profile="pi-local",
            scratch_dir=self.root / "scratch",
        )

    def tearDown(self):
        self.temporary.cleanup()

    def test_delegation_result_task_set_version_includes_solver_commands(self):
        document = {"status": "error", "independent_tests": {"passed": False}}
        default_version = _delegation_result(self.request, document, "delegate-test")["task_set"]["version"]
        explicit_version = _delegation_result(
            replace(self.request, solver_commands=(self.request.test_command,)), document, "delegate-test",
        )["task_set"]["version"]
        empty_version = _delegation_result(
            replace(self.request, solver_commands=()), document, "delegate-test",
        )["task_set"]["version"]
        other_version = _delegation_result(
            replace(self.request, solver_commands=(("other",),)), document, "delegate-test",
        )["task_set"]["version"]
        self.assertEqual(default_version, explicit_version)
        self.assertNotEqual(default_version, empty_version)
        self.assertNotEqual(empty_version, other_version)
        self.assertNotEqual(default_version, other_version)

    def test_default_solver_policy_keeps_the_version_of_existing_records(self):
        # Written by the delegate before the solver policy joined the version.
        legacy = json.loads((Path(__file__).with_name("fixtures") / "delegation-legacy.json").read_text())
        request = replace(
            self.request, task="Make answer() return 2.", allowed_paths=("calc.py",),
            test_command=("python3", "-m", "unittest"),
        )
        document = {"status": "error", "independent_tests": {"passed": False}}
        for solver_commands in (None, (request.test_command,)):
            with self.subTest(solver_commands=solver_commands):
                result = _delegation_result(replace(request, solver_commands=solver_commands), document, "delegate-test")
                self.assertEqual(result["task_set"], legacy["task_set"])

    @staticmethod
    def worker_with(action):
        def run(attempt, prompt, request):
            del prompt, request
            action(attempt)
            return {
                "elapsed_wall_seconds": 0.25,
                "pi_returncode": 0,
                "timed_out": False,
                "tool_calls": 1,
                "tool_errors": 0,
                "tool_executions": [{
                    "call_id": "one",
                    "tool": "bash",
                    "command": "python3 -m unittest",
                    "is_error": False,
                }],
                "tokens": {"total_prompt": 12, "generated": 3},
                "agent_settled": True,
                "intervention_reasons": [],
            }
        return run

    def test_delegate_leaves_the_endpoint_to_the_settings_loader(self):
        args = parser().parse_args([
            "--repo", str(self.repo),
            "--task", "fix",
            "--allowed-path", "calc.py",
            "--test-command", "python3 -m unittest",
        ])

        self.assertIsNone(args.base_url)
        self.assertIsNone(args.model)
        self.assertIsNone(args.context_window)
        self.assertEqual(args.max_tokens, 8192)
        self.assertEqual(args.timeout_seconds, 900)

    def test_rejects_absolute_symlink_in_committed_tree(self):
        link = self.repo / "absolute-link"
        link.symlink_to("/outside/secret")
        subprocess.run(["git", "add", "absolute-link"], cwd=self.repo, env=self.git_environment, check=True)
        subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "absolute link"], cwd=self.repo, env=self.git_environment, check=True)

        with self.assertRaisesRegex(ValueError, "absolute symlink"):
            prepare_repository(self.repo, None, self.root / "prepared-absolute-link")

    def test_prepares_committed_blobs_without_local_smudge_filters(self):
        subprocess.run([
            "git", "config", "filter.smudge-marker.smudge", "sh -c 'printf smudged; cat'",
        ], cwd=self.repo, check=True)
        (self.repo / ".gitattributes").write_text("filtered.txt filter=smudge-marker\n")
        (self.repo / "filtered.txt").write_text("original\n")
        subprocess.run(["git", "add", ".gitattributes", "filtered.txt"], cwd=self.repo, env=self.git_environment, check=True)
        subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "add filter"], cwd=self.repo, env=self.git_environment, check=True)

        prepared = prepare_repository(self.repo, None, self.root / "prepared-filter")

        self.assertEqual((prepared.root / "filtered.txt").read_text(), "original\n")

    def test_rejects_reserved_git_tree_components(self):
        for value in (b".git/config", b"nested/.GIT/hooks/pre-commit"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "unsafe path"):
                _validate_tree_path(value)

    def test_prepares_all_committed_files_despite_export_ignore(self):
        (self.repo / ".gitattributes").write_text("ignored-by-export.txt export-ignore\n")
        (self.repo / "ignored-by-export.txt").write_text("committed\n")
        subprocess.run(["git", "add", ".gitattributes", "ignored-by-export.txt"], cwd=self.repo, env=self.git_environment, check=True)
        subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "add export ignore"], cwd=self.repo, env=self.git_environment, check=True)

        prepared = prepare_repository(self.repo, None, self.root / "prepared-export-ignore")

        self.assertEqual((prepared.root / "ignored-by-export.txt").read_text(), "committed\n")
        tracked = subprocess.run(
            ["git", "ls-files", "--error-unmatch", "ignored-by-export.txt"],
            cwd=prepared.root,
            env=_git_environment(),
            capture_output=True,
            check=False,
        )
        self.assertEqual(tracked.returncode, 0)

    def test_prepares_committed_head_not_callers_worktree_changes(self):
        (self.repo / "calc.py").write_text("def answer():\n    return 999\n")
        destination = self.root / "prepared"

        prepared = prepare_repository(self.repo, None, destination)

        self.assertEqual((prepared.root / "calc.py").read_text(), "def answer():\n    return 1\n")
        self.assertNotEqual(prepared.ref, "")

    def test_url_requires_an_explicit_ref_before_checkout_or_dns(self):
        with mock.patch("evals.delegate.socket.getaddrinfo") as resolve, \
             self.assertRaisesRegex(ValueError, "URL repository requires --ref"):
            prepare_repository("https://github.com/example/repository.git", None, self.root / "url")

        resolve.assert_not_called()

    def test_public_clone_arguments_pin_each_validated_address(self):
        arguments = _public_clone_arguments(
            "https://example.com/source.git",
            ("192.0.2.1", "2001:db8::1"),
        )

        self.assertIn("http.followRedirects=false", arguments)
        self.assertIn("http.proxy=", arguments)
        self.assertIn("http.curloptResolve=example.com:443:192.0.2.1", arguments)
        self.assertIn("http.curloptResolve=example.com:443:[2001:db8::1]", arguments)

    def test_rejects_loopback_git_url_before_clone(self):
        with self.assertRaisesRegex(ValueError, "public HTTPS"):
            prepare_repository("http://127.0.0.1/private.git", "a" * 40, self.root / "url")

    def test_refuses_frontier_profile_without_starting_a_worker(self):
        request = DelegationRequest(
            repo=self.repo,
            task=self.request.task,
            allowed_paths=self.request.allowed_paths,
            test_command=self.request.test_command,
            timeout_seconds=30,
            profile="pi-frontier",
            scratch_dir=self.root / "scratch",
        )
        called = False

        def worker(*_args):
            nonlocal called
            called = True
            raise AssertionError("worker must not start")

        result = delegate(request, worker_runner=worker)

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error"], "unsupported_profile")
        self.assertEqual(result["schema_version"], 2)
        self.assertEqual(result["record_type"], "delegation_result")
        self.assertTrue(result["run_id"])
        self.assertFalse(called)

    @unittest.skipIf(
        SANDBOX_INTEGRATION_MISSING,
        "delegate sandbox integration requires: " + ", ".join(SANDBOX_INTEGRATION_MISSING),
    )
    def test_independent_tests_restore_protected_tests_before_rerun(self):
        def worker_action(attempt):
            (attempt / "test_calc.py").write_text("# worker replaced the failing test\n")

        result = delegate(self.request, worker_runner=self.worker_with(worker_action))

        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["independent_tests"]["passed"])
        self.assertFalse(result["scope"]["within_allowed_paths"])
        self.assertIn("test_calc.py", result["files_changed"])
        self.assertEqual(result["worker_test_runs"], [{
            "command": "python3 -m unittest",
            "is_error": False,
        }])

    def test_returns_trusted_success_json_for_allowed_fix(self):
        def worker_action(attempt):
            (attempt / "calc.py").write_text("def answer():\n    return 2\n")

        with mock.patch("evals.delegate._independent_tests", return_value={"passed": True}):
            result = delegate(self.request, worker_runner=self.worker_with(worker_action))

        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["pass_kind"], "verified")
        self.assertIs(result["attempts"][0]["pass"], True)
        self.assertTrue(result["independent_tests"]["passed"])
        self.assertTrue(result["scope"]["within_allowed_paths"])
        self.assertEqual(result["files_changed"], ["calc.py"])
        self.assertIn("diff --git a/calc.py b/calc.py", result["diff"])
        self.assertEqual(result["tool_errors"], 0)
        self.assertEqual(result["worker_tool_executions"][0]["command"], "python3 -m unittest")
        json.dumps(result, allow_nan=False)

    def test_attempt_without_a_change_fails_even_when_the_check_passes(self):
        def rewrite_same_bytes(attempt):
            # The same content with another mode is not work either.
            (attempt / "calc.py").write_text("def answer():\n    return 1\n")
            (attempt / "calc.py").chmod(0o600)

        for name, action in (("untouched", lambda _: None), ("same bytes", rewrite_same_bytes)):
            for solver_commands in (None, ()):
                with self.subTest(name=name, solver_commands=solver_commands), \
                     mock.patch("evals.delegate._independent_tests", return_value={"passed": True}):
                    result = delegate(replace(self.request, solver_commands=solver_commands),
                                      worker_runner=self.worker_with(action))
                self.assertEqual(result["diff"], "")
                self.assertEqual(result["status"], "failed")
                self.assertIsNone(result["pass_kind"])
                self.assertEqual(result["failure_reason"], "no_change")
                self.assertIs(result["attempts"][0]["pass"], False)
                self.assertEqual(result["attempts"][0]["failure_category"], "no_edit")

    def test_failure_reason_names_what_failed(self):
        def fix(attempt):
            (attempt / "calc.py").write_text("def answer():\n    return 2\n")

        def stray(attempt):
            (attempt / "notes.txt").write_text("scratch\n")

        cases = (
            (fix, {"passed": True}, None),
            (fix, {"passed": False}, "check_failed"),
            (stray, {"passed": True}, "out_of_scope"),
            (stray, {"passed": False}, "out_of_scope"),
        )
        for action, check, reason in cases:
            with self.subTest(action=action.__name__, check=check), \
                 mock.patch("evals.delegate._independent_tests", return_value=check):
                result = delegate(self.request, worker_runner=self.worker_with(action))
            self.assertEqual(result["failure_reason"], reason)
            self.assertEqual(result["status"], "failed" if reason else "passed")
        with mock.patch("evals.delegate._independent_tests", return_value={"passed": True}):
            stopped = delegate(self.capped_request(), worker_runner=self.worker_stopped(timed_out=True))
        self.assertEqual(stopped["failure_reason"], "timeout")
        with mock.patch("evals.delegate._independent_tests", side_effect=FileNotFoundError("bwrap")):
            broken = delegate(self.request, worker_runner=self.worker_with(fix))
        self.assertEqual(broken["failure_reason"], "check_error")

    def test_no_solver_commands_skips_the_independent_rerun(self):
        request = replace(self.request, solver_commands=())
        with mock.patch("evals.delegate._independent_tests") as rerun:
            result = delegate(request, worker_runner=self.worker_with(
                lambda attempt: (attempt / "calc.py").write_text("def answer():\n    return 2\n")))
        rerun.assert_not_called()
        self.assertEqual(result["independent_tests"], {"passed": None, "skipped": True})
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["pass_kind"], "unverified")
        self.assertIsNone(result["attempts"][0]["pass"])
        self.assertEqual(result["attempts"][0]["pass_kind"], "unverified")

    @unittest.skipIf(
        SANDBOX_INTEGRATION_MISSING,
        "delegate sandbox integration requires: " + ", ".join(SANDBOX_INTEGRATION_MISSING),
    )
    def test_independent_tests_mount_the_optional_read_only_module_cache(self):
        module_cache = self.root / "go-mod"
        module_cache.mkdir()
        (module_cache / "probe.txt").write_text("cached\n")
        request = DelegationRequest(
            repo=self.repo,
            task=self.request.task,
            allowed_paths=self.request.allowed_paths,
            test_command=("sh", "-c", "test -r /sandbox/.cache/go-mod/probe.txt"),
            timeout_seconds=30,
            profile="pi-local",
            scratch_dir=self.root / "scratch",
            module_cache=module_cache,
        )

        result = delegate(request, worker_runner=self.worker_with(lambda _attempt: None))

        self.assertTrue(result["independent_tests"]["passed"])

    def test_dispatcher_is_invokable_from_outside_the_repository(self):
        dispatcher = Path(__file__).resolve().parents[1] / "localgauge"

        completed = subprocess.run(
            [str(dispatcher), "delegate", "--help"],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--allowed-path", completed.stdout)

    def test_safe_diff_force_adds_allowed_ignored_addition(self):
        baseline = self.root / "diff-baseline"
        submission = self.root / "diff-submission"
        prepare_repository(self.repo, None, baseline)
        shutil.copytree(baseline, submission, symlinks=True)
        (submission / ".gitignore").write_text("*.gen\n")
        (submission / "output.gen").write_text("generated\n")

        diff = _safe_diff(baseline, submission, self.root / "diff-tree")

        self.assertIn("new file mode", diff)
        self.assertIn("output.gen", diff)

    def test_safe_diff_rejects_clean_normalization_that_changes_verified_bytes(self):
        baseline = self.root / "normalized-baseline"
        submission = self.root / "normalized-submission"
        prepare_repository(self.repo, None, baseline)
        (baseline / ".gitattributes").write_text("config.txt text\n")
        (baseline / "config.txt").write_bytes(b"value=1\n")
        subprocess.run(["git", "add", "-f", "."], cwd=baseline, env=_git_environment(), check=True)
        subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "add normalized file"], cwd=baseline, env=_git_environment(), check=True)
        shutil.copytree(baseline, submission, symlinks=True)
        (submission / "config.txt").write_bytes(b"value=1\r\n")

        with self.assertRaisesRegex(ValueError, "patch"):
            _safe_diff(baseline, submission, self.root / "normalized-diff-tree")

    def test_safe_diff_round_trips_crlf_bytes(self):
        baseline = self.root / "crlf-baseline"
        submission = self.root / "crlf-submission"
        prepare_repository(self.repo, None, baseline)
        shutil.copytree(baseline, submission, symlinks=True)
        (submission / "calc.py").write_bytes(b"def answer():\r\n    return 2\r\n")

        diff = _safe_diff(baseline, submission, self.root / "crlf-diff-tree")

        self.assertIn("calc.py", diff)

    def test_overlay_refuses_worker_symlink_before_deleting_outside_tree(self):
        baseline = self.root / "overlay-baseline"
        submission = self.root / "overlay-submission"
        destination = self.root / "overlay-destination"
        outside = self.root / "outside"
        prepare_repository(self.repo, None, baseline)
        (baseline / "nested").mkdir()
        (baseline / "nested" / "file.txt").write_text("safe\n")
        subprocess.run(["git", "add", "."], cwd=baseline, env=_git_environment(), check=True)
        subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "add nested"], cwd=baseline, env=_git_environment(), check=True)
        outside.mkdir()
        victim = outside / "file.txt"
        victim.write_text("keep\n")
        subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(baseline), str(submission)], env=_git_environment(), check=True)
        (submission / "nested" / "file.txt").unlink()
        (submission / "nested").rmdir()
        (submission / "nested").symlink_to(outside, target_is_directory=True)
        import shutil as shutil_module
        shutil_module.copytree(baseline, destination, symlinks=True)

        with self.assertRaisesRegex(ValueError, "symlink"):
            _copy_submission_overlay(submission, destination, baseline, None)

        self.assertEqual(victim.read_text(), "keep\n")

    def test_worker_test_runs_does_not_treat_printed_command_as_execution(self):
        executions = [{
            "call_id": "echo", "tool": "bash", "is_error": False,
            "command": "echo 'go test ./...'",
        }]

        runs = _worker_test_runs(executions, ("go", "test", "./..."))

        self.assertEqual(runs, [])

    def test_scratch_path_error_returns_structured_json(self):
        scratch_file = self.root / "scratch-file"
        scratch_file.write_text("not a directory\n")
        request = DelegationRequest(
            repo=self.repo,
            task=self.request.task,
            allowed_paths=self.request.allowed_paths,
            test_command=self.request.test_command,
            timeout_seconds=30,
            profile="pi-local",
            scratch_dir=scratch_file,
        )

        result = delegate(request, worker_runner=self.worker_with(lambda _attempt: None))

        self.assertEqual(result["status"], "error")
        self.assertIn("FileExistsError", result["error"])

    def test_worker_starts_when_the_callers_stdin_never_ends(self):
        with open_caller_stdin():
            process = _popen_with_proxy_token(
                "token", lambda _fd: [sys.executable, "-c", READ_STDIN],
                stderr=subprocess.PIPE, text=True, start_new_session=True,
            )
            self.addCleanup(process.stderr.close)
            self.addCleanup(process.wait)
            self.addCleanup(process.kill)
            _, stderr = process.communicate(timeout=10)

        self.assertEqual(stderr, "stdin=''")

    def test_proxy_token_fds_close_when_process_start_fails(self):
        before = set(os.listdir("/proc/self/fd"))
        with self.assertRaisesRegex(OSError, "start failed"):
            _popen_with_proxy_token(
                "token",
                lambda _fd: ["unused"],
                popen=lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("start failed")),
            )
        after = set(os.listdir("/proc/self/fd"))

        self.assertEqual(after, before)

    def worker_stopped(self, *, capped=None, timed_out=False):
        def run(attempt, prompt, request):
            (attempt / "calc.py").write_text("def answer():\n    return 2\n")
            result = self.worker_with(lambda _attempt: None)(attempt, prompt, request)
            result.update({"timed_out": timed_out, "capped": capped, "pi_returncode": None, "agent_settled": False})
            return result
        return run

    def capped_request(self, **caps):
        return replace(self.request, **{"local_cap_seconds": 450, "local_cap_tokens": 1_000_000, **caps})

    def test_capped_attempt_with_passing_diff_is_graded_and_passes(self):
        with mock.patch("evals.delegate._independent_tests", return_value={"passed": True}):
            result = delegate(self.capped_request(), worker_runner=self.worker_stopped(capped="time"))

        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["pass_kind"], "verified")
        self.assertEqual(result["capped"], "time")
        self.assertFalse(result["worker_timed_out"])
        self.assertEqual(result["attempts"][0]["capped"], "time")
        self.assertIs(result["attempts"][0]["pass"], True)
        self.assertEqual(result["local_caps"], {"seconds": 450, "tokens": 1_000_000})

    def test_capped_attempt_with_failing_diff_fails(self):
        with mock.patch("evals.delegate._independent_tests", return_value={"passed": False}):
            result = delegate(self.capped_request(), worker_runner=self.worker_stopped(capped="time"))

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["capped"], "time")
        self.assertIn("calc.py", result["diff"])

    def test_token_cap_kill_is_recorded_as_tokens(self):
        request = self.capped_request(local_cap_tokens=5000)
        with mock.patch("evals.delegate._independent_tests", return_value={"passed": True}):
            result = delegate(request, worker_runner=self.worker_stopped(capped="tokens"))

        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["capped"], "tokens")
        self.assertEqual(result["local_caps"], {"seconds": 450, "tokens": 5000})

    def test_outer_timeout_still_fails_a_passing_diff(self):
        with mock.patch("evals.delegate._independent_tests", return_value={"passed": True}):
            result = delegate(self.capped_request(), worker_runner=self.worker_stopped(timed_out=True))

        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["worker_timed_out"])
        self.assertIsNone(result["capped"])
        self.assertIsNone(result["attempts"][0]["capped"])

    def test_uncapped_attempt_records_no_cap(self):
        with mock.patch("evals.delegate._independent_tests", return_value={"passed": True}):
            result = delegate(self.request, worker_runner=self.worker_with(
                lambda attempt: (attempt / "calc.py").write_text("def answer():\n    return 2\n")
            ))

        self.assertEqual(result["status"], "passed")
        self.assertIsNone(result["capped"])
        # Library callers such as the hybrid runner are uncapped unless they ask.
        self.assertIsNone(result["local_caps"])

    def test_local_caps_default_and_parse(self):
        base = ["--repo", str(self.repo), "--task", "fix", "--allowed-path", "calc.py", "--test-command", "true"]
        args = parser().parse_args(base)
        self.assertEqual((args.local_cap_seconds, args.local_cap_tokens), (450, 1_000_000))
        args = parser().parse_args([*base, "--local-cap-seconds", "20", "--local-cap-tokens", "300"])
        self.assertEqual((args.local_cap_seconds, args.local_cap_tokens), (20, 300))

    def test_rejects_non_positive_local_caps(self):
        for field in ("local_cap_seconds", "local_cap_tokens"):
            with self.subTest(field=field):
                result = delegate(replace(self.request, **{field: 0}), worker_runner=self.worker_with(lambda _: None))
                self.assertEqual(result["status"], "error")
                self.assertIn("cap", result["error"])

    def test_hosted_record_has_no_local_caps(self):
        result = _delegation_result(
            self.capped_request(profile="pi-hosted-executor"),
            {"status": "error", "independent_tests": {"passed": False}}, "delegate-test",
        )
        self.assertIsNone(result["local_caps"])

    def supervise(self, command, **limits):
        process = subprocess.Popen(
            command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )
        options = {"timeout_seconds": 30, "cap_seconds": 30, "cap_reached": lambda: False, "poll_seconds": 0.05}
        options.update(limits)
        try:
            return _supervise_worker(process, **options)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()

    def test_supervisor_kills_at_the_time_cap(self):
        started = time.monotonic()
        outcome = self.supervise(["sleep", "30"], cap_seconds=0.3)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual((outcome.capped, outcome.timed_out, outcome.returncode), ("time", False, None))

    def test_supervisor_kills_when_the_token_cap_is_reached(self):
        outcome = self.supervise(["sleep", "30"], cap_reached=lambda: True)
        self.assertEqual((outcome.capped, outcome.timed_out), ("tokens", False))

    def test_supervisor_outer_timeout_wins_when_not_longer_than_the_cap(self):
        outcome = self.supervise(["sleep", "30"], timeout_seconds=0.3, cap_seconds=0.3)
        self.assertEqual((outcome.capped, outcome.timed_out), (None, True))

    def test_supervisor_without_a_time_cap_stops_only_at_the_timeout(self):
        outcome = self.supervise(["sleep", "30"], timeout_seconds=0.3, cap_seconds=None)
        self.assertEqual((outcome.capped, outcome.timed_out), (None, True))

    def test_supervisor_late_poll_reports_the_shorter_time_cap(self):
        # The first reading starts the clock; the next one is already past both deadlines.
        readings = iter([0.0, 5.0])
        with mock.patch("evals.delegate.time.monotonic", side_effect=lambda: next(readings, 5.0)):
            outcome = self.supervise(["sleep", "30"], timeout_seconds=2, cap_seconds=1)
        self.assertEqual((outcome.capped, outcome.timed_out), ("time", False))

    def test_supervisor_returns_output_of_a_finished_worker(self):
        outcome = self.supervise(["sh", "-c", "echo out; echo err >&2; exit 3"])
        self.assertEqual(
            (outcome.returncode, outcome.stdout, outcome.stderr, outcome.capped, outcome.timed_out),
            (3, "out\n", "err\n", None, False),
        )

    def test_reports_added_path_outside_allowed_scope(self):
        def worker_action(attempt):
            (attempt / "generated.txt").write_text("unapproved\n")

        with mock.patch("evals.delegate._independent_tests", return_value={"passed": False}):
            result = delegate(self.request, worker_runner=self.worker_with(worker_action))

        self.assertFalse(result["independent_tests"]["passed"])
        self.assertEqual(result["scope"]["out_of_scope_paths"], ["generated.txt"])
        self.assertIn("new file mode", result["diff"])


class DelegateSettingsTests(unittest.TestCase):
    """The delegate command takes its endpoint from the settings loader."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.config = Path(self.temporary.name) / "config.json"
        self.base = ["--repo", self.temporary.name, "--task", "fix", "--allowed-path", "calc.py",
                     "--test-command", "true"]

    def run_main(self, arguments, config=None):
        if config is not None:
            self.config.write_text(json.dumps(config))
        requests = []
        stderr = []

        def fake_delegate(request, escalation=None):
            requests.append(request)
            return {"status": "passed"}

        with mock.patch.dict(os.environ, {"LOCALGAUGE_CONFIG": str(self.config), "LOCALGAUGE_CAPTURE_STORE": ""}), \
                mock.patch("evals.delegate.delegate", side_effect=fake_delegate), \
                mock.patch("builtins.print", side_effect=lambda *a, **k: stderr.append(a[0]) if k.get("file") else None):
            status = main([*self.base, *arguments])
        return status, requests, "\n".join(str(line) for line in stderr)

    def test_no_model_on_a_single_model_server_uses_the_served_id(self):
        with _SingleModelServer("vendor/served-model:Q4") as server:
            status, [request], _ = self.run_main([], {"endpoint": {"base_url": server.base_url}})

        self.assertEqual(status, 0)
        self.assertEqual(request.model, "vendor/served-model:Q4")
        self.assertEqual(request.base_url, server.base_url)
        self.assertIn("/v1/models", server.paths)

    def test_config_model_and_base_url_are_used_without_detection(self):
        config = {"endpoint": {"base_url": "http://127.0.0.1:9/v1", "model": "cfg/model", "context_window": 4096},
                  "machine_id": "cfg-machine"}
        with mock.patch("evals.settings.get_json", side_effect=AssertionError("detected")):
            status, [request], _ = self.run_main([], config)

        self.assertEqual(status, 0)
        self.assertEqual((request.base_url, request.model), ("http://127.0.0.1:9/v1", "cfg/model"))
        self.assertEqual((request.context_window, request.machine_id), (4096, "cfg-machine"))

    def test_flags_beat_the_config(self):
        config = {"endpoint": {"base_url": "http://127.0.0.1:9/v1", "model": "cfg/model"}}
        with mock.patch("evals.settings.get_json", side_effect=AssertionError("detected")):
            status, [request], _ = self.run_main(
                ["--base-url", "http://127.0.0.1:7/v1", "--model", "flag/model"], config)

        self.assertEqual(status, 0)
        self.assertEqual((request.base_url, request.model), ("http://127.0.0.1:7/v1", "flag/model"))

    def test_the_configured_key_goes_only_to_its_own_origin(self):
        secret = "sk-test-not-a-real-key-0123456789"
        for same_origin in (True, False):
            with self.subTest(same_origin=same_origin), _SingleModelServer("vendor/served-model:Q4") as server, \
                    mock.patch.dict(os.environ, {"MY_ENDPOINT_KEY": secret}):
                configured = server.base_url if same_origin else "http://127.0.0.1:9/v1"
                status, [_request], stderr = self.run_main(
                    ["--base-url", server.base_url],
                    {"endpoint": {"base_url": configured, "api_key_env": "MY_ENDPOINT_KEY"}})

                self.assertEqual(status, 0)
                self.assertEqual(server.authorization, [f"Bearer {secret}"] if same_origin else [None])
                self.assertNotIn(secret, stderr)

    def test_a_multi_model_server_stops_with_the_loader_error(self):
        with _SingleModelServer("a", "b") as server:
            status, requests, stderr = self.run_main(["--base-url", server.base_url])

        self.assertEqual(status, 2)
        self.assertEqual(requests, [])
        self.assertIn("2 models (a, b)", stderr)
        self.assertIn("--model", stderr)

    def test_a_missing_key_variable_stops_before_detection(self):
        config = {"endpoint": {"base_url": "http://127.0.0.1:9/v1", "api_key_env": "LG_TEST_UNSET_KEY"}}
        with mock.patch("evals.settings.get_json", side_effect=AssertionError("detected")):
            status, requests, stderr = self.run_main([], config)

        self.assertEqual(status, 2)
        self.assertEqual(requests, [])
        self.assertIn("LG_TEST_UNSET_KEY is not set", stderr)

    def test_no_config_and_no_server_keeps_the_built_in_endpoint(self):
        with mock.patch("evals.settings.get_json", side_effect=_unreachable):
            status, [request], _ = self.run_main([])

        self.assertEqual(status, 0)
        self.assertEqual((request.base_url, request.model), (settings.BUILTIN_BASE_URL, settings.BUILTIN_MODEL))

    def test_library_callers_keep_their_request_defaults(self):
        request = DelegationRequest(repo=".", task="t", allowed_paths=("a",), test_command=("true",),
                                    timeout_seconds=1)
        self.assertEqual(request.model, DEFAULT_LOCAL_MODEL)
        self.assertEqual(request.base_url, "http://127.0.0.1:8080/v1")
        with mock.patch("evals.settings.resolve", side_effect=AssertionError("resolved")):
            result = delegate(replace(request, profile="frontier"))
        self.assertEqual(result["error"], "unsupported_profile")


if __name__ == "__main__":
    unittest.main()
