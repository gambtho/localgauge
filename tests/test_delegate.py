import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from evals.delegate import DelegationRequest, delegate, parser, prepare_repository


class DelegateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=self.repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=self.repo, check=True)
        (self.repo / "calc.py").write_text("def answer():\n    return 1\n")
        (self.repo / "test_calc.py").write_text(
            "import unittest\nimport calc\n\n"
            "class CalcTests(unittest.TestCase):\n"
            "    def test_answer(self):\n"
            "        self.assertEqual(calc.answer(), 2)\n"
        )
        subprocess.run(["git", "add", "calc.py", "test_calc.py"], cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-qm", "baseline"], cwd=self.repo, check=True)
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

    def test_delegate_defaults_to_the_standard_caveling_model(self):
        args = parser().parse_args([
            "--repo", str(self.repo),
            "--task", "fix",
            "--allowed-path", "calc.py",
            "--test-command", "python3 -m unittest",
        ])

        self.assertEqual(args.model, "caveman-so/caveling-2-mini-GGUF:Q4_K_M")

    def test_prepares_committed_head_not_callers_worktree_changes(self):
        (self.repo / "calc.py").write_text("def answer():\n    return 999\n")
        destination = self.root / "prepared"

        prepared = prepare_repository(self.repo, None, destination)

        self.assertEqual((prepared.root / "calc.py").read_text(), "def answer():\n    return 1\n")
        self.assertNotEqual(prepared.ref, "")

    def test_url_requires_an_explicit_ref_before_checkout(self):
        with self.assertRaisesRegex(ValueError, "URL repository requires --ref"):
            prepare_repository("https://github.com/example/repository.git", None, self.root / "url")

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
        self.assertFalse(called)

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

        result = delegate(self.request, worker_runner=self.worker_with(worker_action))

        self.assertEqual(result["status"], "passed")
        self.assertTrue(result["independent_tests"]["passed"])
        self.assertTrue(result["scope"]["within_allowed_paths"])
        self.assertEqual(result["files_changed"], ["calc.py"])
        self.assertIn("diff --git a/calc.py b/calc.py", result["diff"])
        self.assertEqual(result["tool_errors"], 0)
        self.assertEqual(result["worker_tool_executions"][0]["command"], "python3 -m unittest")
        json.dumps(result, allow_nan=False)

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

    def test_reports_added_path_outside_allowed_scope(self):
        def worker_action(attempt):
            (attempt / "generated.txt").write_text("unapproved\n")

        result = delegate(self.request, worker_runner=self.worker_with(worker_action))

        self.assertFalse(result["independent_tests"]["passed"])
        self.assertEqual(result["scope"]["out_of_scope_paths"], ["generated.txt"])
        self.assertIn("new file mode", result["diff"])


if __name__ == "__main__":
    unittest.main()
