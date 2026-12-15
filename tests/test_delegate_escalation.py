import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from evals import capture_store, run_hybrid
from evals.capture_store import Store, count_runs, init_store, record_delegate_run, record_override
from evals.delegate import DelegationRequest, _git_environment, delegate, main, parser
from evals.escalation import Escalation, prepare_escalation
from evals.hosted_executor import HostedExecutor, HostedProviderFailure, HostedWorkerStop
from evals.hosted_privacy import PrivacyRefusal, PrivacyRule, PrivacyStage
from evals.routes import HOSTED_EXECUTOR_MODEL

ROOT = Path(__file__).resolve().parents[1]
# Built at run time so no token-shaped literal is committed.
TOKEN = "fixture" + "Tok3n" * 4
ZERO_BUDGET = {"requests": 0, "blocked_attempts": 0, "connection_failures": 0,
               "connection_failure": False, "roles": {"executor": 0}}
WRONG = "def answer():\n    return 3\n"
RIGHT = "def answer():\n    return 2\n"


def nested_keys(value, key):
    """Paths to every `key` below the top level of a JSON value."""
    found = []

    def walk(node, path):
        if isinstance(node, dict):
            for name, child in node.items():
                if name == key and path:
                    found.append(".".join(path + [name]))
                walk(child, path + [name])
        elif isinstance(node, list):
            for index, child in enumerate(node):
                walk(child, path + [str(index)])

    walk(value, [])
    return found


class EscalationBase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        env = _git_environment()
        for command in (["init", "-q", "--template="], ["config", "user.email", "t@example.invalid"],
                        ["config", "user.name", "T"]):
            subprocess.run(["git", *command], cwd=self.repo, env=env, check=True)
        (self.repo / "calc.py").write_text("def answer():\n    return 1\n")
        (self.repo / "test_calc.py").write_text("# tests live here\n")
        subprocess.run(["git", "add", "calc.py", "test_calc.py"], cwd=self.repo, env=env, check=True)
        subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "baseline"], cwd=self.repo, env=env, check=True)
        self.request = DelegationRequest(
            repo=self.repo, task="Fix answer() to return 2.", allowed_paths=("calc.py",),
            test_command=("python3", "-m", "unittest"), timeout_seconds=30, scratch_dir=self.root / "scratch",
            local_cap_seconds=450, local_cap_tokens=1_000_000,
        )
        self.budget = self.root / "budget.json"
        self.budget.write_text(json.dumps(ZERO_BUDGET))
        self.hosted = HostedExecutor(self.budget, 10, 4, None, {
            "binding": {"token": TOKEN, "endpoint": "https://fixture.invalid/responses"},
            "credential_ref": "ref:benchmark", "resolver": str(self.root / "resolver"), "model": HOSTED_EXECUTOR_MODEL,
        }, {})
        self.escalation = Escalation(hosted=self.hosted, timeout_seconds=60, max_tokens=256, route_sha256="0" * 64,
                                     repo=str(self.repo))
        # The check passes only when calc.py returns 2.
        self.rerun = mock.patch(
            "evals.delegate._independent_tests",
            side_effect=lambda root, state, request: {
                "passed": "return 2" in (root / "calc.py").read_text(), "returncode": 0, "stdout": "", "stderr": "",
            },
        )
        self.rerun.start()

    def tearDown(self):
        mock.patch.stopall()
        self.temporary.cleanup()

    @staticmethod
    def local(content=None, extra=None, **worker):
        def run(attempt, prompt, request):
            if content is not None:
                (attempt / "calc.py").write_text(content)
            for name, text in (extra or {}).items():
                (attempt / name).write_text(text)
            return {"elapsed_wall_seconds": 1.0, "timed_out": False, "tool_calls": 1, "tool_errors": 0,
                    "tool_executions": [], "tokens": {"total_prompt": 10, "generated": 2},
                    "agent_settled": True, "intervention_reasons": [], **worker}
        return run

    def hosted_worker(self, content=RIGHT, seen=None):
        def run(attempt, prompt, **kwargs):
            if seen is not None:
                seen.update({"prompt": prompt, "calc": (attempt / "calc.py").read_text(),
                             "files": sorted(path.name for path in attempt.iterdir())})
            if content is not None:
                (attempt / "calc.py").write_text(content)
            return {"tool_errors": 0, "tool_executions": [], "agent_settled": True, "intervention_reasons": [],
                    "elapsed_wall_seconds": 2.0, "timed_out": False,
                    "tokens": {"requests": 3, "input_tokens": 100, "output_tokens": 20, "reasoning_tokens": None,
                               "cache_read_tokens": None, "usage_by_request": [], "usage_partial": False}}
        return run

    def run_delegate(self, local, hosted=None, request=None, escalation=None):
        hosted_mock = mock.patch("evals.delegate.run_hosted_worker", side_effect=hosted or self.hosted_worker())
        with hosted_mock as called:
            result = delegate(request or self.request, worker_runner=local,
                              escalation=escalation or self.escalation)
        json.dumps(result, allow_nan=False)
        return result, called


class EscalationTests(EscalationBase):
    def test_local_pass_makes_no_hosted_call(self):
        result, hosted = self.run_delegate(self.local(RIGHT))
        hosted.assert_not_called()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["route"], "local")
        self.assertEqual(result["escalation"]["status"], "skipped")
        self.assertEqual(result["escalation"]["reason"], "local_passed")
        self.assertEqual(result["escalation"]["requests"], 0)
        self.assertEqual([attempt["route_step"] for attempt in result["attempts"]], ["local"])

    def test_local_fail_then_hosted_pass_returns_the_hosted_diff(self):
        seen = {}
        result, hosted = self.run_delegate(self.local(WRONG), self.hosted_worker(RIGHT, seen))
        hosted.assert_called_once()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["route"], "local_then_hosted")
        self.assertIn("+    return 2", result["diff"])
        self.assertEqual(result["escalation"]["status"], "passed")
        self.assertEqual(result["escalation"]["requests"], 3)
        self.assertEqual(result["escalation"]["tokens"]["input_tokens"], 100)
        self.assertIn("+    return 3", result["attempt_diffs"]["local"])
        self.assertIn("+    return 2", result["attempt_diffs"]["escalation"])
        self.assertEqual([attempt["route_step"] for attempt in result["attempts"]], ["local", "escalation"])
        self.assertEqual([attempt["status"] for attempt in result["attempts"]], ["failed", "passed"])
        # The hosted worker started from the local attempt, with the note.
        self.assertEqual(seen["calc"], WRONG)
        self.assertIn("earlier attempt", seen["prompt"])
        self.assertIn("+    return 3", seen["prompt"])
        self.assertEqual(result["escalation"]["handoff"]["status"], "applied")
        self.assertEqual(result["escalation"]["local_diff_fate"]["kind"], "discarded")
        self.assertRegex(result["escalation"]["policy_version"], r"^[0-9a-f]{64}$")

    def test_both_fail_keeps_the_local_diff(self):
        result, _ = self.run_delegate(self.local(WRONG), self.hosted_worker("def answer():\n    return 4\n"))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["route"], "local_then_hosted")
        self.assertEqual(result["escalation"]["status"], "failed")
        self.assertIn("+    return 3", result["diff"])
        self.assertEqual(result["diff"], result["attempt_diffs"]["local"])
        self.assertIn("+    return 4", result["attempt_diffs"]["escalation"])

    def test_hosted_leg_that_keeps_the_local_change_records_its_fate(self):
        result, _ = self.run_delegate(self.local(WRONG), self.hosted_worker(None))
        self.assertEqual(result["escalation"]["status"], "failed")
        self.assertEqual(result["escalation"]["local_diff_fate"], {"kind": "used_as_is", "kept_share": 1.0})

    def test_out_of_scope_local_file_is_not_handed_over(self):
        seen = {}
        result, _ = self.run_delegate(self.local(WRONG, {"notes.txt": "scratch\n"}), self.hosted_worker(RIGHT, seen))
        self.assertNotIn("notes.txt", seen["files"])
        self.assertEqual(seen["calc"], WRONG)
        self.assertEqual(result["escalation"]["handoff"]["dropped_out_of_scope"], ["notes.txt"])
        self.assertIn("notes.txt", seen["prompt"])
        self.assertNotIn("+scratch", seen["prompt"])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["files_changed"], ["calc.py"])
        # The local record still holds the whole local diff for the human.
        self.assertIn("notes.txt", result["attempt_diffs"]["local"])

    def test_capped_failure_escalates_and_capped_pass_does_not(self):
        result, hosted = self.run_delegate(self.local(WRONG, capped="time"))
        hosted.assert_called_once()
        self.assertEqual(result["attempts"][0]["capped"], "time")
        self.assertEqual(result["route"], "local_then_hosted")
        result, hosted = self.run_delegate(self.local(RIGHT, capped="tokens"))
        hosted.assert_not_called()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["capped"], "tokens")
        self.assertEqual(result["route"], "local")

    def test_unavailable_hosted_leg_keeps_the_local_diff(self):
        stops = {
            "rate_limited": HostedProviderFailure("rate_limited", http_status=429),
            "auth_rejected": HostedProviderFailure("auth_rejected", http_status=401),
            "budget": HostedWorkerStop("request_cap", "hosted executor request budget exhausted",
                                       {"requests": 2, "input_tokens": 5, "output_tokens": 1}, 1.0),
        }
        for reason, error in stops.items():
            with self.subTest(reason=reason):
                result, _ = self.run_delegate(self.local(WRONG), mock.Mock(side_effect=error))
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["route"], "local_only_hosted_unavailable")
                self.assertEqual(result["escalation"]["status"], "unavailable")
                self.assertEqual(result["escalation"]["reason"], reason)
                self.assertIn("+    return 3", result["diff"])
                self.assertEqual([attempt["route_step"] for attempt in result["attempts"]], ["local"])
                self.assertEqual(result["escalation"]["retryable_later"], reason == "rate_limited")
        self.assertEqual(result["escalation"]["requests"], 2)

    def test_hosted_timeout_is_graded_as_a_failed_attempt(self):
        def slow(attempt, prompt, **kwargs):
            (attempt / "calc.py").write_text(RIGHT)
            raise HostedWorkerStop("timeout", "hosted executor deadline elapsed", {"requests": 1}, 60.0)

        result, _ = self.run_delegate(self.local(WRONG), slow)
        self.assertEqual(result["escalation"]["status"], "failed")
        self.assertEqual(result["attempts"][1]["timed_out"], True)
        self.assertIn("+    return 3", result["diff"])

    def test_unverified_local_attempt_is_skipped(self):
        result, hosted = self.run_delegate(self.local(WRONG), request=replace(self.request, solver_commands=()))
        hosted.assert_not_called()
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["escalation"]["status"], "skipped")
        self.assertEqual(result["escalation"]["reason"], "no_check")
        self.assertEqual(result["route"], "local")

    def test_disabled_check_does_not_escalate_a_failed_attempt(self):
        request = replace(self.request, solver_commands=())
        result, hosted = self.run_delegate(self.local(WRONG, {"notes.txt": "scratch\n"}), request=request)
        hosted.assert_not_called()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["escalation"]["reason"], "no_check")

    def test_check_that_could_not_start_does_not_escalate(self):
        self.rerun.stop()
        with mock.patch("evals.delegate._independent_tests", side_effect=FileNotFoundError("bwrap")):
            result, hosted = self.run_delegate(self.local(WRONG))
        hosted.assert_not_called()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["escalation"]["status"], "skipped")
        self.assertEqual(result["escalation"]["reason"], "check_error")

    def test_local_error_does_not_escalate(self):
        def broken(attempt, prompt, request):
            raise OSError("server is not reachable")

        result, hosted = self.run_delegate(broken)
        hosted.assert_not_called()
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["escalation"]["status"], "skipped")
        self.assertEqual(result["escalation"]["reason"], "local_error")

    def test_handoff_check_output_is_off_by_default(self):
        self.rerun.stop()
        failing = {"passed": False, "returncode": 1, "stdout": "", "stderr": "AssertionError: 3 != 2\n"}
        for include in (False, True):
            with self.subTest(include=include), mock.patch("evals.delegate._independent_tests", return_value=failing):
                seen = {}
                self.run_delegate(self.local(WRONG), self.hosted_worker(None, seen),
                                  escalation=replace(self.escalation, include_check_output=include))
                self.assertEqual("AssertionError: 3 != 2" in seen["prompt"], include)

    def test_scope_only_failure_is_described_as_scope_not_as_a_failed_check(self):
        self.rerun.stop()
        passing = {"passed": True, "returncode": 0, "stdout": "ok example/calc\n", "stderr": ""}
        with mock.patch("evals.delegate._independent_tests", return_value=passing):
            seen = {}
            self.run_delegate(self.local(RIGHT, {"notes.txt": "scratch\n"}), self.hosted_worker(None, seen),
                              escalation=replace(self.escalation, include_check_output=True))
        self.assertIn("changed files outside the allowed paths", seen["prompt"])
        self.assertIn("were not applied: notes.txt", seen["prompt"])
        self.assertNotIn("did not pass the host check", seen["prompt"])
        self.assertNotIn("failed host check", seen["prompt"])
        self.assertNotIn("ok example/calc", seen["prompt"])

    def test_no_change_escalates_when_the_check_passes_at_the_baseline(self):
        self.rerun.stop()
        passing = {"passed": True, "returncode": 0, "stdout": "ok example/calc\n", "stderr": ""}
        with mock.patch("evals.delegate._independent_tests", return_value=passing):
            seen = {}
            result, hosted = self.run_delegate(self.local(None), self.hosted_worker(RIGHT, seen),
                                               escalation=replace(self.escalation, include_check_output=True))
            hosted.assert_called_once()
            self.assertEqual([attempt["failure_reason"] for attempt in result["attempts"]], ["no_change", None])
            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["escalation"]["handoff"]["status"], "empty")
            self.assertIn("made no change", seen["prompt"])
            self.assertNotIn("did not pass the host check", seen["prompt"])
            self.assertNotIn("failed host check", seen["prompt"])
            # A hosted attempt that also does nothing is not a rescue.
            result, _ = self.run_delegate(self.local(None), self.hosted_worker(None))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["escalation"]["status"], "failed")

    def test_large_or_binary_local_diff_is_not_handed_over(self):
        seen = {}
        big = "def answer():\n    return 3\n" + "# padding\n" * 30_000
        result, _ = self.run_delegate(self.local(big), self.hosted_worker(RIGHT, seen))
        self.assertEqual(result["escalation"]["handoff"]["status"], "dropped_too_large")
        self.assertEqual(seen["calc"], "def answer():\n    return 1\n")
        self.assertNotIn("padding", seen["prompt"])
        self.assertEqual(result["escalation"]["local_diff_fate"], {"kind": "not_handed_over", "kept_share": None})

    def test_failed_hand_over_keeps_the_local_result(self):
        with mock.patch("evals.delegate._hand_over", side_effect=OSError("no space left")):
            result, hosted = self.run_delegate(self.local(WRONG))
        hosted.assert_not_called()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["escalation"]["status"], "unavailable")
        self.assertEqual(result["escalation"]["reason"], "hosted_error")
        self.assertIn("+    return 3", result["diff"])

    def test_worker_privacy_refusal_is_not_a_hosted_error(self):
        for missing_denylist in (False, True):
            with self.subTest(missing_denylist=missing_denylist):
                hosted = replace(self.hosted, denylist=self.root / "missing-denylist") if missing_denylist else self.hosted
                process = mock.Mock(pid=42, returncode=1)
                process.poll.return_value = 1
                process.communicate.return_value = ("", "hosted executor request refused by privacy check\n"
                                                    "hosted privacy refusal request denylist:2\n")
                with mock.patch("evals.hosted_executor._popen_with_proxy_token", return_value=process) as launch, \
                     mock.patch("evals.hosted_executor.os.killpg"):
                    result = delegate(self.request, worker_runner=self.local(WRONG),
                                      escalation=replace(self.escalation, hosted=hosted))
                self.assertEqual(launch.call_count, 0 if missing_denylist else 1)
                self.assertEqual(result["escalation"]["reason"], "privacy_refusal")
                self.assertEqual(result["escalation"]["status"], "unavailable")
                self.assertIn("+    return 3", result["diff"])

    def test_refused_combined_record_keeps_the_local_result(self):
        with mock.patch.object(HostedExecutor, "check_record", autospec=True,
                               side_effect=[None, PrivacyRefusal(PrivacyStage.SAVED_RECORD, PrivacyRule.PRIVATE_BINDING)]):
            result, hosted = self.run_delegate(self.local(WRONG))
        hosted.assert_called_once()
        self.assertEqual(result["escalation"]["status"], "unavailable")
        self.assertEqual(result["escalation"]["reason"], "privacy_refusal")
        self.assertEqual(result["escalation"]["requests"], 3)
        self.assertIn("+    return 3", result["diff"])
        self.assertNotIn("attempt_diffs", result)

    def test_escalation_prepared_for_another_source_is_refused(self):
        other = replace(self.escalation, repo=str(self.root / "other"))
        result, hosted = self.run_delegate(self.local(WRONG), escalation=other)
        hosted.assert_not_called()
        self.assertEqual(result["escalation"]["status"], "skipped")
        self.assertEqual(result["escalation"]["reason"], "private_source")


class EscalationPreflightTests(EscalationBase):
    def setUp(self):
        super().setUp()
        self.manifest = self.root / "implement.json"
        self.manifest.write_text((ROOT / "evals" / "routes" / "implement.json").read_text())
        self.hosted_ok = self.root / "hosted-ok.txt"
        self.hosted_ok.write_text(f"# repos that may go to the hosted executor\n{self.repo}\n")
        self.environment = mock.patch.dict(os.environ, {
            "LOCALGAUGE_HOSTED_RESOLVER": str(self.root / "missing-resolver"),
            "LOCALGAUGE_HOSTED_OK_REPOS": str(self.hosted_ok),
        })
        self.environment.start()
        os.environ.pop("LOCALGAUGE_APPROVED_TARGETS", None)

    def test_preflight_failure_runs_local_only(self):
        escalation = prepare_escalation(self.manifest, self.budget, repo=self.repo)
        self.assertIsNone(escalation.hosted)
        result, hosted = self.run_delegate(self.local(WRONG), escalation=escalation)
        hosted.assert_not_called()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["escalation"]["status"], "unavailable")
        self.assertEqual(result["escalation"]["reason"], "preflight")
        self.assertIn("resolver", result["escalation"]["detail"])
        self.assertEqual(result["route"], "local_only_hosted_unavailable")
        self.assertNotIn(str(self.root), json.dumps(result["escalation"]))

    def test_preflight_reuses_the_hybrid_route_preparation(self):
        with mock.patch.object(run_hybrid, "prepare_hosted_executor", return_value=self.hosted) as prepare:
            escalation = prepare_escalation(self.manifest, self.budget, repo=self.repo)
        self.assertIs(escalation.hosted, self.hosted)
        self.assertEqual((escalation.timeout_seconds, escalation.max_tokens), (900, 8192))
        self.assertEqual(prepare.call_args.kwargs["budget_limit"], 20)
        self.assertEqual(prepare.call_args.kwargs["max_requests"], 20)

    def test_manifest_must_be_implement_shaped(self):
        other = self.root / "plan-implement.json"
        other.write_text((ROOT / "evals" / "routes" / "plan-implement.json").read_text())
        escalation = prepare_escalation(other, self.budget, repo=self.repo)
        self.assertEqual(escalation.unavailable["reason"], "preflight")
        self.assertIn("implement", escalation.unavailable["detail"])

    def test_private_source_is_refused_unless_listed_as_hosted_ok(self):
        self.hosted_ok.write_text("# nothing listed\n")
        with mock.patch.object(run_hybrid, "prepare_hosted_executor") as prepare:
            escalation = prepare_escalation(self.manifest, self.budget, repo=self.repo)
            prepare.assert_not_called()
            result, hosted = self.run_delegate(self.local(WRONG), escalation=escalation)
            hosted.assert_not_called()
            self.assertEqual(result["escalation"]["status"], "skipped")
            self.assertEqual(result["escalation"]["reason"], "private_source")
            os.environ.pop("LOCALGAUGE_HOSTED_OK_REPOS")
            self.assertEqual(prepare_escalation(self.manifest, self.budget, repo=self.repo).unavailable["reason"],
                             "private_source")
            prepare.assert_not_called()
            self.hosted_ok.write_text(f"{self.repo / 'subdir'}\n")
            os.environ["LOCALGAUGE_HOSTED_OK_REPOS"] = str(self.hosted_ok)
            self.assertEqual(prepare_escalation(self.manifest, self.budget, repo=self.repo).unavailable["reason"],
                             "private_source")
            prepare.return_value = self.hosted
            self.hosted_ok.write_text(f"{self.repo}\n")
            self.assertIs(prepare_escalation(self.manifest, self.budget, repo=self.repo).hosted, self.hosted)

    def test_public_local_checkout_still_needs_a_listing(self):
        # A local clone of a public repository can hold commits its remote does not.
        self.hosted_ok.write_text("# nothing listed\n")
        store = mock.Mock()
        with mock.patch("evals.escalation.classify_source", return_value=mock.Mock(visibility="public")), \
             mock.patch.object(run_hybrid, "prepare_hosted_executor") as prepare:
            escalation = prepare_escalation(self.manifest, self.budget, repo=self.repo, store=store)
        prepare.assert_not_called()
        self.assertEqual(escalation.unavailable["reason"], "private_source")

    def test_source_check_ignores_inherited_git_variables(self):
        listed = self.root / "listed"
        listed.mkdir()
        subprocess.run(["git", "init", "-q", "--template="], cwd=listed, env=_git_environment(), check=True)
        self.hosted_ok.write_text(f"{listed}\n")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(listed / ".git"), "GIT_WORK_TREE": str(listed)}), \
             mock.patch.object(run_hybrid, "prepare_hosted_executor") as prepare:
            escalation = prepare_escalation(self.manifest, self.budget, repo=self.repo)
        prepare.assert_not_called()
        self.assertEqual(escalation.unavailable["reason"], "private_source")

    def test_denylist_reaches_the_hosted_binding(self):
        denylist = self.root / "denylist.txt"
        denylist.write_text("secret project\n")
        with mock.patch.object(run_hybrid, "prepare_hosted_executor", return_value=self.hosted) as prepare:
            prepare_escalation(self.manifest, self.budget, repo=self.repo, denylist=denylist)
        self.assertEqual(prepare.call_args.kwargs["denylist"], denylist)

    def test_hosted_ok_list_must_live_outside_the_source(self):
        inside = self.repo / "hosted-ok.txt"
        inside.write_text(f"{self.repo}\n")
        os.environ["LOCALGAUGE_HOSTED_OK_REPOS"] = str(inside)
        with mock.patch.object(run_hybrid, "prepare_hosted_executor") as prepare:
            escalation = prepare_escalation(self.manifest, self.budget, repo=self.repo)
        prepare.assert_not_called()
        self.assertEqual(escalation.unavailable["reason"], "preflight")

    def test_hosted_ok_list_must_live_outside_the_checkout(self):
        os.environ["LOCALGAUGE_HOSTED_OK_REPOS"] = str(ROOT / "README.md")
        escalation = prepare_escalation(self.manifest, self.budget, repo=self.repo)
        self.assertEqual(escalation.unavailable["status"], "unavailable")
        self.assertEqual(escalation.unavailable["reason"], "preflight")

    def test_cli_requires_a_budget_file_with_escalate(self):
        base = ["--repo", str(self.repo), "--task", "fix", "--allowed-path", "calc.py", "--test-command", "true"]
        self.assertIsNone(parser().parse_args(base).escalate)
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            main([*base, "--escalate", str(self.manifest)])

    def test_cli_exits_two_when_no_record_can_be_returned_after_a_refusal(self):
        arguments = ["--repo", str(self.repo), "--task", "fix", "--allowed-path", "calc.py",
                     "--test-command", "true", "--model", "fixture/local"]
        with mock.patch.dict(os.environ, {capture_store.STORE_ENV: "", "LOCALGAUGE_CONFIG": str(self.root / "no-config")}), \
             mock.patch("evals.delegate.delegate", side_effect=PrivacyRefusal(PrivacyStage.DELEGATION, 2)), \
             mock.patch("builtins.print") as output:
            self.assertEqual(main(arguments), 2)
        output.assert_called_once_with("hosted privacy refusal delegation denylist:2", file=sys.stderr)

    def test_cli_runs_local_only_when_the_resolver_fails(self):
        arguments = ["--repo", str(self.repo), "--task", "fix", "--allowed-path", "calc.py",
                     "--test-command", "python3 -m unittest", "--scratch-dir", str(self.root / "scratch"),
                     "--escalate", str(self.manifest), "--budget-file", str(self.budget)]
        output = []
        with mock.patch.dict(os.environ, {capture_store.STORE_ENV: "",
                                          "LOCALGAUGE_CONFIG": str(self.root / "no-config.json")}), \
             mock.patch("evals.settings.get_json", side_effect=OSError("no server")), \
             mock.patch("evals.delegate._run_local_worker", side_effect=self.local(WRONG)), \
             mock.patch("evals.delegate.run_hosted_worker") as hosted, \
             mock.patch("builtins.print", side_effect=lambda *args, **kwargs: output.append(args[0])):
            status = main(arguments)
        hosted.assert_not_called()
        self.assertEqual(status, 1)
        document = json.loads(output[0])
        self.assertEqual(document["escalation"]["status"], "unavailable")
        self.assertEqual(document["escalation"]["reason"], "preflight")


    def test_cli_local_model_comes_from_settings_and_hosted_model_from_the_manifest(self):
        config = self.root / "config.json"
        config.write_text(json.dumps({"endpoint": {"base_url": "http://127.0.0.1:9/v1", "model": "cfg/local"}}))
        arguments = ["--repo", str(self.repo), "--task", "fix", "--allowed-path", "calc.py",
                     "--test-command", "python3 -m unittest", "--scratch-dir", str(self.root / "scratch"),
                     "--escalate", str(self.manifest), "--budget-file", str(self.budget)]
        local_requests, hosted_calls, output = [], [], []

        def local(attempt, prompt, request):
            local_requests.append(request)
            return self.local(WRONG)(attempt, prompt, request)

        def hosted(attempt, prompt, **kwargs):
            hosted_calls.append(kwargs)
            return self.hosted_worker()(attempt, prompt, **kwargs)

        with mock.patch.dict(os.environ, {capture_store.STORE_ENV: "", "LOCALGAUGE_CONFIG": str(config)}), \
             mock.patch("evals.settings.get_json", side_effect=AssertionError("detected")), \
             mock.patch("evals.delegate.escalation_policy.prepare_escalation", return_value=self.escalation), \
             mock.patch("evals.delegate._run_local_worker", side_effect=local), \
             mock.patch("evals.delegate.run_hosted_worker", side_effect=hosted), \
             mock.patch("builtins.print", side_effect=lambda *args, **kwargs: output.append(args[0])):
            status = main(arguments)
        self.assertEqual(status, 0)
        self.assertEqual([request.model for request in local_requests], ["cfg/local"])
        self.assertEqual(local_requests[0].base_url, "http://127.0.0.1:9/v1")
        self.assertEqual(len(hosted_calls), 1)
        document = json.loads(output[0])
        self.assertEqual(document["route"], "local_then_hosted")
        models = {attempt["route_step"]: attempt.get("model") for attempt in document["attempts"]}
        self.assertEqual(models, {"local": "cfg/local", "escalation": HOSTED_EXECUTOR_MODEL})

@unittest.skipUnless(shutil.which("node"), "Node is required")
class SharedLedgerTests(EscalationBase):
    """Escalating runs that share one ledger, through preflight, the worker check and the ledger hook."""

    def setUp(self):
        super().setUp()
        self.manifest = self.root / "implement.json"
        route = json.loads((ROOT / "evals" / "routes" / "implement.json").read_text())
        route["roles"]["executor"]["max_requests"] = 12
        route["hosted_request_budget"] = 150
        self.manifest.write_text(json.dumps(route))
        hosted_ok = self.root / "hosted-ok.txt"
        hosted_ok.write_text(f"{self.repo}\n")
        resolver = self.root / "resolver"
        # Build the fixture token at run time; the script holds no token-shaped literal.
        resolver.write_text(f"""#!{sys.executable}
import json, sys, time
json.load(sys.stdin)
print(json.dumps({{"endpoint": "https://fixture.invalid/responses", "token": "fixture-bearer-" + "a" * 24,
                  "expires_at": int(time.time()) + 3600}}))
""")
        resolver.chmod(0o700)
        environment = mock.patch.dict(os.environ, {"LOCALGAUGE_HOSTED_RESOLVER": str(resolver),
                                                   "LOCALGAUGE_HOSTED_OK_REPOS": str(hosted_ok)})
        environment.start()
        os.environ.pop("LOCALGAUGE_APPROVED_TARGETS", None)

    def fake_process(self, requests, content=RIGHT):
        """Stand in for the hosted Pi process: reserve each request through the real ledger hook."""
        hook = ROOT / "bench" / "pi_frontier_budget.cjs"

        def start(envelope, command, *, env, cwd, **kwargs):
            reserved = 0
            for _ in range(requests):
                done = subprocess.run(["node", "-e", "require(process.argv[1]).reserveRequest()", str(hook)],
                                      env=env, capture_output=True, text=True, timeout=10, check=False)
                if done.returncode != 0:
                    break
                reserved += 1
            if reserved == requests:
                (Path(cwd) / "calc.py").write_text(content)
            diagnostics = ["hosted Responses request completed"] * reserved
            if reserved < requests:
                diagnostics.append("hosted budget reservation failed")
            script = ("import sys; print(sys.argv[1]); sys.stderr.write(sys.argv[2])")
            return subprocess.Popen(
                [sys.executable, "-c", script, json.dumps({"type": "agent_settled"}),
                 "".join(line + "\n" for line in diagnostics)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
                start_new_session=True,
            )
        return start

    def escalate_once(self, requests):
        escalation = prepare_escalation(self.manifest, self.budget, repo=self.repo)
        with mock.patch("evals.hosted_executor._popen_with_proxy_token", side_effect=self.fake_process(requests)):
            result = delegate(self.request, worker_runner=self.local(WRONG), escalation=escalation)
        return result["escalation"]

    def ledger(self):
        return json.loads(self.budget.read_text())

    def test_role_cap_counts_from_each_run_start(self):
        first = self.escalate_once(7)
        self.assertEqual(first["status"], "passed", first)
        second = self.escalate_once(7)
        self.assertIn(second["status"], {"passed", "failed"}, second)
        self.assertEqual(self.ledger()["requests"], 14)
        self.assertEqual(self.ledger()["roles"]["executor"], 14)

    def test_role_cap_still_stops_a_run_that_uses_more_than_its_cap(self):
        self.budget.write_text(json.dumps({**ZERO_BUDGET, "requests": 20, "roles": {"executor": 20}}))
        stopped = self.escalate_once(13)
        self.assertEqual((stopped["status"], stopped["reason"]), ("unavailable", "budget"), stopped)
        self.assertEqual((self.ledger()["requests"], self.ledger()["blocked_attempts"]), (32, 1))

    def test_total_budget_still_stops_escalation(self):
        self.budget.write_text(json.dumps({**ZERO_BUDGET, "requests": 145, "roles": {"executor": 145}}))
        stopped = self.escalate_once(7)
        self.assertEqual((stopped["status"], stopped["reason"]), ("unavailable", "budget"), stopped)
        self.assertEqual((self.ledger()["requests"], self.ledger()["blocked_attempts"]), (150, 1))
        refused = self.escalate_once(1)
        self.assertEqual((refused["status"], refused["reason"]), ("unavailable", "preflight"), refused)
        self.assertIn("exhausted or latched", refused["detail"])

    def test_connection_latch_still_stops_escalation(self):
        self.budget.write_text(json.dumps({**ZERO_BUDGET, "connection_failure": True, "connection_failures": 1}))
        refused = self.escalate_once(1)
        self.assertEqual((refused["status"], refused["reason"]), ("unavailable", "preflight"), refused)
        self.assertEqual(self.ledger()["requests"], 0)


class EscalationCaptureTests(EscalationBase):
    def setUp(self):
        super().setUp()
        if capture_store._enclosing_work_tree(self.root / "x") is not None:
            self.skipTest("temporary directory is inside a Git work tree")
        init_store(self.root / "store")
        self.store = Store.open(self.root / "store")

    def capture(self, record):
        return record_delegate_run(
            self.store, repo=self.repo, task=self.request.task, plan=None, allowed_paths=self.request.allowed_paths,
            test_command=self.request.test_command, timeout_seconds=30, record=record,
            started_at="2026-12-09T12:00:00Z", probe=lambda _url: False,
        )

    def test_capture_record_has_no_nested_diffs(self):
        result, _ = self.run_delegate(self.local(WRONG, {"notes.txt": "scratch\n"}))
        captured = self.capture(result)
        run = json.loads(next((self.store.root / "runs").rglob(f"{captured.run_id}.json")).read_text())
        self.assertNotIn("diff", run)
        self.assertNotIn("attempt_diffs", run)
        self.assertEqual(nested_keys(run, "diff"), [])
        self.assertEqual(run["escalation"]["status"], "passed")
        self.assertEqual(run["route"], "local_then_hosted")
        transcript = json.loads((self.store.root / "transcripts" / f"{captured.run_id}.json").read_text())
        self.assertIn("+    return 3", transcript["attempt_diffs"]["local"])

    def test_no_change_run_is_counted_as_unsolved(self):
        with mock.patch("evals.delegate._independent_tests", return_value={"passed": True}):
            result = delegate(self.request, worker_runner=self.local(None))
        self.capture(result)
        [row] = count_runs(self.store)
        self.assertEqual(row["verdict"]["passed"], 0)
        self.assertEqual(row["verdict"]["failed"], 1)
        self.assertEqual(row["route_mix"]["solved_locally"], 0)
        self.assertEqual(row["route_mix"]["local_unsolved"], 1)

    def test_escalated_run_is_not_counted_as_local(self):
        # Both legs fail, so the top-level record is the local attempt's.
        result, _ = self.run_delegate(self.local(WRONG), self.hosted_worker(None))
        result = {**result, "status": "passed"}
        captured = self.capture(result)
        record_override(self.store, captured.run_id, "kept", "fixture")
        unavailable, _ = self.run_delegate(self.local(WRONG), mock.Mock(side_effect=HostedProviderFailure("rate_limited")))
        self.capture({**unavailable, "status": "passed"})
        # A request that was sent before the hosted leg stopped still counts as hosted contact.
        spent, _ = self.run_delegate(self.local(WRONG), mock.Mock(side_effect=HostedWorkerStop(
            "request_cap", "hosted executor request budget exhausted", {"requests": 2}, 1.0)))
        self.capture({**spent, "status": "passed"})
        [row] = count_runs(self.store)
        self.assertEqual(row["endpoint"], {"local": 1, "hosted": 2})
        self.assertEqual(row["n3"], 0)


if __name__ == "__main__":
    unittest.main()
