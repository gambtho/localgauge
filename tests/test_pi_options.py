"""The experimental Pi options: what they change in a launch and a record, and that they change nothing when off."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals import pi_options
from evals.compare import build_row, infrastructure_stop
from evals.pi_options import MOUNT, PiOptions
from evals.run_task import summarize_attempts, write_summary
from evals.summarize_suite import markdown, summarize_suite
from evals.verdicts import detect_resident_setup
from evals.viewer import setup_label
from tests.test_compare_profile import CHAT, CompareTestCase

# What this suite's launch and setup were before the options existed.
COMMAND_BEFORE = ["/opt/model/profiles/pi-local/pi-local", "--mode", "json", "-p", "Fix it.\n"]
ENVIRONMENT_BEFORE = {
    "PI_LOCAL_BASE_URL", "PI_LOCAL_MODEL", "PI_LOCAL_CONTEXT_WINDOW", "NODE_OPTIONS", "PI_BENCH_CAPTURE",
    "PI_BENCH_SERVER_URL", "PI_BENCH_MAX_TOKENS", "PI_BENCH_CACHE_PROMPT", "PI_BENCH_REDIRECT",
}
SETUP_IDS_BEFORE = {
    "plain": "b0c21dafae85a96c6a30c7553f0792dc871ea5869af4c5dc12b507b1f6d3025d",
    "compare-1": "7752025ef993271ff34e53ad9af40b4b361a5a8497200097f25b11f0abb216e5",
}
LOADED = 'localgauge-option {"option":"%s","event":"loaded"}\n'


class OptionsTestCase(CompareTestCase):
    def setUp(self):
        super().setUp()
        # The stand-in for Pi loads no extension; test_pi_options_real covers what they report.
        patcher = mock.patch.object(PiOptions, "outcome", lambda options, _stderr: ({}, None))
        patcher.start()
        self.addCleanup(patcher.stop)

    def prompt(self, text):
        path = self.root / "prompt.md"
        path.write_text(text)
        return "--append-prompt", str(path)


class UnchangedTests(OptionsTestCase):
    def test_a_run_without_options_is_the_one_it_always_was(self):
        for name, run in (("plain", lambda: self.record(path=CHAT)), ("compare-1", self.local)):
            with self.subTest(name):
                record, launch = run(), self.launches[-1]
                self.assertEqual(launch["command"], COMMAND_BEFORE)
                own = {"PI_BENCH_TEMPERATURE"} if name == "plain" else {"PI_LOCAL_API", "PI_LOCAL_SAMPLING_PARAMS"}
                self.assertEqual(launch["environment"].keys(), ENVIRONMENT_BEFORE | own)
                self.assertEqual(launch["options"], {"read_only_binds": (), "include_pytest": True})
                self.assertEqual(record["setup"]["id"], SETUP_IDS_BEFORE[name])
                saved = "".join(path.read_text() for path in self.record_path.parent.glob("*.json"))
                for new in ("pi_options", "infrastructure_error"):
                    self.assertNotIn(new, saved)


class SelectedTests(OptionsTestCase):
    def test_each_option_reaches_pi_and_gets_its_own_setup_id(self):
        ids = {SETUP_IDS_BEFORE["compare-1"]}
        choices = (("--edit-reminder-seconds", "900"), ("--edit-reminder-seconds", "600"),
                   ("--shell-limit-seconds", "300"), self.prompt("Be brief."))
        for flags in choices:
            record = self.local(*flags)
            self.assertEqual(record["setup"]["pi_options"], record["harness"]["pi_options"])
            summary = json.loads((self.record_path.parent / "summary.json").read_text())
            self.assertEqual(summary["setup"], record["setup"])
            self.assertIn("Experimental Pi options", (self.record_path.parent / "summary.md").read_text())
            ids.add(record["setup"]["id"])
        ids.add(self.local(*self.prompt("Be thorough."))["setup"]["id"])
        self.assertEqual(len(ids), len(choices) + 2)

        launch = self.launches[0]
        self.assertEqual(launch["command"], [COMMAND_BEFORE[0], "--extension", f"{MOUNT}/edit-reminder.cjs", *COMMAND_BEFORE[1:]])
        self.assertEqual(launch["environment"]["LOCALGAUGE_EDIT_REMINDER_SECONDS"], "900")
        ((_folder, target),) = launch["options"]["read_only_binds"]
        self.assertEqual(target, MOUNT)
        self.assertIn("--append-system-prompt", self.launches[-1]["command"])

    def test_a_suite_resumes_only_with_the_same_options(self):
        flags = ("--profile", "compare-1", "--sampling", "{}")
        self.assertEqual(self.suite(*flags, "--shell-limit-seconds", "300", path=CHAT)[0], 0)
        for changed in ((), ("--shell-limit-seconds", "200"), ("--shell-limit-seconds", "300", *self.prompt("Hi."))):
            code, _output, text = self.suite(*flags, *changed, path=CHAT, resume=True)
            self.assertEqual(code, 2)
            self.assertIn("resume settings do not match", text)
        self.assertEqual(self.suite(*flags, "--shell-limit-seconds", "300", path=CHAT, resume=True)[0], 0)
        self.assertEqual(len(self.launches), 1)

    def test_results_with_and_without_an_option_are_never_pooled(self):
        plain, limited = self.local(), self.local("--shell-limit-seconds", "300")
        with self.assertRaisesRegex(ValueError, "different Pi options"):
            summarize_suite([plain, limited], benchmark_commit="c1", selection_seed=0)
        summary = summarize_suite([limited], benchmark_commit="c1", selection_seed=0)
        self.assertEqual(summary["pi_options"], limited["harness"]["pi_options"])
        self.assertIn("shell limit 300 s", markdown(summary))
        for record in (plain, limited):
            record["task_set"]["version"] = "v1"  # The sample task has none, so it could not be compared at all.
        task = mock.Mock(key="sample", display="sample")
        with self.assertRaisesRegex(ValueError, "2 setups"):
            build_row("local", [plain, limited], mock.Mock(tasks=[task]))
        self.assertEqual(setup_label(limited["setup"]), setup_label(plain["setup"]) + " (shell limit 300 s)")

    def test_an_experiment_is_not_taken_for_the_setup_in_daily_use(self):
        self.gets["/props"] = (200, b'{"model_alias": "m", "n_ctx": 65536, "default_generation_settings": {"n_ctx": 65536}}')
        plain, limited = self.local(), self.local("--shell-limit-seconds", "300")
        limited["run_id"] = "zz-later"
        found = detect_resident_setup("http://x/v1", [plain, limited],
                                      get_json=lambda _url: {"model_alias": "m", "n_ctx": 65536})
        self.assertEqual(found["setup_id"], plain["setup"]["id"])

    def test_choices_that_cannot_work_are_refused(self):
        for flags, message in (
            (("--shell-limit-seconds", "0"), "must be positive"),
            (("--edit-reminder-seconds", "900"), "below the attempt's time limit"),  # The default limit is 900 s.
            (self.prompt(" \n"), "is empty"),
        ):
            code, _output, text = self.suite(*flags, path=CHAT)
            self.assertEqual(code, 2)
            self.assertIn(message, text)
        with mock.patch.object(pi_options, "sandbox_backend", return_value="seatbelt"):
            self.assertIn("macOS sandbox", self.suite("--shell-limit-seconds", "9", path=CHAT)[2])
        self.assertEqual(self.launches, [])


# Loads the reminder as Pi would, changes the folder it watches, then reports a tool result.
DRIVE_REMINDER = """
const [extension, folder] = process.argv.slice(1);
const fs = require("node:fs");
const handlers = {};
require(extension)({ on: (name, handler) => { handlers[name] = handler; } });
handlers.session_start({}, { cwd: folder });
fs.rmSync(`${folder}/package`, { recursive: true });
fs.writeFileSync(`${folder}/package`, "now a file");
setTimeout(() => console.log(handlers.tool_result({ content: [] }) === undefined), 50);
"""


class ReminderTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is required")
    def test_a_folder_replaced_by_a_file_is_an_edit(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "package").mkdir()
            (Path(folder) / "package" / "code.py").write_text("x = 1\n")
            done = subprocess.run(
                ["node", "-e", DRIVE_REMINDER, str(pi_options.SOURCES / "edit-reminder.cjs"), folder],
                env={"PATH": os.environ["PATH"], "LOCALGAUGE_EDIT_REMINDER_SECONDS": "0.01"},
                capture_output=True, text=True, timeout=30)
        self.assertEqual(done.stdout.strip(), "true", done.stderr)
        self.assertIn('"edited":true', done.stderr)


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        self.options = PiOptions({"edit_reminder": 900, "shell_limit": 300}, {})
        self.loaded = LOADED % "edit_reminder" + LOADED % "shell_limit"

    def test_a_report_cut_off_by_the_time_limit_is_ignored(self):
        result, error = self.options.outcome(self.loaded + 'localgauge-option {"option":"shell_l')
        self.assertIsNone(error)
        self.assertEqual(result, {"edit_reminder": {"fired": False, "checked_after_seconds": None},
                                  "shell_limit": {"set": 0, "reached": 0}})

    def test_an_unscored_attempt_is_not_counted_as_a_failure(self):
        attempts = [{"attempt": 1, "pass": True}, {"attempt": 2, "pass": False},
                    {"attempt": 3, "pass": None, "infrastructure_error": "broke"}]
        totals = summarize_attempts(attempts)
        self.assertEqual([totals[name] for name in ("pass_count", "fail_count", "infrastructure_stop_count")], [1, 1, 1])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "summary.md"
            write_summary(path, {"attempts": attempts})
            text = path.read_text()
        self.assertIn("Pass rate: 1/2", text)
        self.assertIn("| 3 | not scored |", text)

    def test_every_kind_of_failure_is_an_infrastructure_stop(self):
        for stderr, message in (
            ("", "edit_reminder did not load"),
            (LOADED % "edit_reminder", "shell_limit did not load"),
            (self.loaded + "Extension error (/x/edit-reminder.cjs): boom\n", "boom"),
            (self.loaded + 'localgauge-option {"option":"shell_limit","event":"error","message":"bang"}\n', "bang"),
        ):
            _result, error = self.options.outcome(stderr)
            self.assertIn(message, error)
            # Whatever the task's tests said, and even when the attempt also ran out of time.
            for attempt in ({"pass": True}, {"pass": None, "timed_out": True}):
                self.assertEqual(infrastructure_stop({**attempt, "infrastructure_error": error}), error)


if __name__ == "__main__":
    unittest.main()
