"""Running tasks on a Mac: doctor, records, skipped tasks and taking turns. No test here needs one."""

import contextlib
import json
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from evals import delegate, doctor, run_suite, run_task, sandbox, seatbelt_probes
from evals.schema2 import adapt_result
from evals.summarize_suite import summarize_suite
from evals.validate_real_tasks import validate_manifests
from evals.viewer import ViewerIndex
from evals.viewer_html import render_compare, render_suite
from tests import test_delegate_escalation, test_doctor, test_eval_run_record, test_eval_run_suite, test_route

REPO = Path(__file__).resolve().parents[1]
MAC = {"os": "macos", "backend": "seatbelt"}
LINUX = {"os": "linux", "backend": "bubblewrap"}
UNGRADABLE = "lipgloss-32bit-style-flags"


def on_mac(case, *modules):
    """Make the named modules see the macOS sandbox."""
    for module in (sandbox, *modules):
        patcher = mock.patch.object(module, "sandbox_record", return_value=MAC)
        patcher.start()
        case.addCleanup(patcher.stop)


def suite(run_id, where, **fields):
    return adapt_result({
        "record_type": "suite_summary", "run_id": run_id, "model": "same/model:Q4_K_M", "machine_id": "my-mac",
        **({"sandbox": where} if where else {}), "server": {"alias": "same", "n_ctx": 8192, "total_slots": 1},
        "settings": {"max_tokens": 100}, "task_set": {"id": "set", "version": "v1"},
        "tasks": [{"task": f"task-{task}", "passes": 1, "attempts": 1} for task in range(5)], **fields,
    }, f"{run_id}.json", machine_id="my-mac")


class DoctorTests(test_doctor.DoctorTestCase):
    def setUp(self):
        super().setUp()
        self.found = {"reached": [], "broken": {}, "works_outside": seatbelt_probes.ESCAPES}
        self.git = self.tree.root / "git"
        self.git.touch()
        self.probes = lambda _paths: self.found

    def mac(self, *arguments, **overrides):
        def checks(tools, paths):
            return seatbelt_probes.macos_checks(tools, paths, probes=lambda p: self.probes(p), git=self.git)
        with mock.patch("evals.sandbox.sandbox_backend", return_value="seatbelt"):
            return self.doctor(*arguments, system="Darwin", macos=checks, **overrides)

    def test_without_the_opt_in_it_fails_and_says_how_to_opt_in(self):
        _document, checks = self.doctor(system="Darwin")
        self.assertEqual(checks["platform"]["status"], "fail")
        self.assertIn("LOCALGAUGE_SANDBOX=seatbelt", checks["platform"]["fix"])

    def test_with_the_opt_in_it_passes_and_saves_the_settings(self):
        path = self.write_config({})
        document, checks = self.mac("--write", "--machine-id", "my-mac")
        self.assertTrue(document["written"], checks)
        self.assertNotIn("bwrap", checks)
        saved = json.loads(path.read_text())
        self.assertEqual(saved["machine_id"], "my-mac")
        self.assertEqual(saved["tools"]["node"], str(self.tree.bin / "node"))

    def test_a_failed_probe_is_named_and_nothing_is_saved(self):
        cases = {
            "an escape": ({"reached": ["list your home folder"]}, "sandbox", "list your home folder"),
            "a tool": ({"broken": {"node": "Library not loaded"}}, "sandbox-tools", "node (Library not loaded)"),
        }
        path = self.write_config({})
        for name, (result, check, text) in cases.items():
            with self.subTest(name):
                self.probes = lambda _paths: {**self.found, **result}
                document, checks = self.mac("--write", "--machine-id", "my-mac")
                self.assertEqual(checks[check]["status"], "fail")
                self.assertIn(text, checks[check]["summary"])
                self.assertFalse(document["written"])
                self.assertEqual(path.read_text(), "{}")

    def test_a_sandbox_that_did_not_start_fails(self):
        def probes(_paths):
            raise RuntimeError("sandbox-exec: no such file")
        self.probes = probes
        _document, checks = self.mac()
        self.assertEqual(checks["sandbox"]["status"], "fail")
        self.assertIn("no such file", checks["sandbox"]["summary"])

    def test_a_probe_that_fails_outside_too_does_not_count_as_blocked(self):
        self.write_config({})
        self.found["works_outside"] -= 1
        document, checks = self.mac("--write", "--machine-id", "my-mac")
        self.assertEqual(checks["sandbox"]["status"], "fail")
        self.assertFalse(document["written"])

    def test_missing_git_fails_without_starting_a_sandbox(self):
        self.git.unlink()
        self.probes = lambda _paths: self.fail("the sandbox was started")
        _document, checks = self.mac()
        self.assertEqual((checks["git"]["status"], checks["sandbox"]["status"]), ("fail", "skip"))

    def test_homebrew_tools_come_with_a_warning(self):
        cellar = self.tree.root / "homebrew/Cellar/node/26/bin"
        cellar.mkdir(parents=True)
        (cellar / "node").touch()
        self.tree.tools["node"] = str(cellar / "node")
        _document, checks = self.mac()
        self.assertEqual(checks["homebrew"]["status"], "warn")
        self.assertIn("node from Homebrew", checks["homebrew"]["summary"])

    def test_a_mac_gets_a_label_from_its_chip_and_memory(self):
        def run(command):
            answer = "Apple M4 Pro\n51539607552\n" if command[0].endswith("sysctl") else ""
            return subprocess.CompletedProcess(command, 0, answer, "")
        with mock.patch.object(doctor.Path, "read_text", side_effect=FileNotFoundError):
            self.assertEqual(doctor.suggest_machine_id(run), "apple-m4-pro-48gb")


class SeparateResultsTests(unittest.TestCase):
    def test_only_the_macos_sandbox_changes_the_setup_id(self):
        old, linux, mac = suite("old", None), suite("linux", LINUX), suite("mac", MAC)
        self.assertEqual(old["setup"], linux["setup"])
        self.assertNotEqual(mac["setup"]["id"], linux["setup"]["id"])

    def test_one_summary_never_mixes_sandboxes(self):
        rows = [{"task": name, "attempts": [{"attempt": 1, "pass": True}], **where}
                for name, where in (("a", {}), ("b", {"sandbox": MAC}))]
        with self.assertRaisesRegex(ValueError, "different sandboxes"):
            summarize_suite(rows, benchmark_commit="c", selection_seed=1)
        self.assertEqual(summarize_suite(rows[1:], benchmark_commit="c", selection_seed=1)["sandbox"], MAC)

    def test_the_viewer_gives_no_verdict_across_sandboxes_on_one_machine(self):
        records = [suite("linux", LINUX), suite("mac", MAC)]
        linux, mac = (record["setup"]["id"] for record in records)
        index = ViewerIndex(records, {"failed": 0, "files": []}, machines={}, repo_root=REPO, resident_setup_id=linux)
        page = index.compare(linux, mac, "set")
        self.assertEqual((page["status"], page["verdict"]), ("different_sandboxes", None))
        html = render_compare(index, page, "set=set")
        self.assertIn("different sandboxes", html)
        self.assertIn("macos/seatbelt", html)
        self.assertNotIn("0 pts", html)
        row = next(row for row in index.overview("set")["rows"] if row["setup_id"] == mac)
        self.assertIsNone(row["verdict"])
        self.assertEqual(row["comparison_unknown_reason"], "tasks ran in a different sandbox")
        elsewhere = {**records[1], "machine_id": "other-mac"}
        index = ViewerIndex([records[0], elsewhere], {"failed": 0, "files": []}, machines={}, repo_root=REPO)
        page = index.compare(linux, mac, "set")
        self.assertEqual(page["status"], "different_machines")
        self.assertNotIn("0 pts", render_compare(index, page, "set=set"))


class RouteTests(test_route.RouteTestCase):
    def test_runs_from_two_sandboxes_are_not_pooled(self):
        mac, linux = suite("mac", MAC)["setup"], suite("linux", LINUX)["setup"]
        self.add_run("on-mac", [("evals/tasks/real/bugfix-dhlisting-json", 1, 1)], setup=mac["id"])
        self.add_run("on-linux", [("evals/tasks/real/ci-paths-filter", 1, 1)], setup=linux["id"])
        self.assertEqual(self.policy(setup=mac["id"])["sources"], ["on-mac"])


class RecordTests(test_eval_run_record.RunRecordTestCase):
    def test_a_record_says_where_its_tasks_ran(self):
        on_mac(self, run_task)
        record = self.run_task()
        self.assertEqual(record["sandbox"], MAC)
        self.assertEqual(record["setup"]["sandbox"], MAC)

    def test_an_ungradable_task_is_skipped_with_its_reason(self):
        on_mac(self, run_task)
        listed = self.root / "ungradable.json"
        listed.write_text(json.dumps({"macos": {"sample": "needs a 32-bit system"}}))
        with mock.patch.object(sandbox, "UNGRADABLE_PATH", listed), mock.patch("sys.stderr") as stderr:
            record = self.run_task()
        self.assertEqual((record["skipped"], record["attempts"]), ("needs a 32-bit system", []))
        self.assertEqual(record["summary"]["fail_count"], 0)
        self.assertIn("needs a 32-bit system", "".join(call.args[0] for call in stderr.write.call_args_list))
        self.assertIn("Skipped: needs a 32-bit system",
                      self.record_path.with_name(f"{self.record_path.stem}-summary.md").read_text())

    def test_the_mac_users_temp_folder_is_not_kept(self):
        folder = str(self.root.resolve())
        with mock.patch.object(run_task, "_user_temp_folder", return_value=folder):
            kept = run_task.make_result_portable({"stderr": f"{folder}/lg-1/tmp/x failed"}, repo_root=REPO)
        self.assertEqual(kept, {"stderr": "<temp>/lg-1/tmp/x failed"})


class DelegationTests(test_delegate_escalation.EscalationBase):
    def test_a_failed_start_is_not_filed_under_linux(self):
        on_mac(self, delegate)

        def stopped(*_args):
            raise RuntimeError("the worker did not start")
        result = delegate.delegate(self.request, worker_runner=stopped)
        self.assertEqual((result["status"], result["sandbox"], result["setup"]["sandbox"]), ("error", MAC, MAC))

    def test_a_wrong_sandbox_setting_is_reported(self):
        with mock.patch.dict("os.environ", {"LOCALGAUGE_SANDBOX": "typo"}):
            result = delegate.delegate(self.request, worker_runner=self.local())
        self.assertEqual(result["status"], "error")
        self.assertIn("not 'typo'", result["error"])

    def test_local_and_hosted_grading_each_take_a_turn(self):
        turns, graded_in_turn = [], []

        @contextlib.contextmanager
        def turn():
            turns.append(True)
            yield
            turns.pop()

        def check(root, _state, _request):
            graded_in_turn.append(bool(turns))
            return {"passed": "return 2" in (root / "calc.py").read_text(), "returncode": 0, "stdout": "", "stderr": ""}
        with mock.patch.object(delegate, "attempt_turn", turn), \
             mock.patch.object(delegate, "_independent_tests", side_effect=check):
            result, _hosted = self.run_delegate(self.local(test_delegate_escalation.WRONG))
        self.assertEqual(result["route"], "local_then_hosted")
        self.assertEqual(graded_in_turn, [True, True])


class SuiteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name) / "run"

    def run_suite(self, *fixtures, extra=()):
        started = []

        def evaluator(args):
            started.append(Path(args.fixture).name)
            code = test_eval_run_suite.SuiteRunnerTests._fake_task_result(args)
            path = Path(args.output_dir) / f"{started[-1]}.json"
            document = {**json.loads(path.read_text()), "sandbox": MAC}
            if reason := sandbox.ungradable_reason(started[-1]):
                document.update(skipped=reason, attempts=[])
            path.write_text(json.dumps(document))
            return code
        args = run_suite.parser().parse_args([
            *fixtures, "--base-url", "http://127.0.0.1:9/v1", "--model", "m", "--attempts", "1",
            "--context-window", "8192", "--output-dir", str(self.output), *extra])
        return run_suite.run(args, evaluator=evaluator), started

    def test_more_than_one_attempt_at_a_time_is_refused_before_anything_runs(self):
        on_mac(self, run_suite)
        with self.assertRaisesRegex(ValueError, "one attempt at a time"):
            self.run_suite("evals/tasks/polyglot/go-octal", extra=("--concurrency", "2"))
        self.assertFalse(self.output.exists())

    def test_a_skipped_task_is_listed_and_not_counted(self):
        on_mac(self, run_suite)
        tasks = (f"evals/tasks/real/{UNGRADABLE}", "evals/tasks/real/ci-paths-filter")
        self.assertEqual(self.run_suite(*tasks), (0, [UNGRADABLE, "ci-paths-filter"]))
        summary = json.loads((self.output / "summary.json").read_text())
        self.assertEqual((summary["overall"]["passes"], summary["overall"]["attempts"]), (1, 1))
        self.assertEqual([row["task"] for row in summary["skipped_tasks"]], [UNGRADABLE])
        self.assertEqual(summary["sandbox"], MAC)
        self.assertIn(UNGRADABLE, (self.output / "summary.md").read_text())
        self.assertEqual(self.run_suite(*tasks, extra=("--resume",)), (0, []))

    def test_a_suite_of_skipped_tasks_shows_why_and_no_rate(self):
        on_mac(self, run_suite)
        self.run_suite(f"evals/tasks/real/{UNGRADABLE}")
        text = (self.output / "summary.md").read_text()
        self.assertNotIn("0.0%", text)
        self.assertIn("macos/seatbelt", text)
        index = ViewerIndex.from_paths([self.output], repo_root=REPO)
        (run_id,) = index.suites
        page = render_suite(index, index.suite(run_id), "")
        self.assertIn(UNGRADABLE, page)
        self.assertIn("32-bit", page.split("Skipped tasks")[1])
        self.assertNotIn("0.0 s", page)

    def test_a_mac_run_cannot_be_resumed_on_linux(self):
        with mock.patch.object(run_suite, "sandbox_record", return_value=MAC):
            self.run_suite("evals/tasks/polyglot/go-octal")
        with mock.patch.object(run_suite, "sandbox_record", return_value=LINUX), \
             self.assertRaisesRegex(ValueError, "resume settings do not match"):
            self.run_suite("evals/tasks/polyglot/go-octal", extra=("--resume",))

    def test_reference_checks_skip_it_too(self):
        on_mac(self)
        result = validate_manifests([REPO / f"evals/tasks/real/{UNGRADABLE}/task.json"], self.output, True)
        self.assertFalse(result["pass"])  # Nothing was checked.
        self.assertEqual(list(result["skipped"]), [UNGRADABLE])


class UngradableListTests(unittest.TestCase):
    def test_every_listed_task_exists_and_linux_skips_none(self):
        for tasks in json.loads(sandbox.UNGRADABLE_PATH.read_text()).values():
            for task in tasks:
                self.assertTrue((REPO / "evals/tasks/real" / task / "task.json").is_file(), task)
        with mock.patch.object(sandbox, "sandbox_record", return_value=LINUX):
            self.assertIsNone(sandbox.ungradable_reason(UNGRADABLE))


class TurnTests(unittest.TestCase):
    def test_a_second_attempt_waits_until_the_first_ends(self):
        with tempfile.TemporaryDirectory() as folder, \
             mock.patch.object(sandbox, "sandbox_backend", return_value="seatbelt"), mock.patch("sys.stderr") as stderr:
            waiting, order = threading.Event(), []
            stderr.write.side_effect = lambda _text: waiting.set()

            def second():
                with sandbox.attempt_turn(folder):
                    order.append("second")
            thread = threading.Thread(target=second)
            with sandbox.attempt_turn(folder):
                thread.start()
                self.assertTrue(waiting.wait(10))
                order.append("first")
            thread.join(10)
        self.assertEqual(order, ["first", "second"])


if __name__ == "__main__":
    unittest.main()
