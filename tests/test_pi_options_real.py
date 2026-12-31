"""The Pi options in the real Bubblewrap sandbox, with real Pi and a scripted server in place of a model.

Skipped unless PI_EVAL_PI_RELEASE names a release of the default Pi version, because CI has none.
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from evals import pi_options, run_suite, run_task
from evals.sandbox import PI_VERSION, pi_version

TASK = "evals/tasks/polyglot/python-bowling"
RELEASE = os.environ.get("PI_EVAL_PI_RELEASE")


def bash(command, **arguments):
    return "bash", {"command": command, **arguments}


@unittest.skipUnless(shutil.which("bwrap") and RELEASE and pi_version(Path(RELEASE)) == PI_VERSION,
                     f"requires bwrap and PI_EVAL_PI_RELEASE with Pi {PI_VERSION}")
class RealPiTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.runs = 0
        test = self

        class Model(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.answer("application/json", {
                    "/props": b'{"default_generation_settings": {"n_ctx": 65536}, "total_slots": 1}',
                    "/slots": b'[{"is_processing": false}]',
                }.get(self.path.split("?")[0], b"{}"))

            def do_POST(self):  # noqa: N802
                test.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                step = len(test.requests) - 1
                if step < len(test.script):
                    name, arguments = test.script[step]
                    call = {"index": 0, "id": f"call-{step}", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)}}
                    delta, finish = {"role": "assistant", "tool_calls": [call]}, "tool_calls"
                else:
                    delta, finish = {"role": "assistant", "content": "Done."}, "stop"
                usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
                self.answer("text/event-stream", b"".join(
                    b"data: " + json.dumps({"id": "c", "object": "chat.completion.chunk", "model": "stand-in", **chunk}).encode() + b"\n\n"
                    for chunk in ({"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                                  {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                                  {"choices": [], "usage": usage})) + b"data: [DONE]\n\n")

            def answer(self, kind, body):
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def attempt(self, *flags, script=(), code=0, suite=False):
        """Run one attempt whose model makes the calls in ``script`` and then stops."""
        self.requests, self.script, self.runs = [], script, self.runs + 1
        output = self.root / f"results-{self.runs}"
        argv = ["run", *([TASK] if suite else ["--fixture", TASK]), "--attempts", "1", "--model", "stand-in",
                "--base-url", f"http://127.0.0.1:{self.server.server_port}/v1", "--output-dir", str(output),
                "--scratch-dir", str(self.root / "scratch"), *flags]
        printed = io.StringIO()
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(printed), \
             contextlib.redirect_stderr(printed), \
             mock.patch.dict(os.environ, {"LOCALGAUGE_CONFIG": str(self.root / "no-config.json")}):
            self.assertEqual((run_suite if suite else run_task).main(), code, printed.getvalue())
        (path,) = (path for path in output.glob("*.json") if path.name not in {"suite-run.json", "summary.json"})
        self.record = json.loads(path.read_text())
        return self.record["attempts"][0]

    def tool_results(self):
        """Return what the model was told after each of its calls."""
        return [message["content"] if isinstance(message["content"], str)
                else "".join(block["text"] for block in message["content"])
                for message in self.requests[-1]["messages"] if message["role"] == "tool"]

    def test_the_reminder_comes_once_with_the_first_result_after_its_time(self):
        # New files, inside or outside the task folder, are not edits.
        used = self.attempt("--edit-reminder-seconds", "3", script=[
            bash("echo x > /tmp/probe.py; echo x > probe.py"), bash("sleep 4"), bash("echo later"), bash("env"),
        ])["pi_options"]["edit_reminder"]
        before, first, second, environment = self.tool_results()
        self.assertNotIn("Reminder:", before)
        self.assertRegex(first, r"Reminder: about \d+ seconds of the limited time")
        self.assertNotIn("Reminder:", second)
        self.assertNotIn("LOCALGAUGE", environment)
        self.assertTrue(used["fired"])
        self.assertGreaterEqual(used["checked_after_seconds"], 3)

    def test_an_edit_by_tool_or_by_shell_stops_the_reminder(self):
        for name, call in (("write", ("write", {"path": "bowling.py", "content": "x = 1\n"})),
                           ("shell", bash("echo '# edited' >> bowling.py")),
                           ("shell, same time stamp", bash("touch -r bowling.py /tmp/t; echo >> bowling.py; touch -r /tmp/t bowling.py"))):
            with self.subTest(name):
                used = self.attempt("--edit-reminder-seconds", "2", script=[call, bash("sleep 3")])["pi_options"]
                self.assertNotIn("Reminder:", "".join(self.tool_results()))
                self.assertFalse(used["edit_reminder"]["fired"])
                self.assertIsNotNone(used["edit_reminder"]["checked_after_seconds"])

    def test_the_shell_limit_applies_only_where_the_model_gave_none(self):
        used = self.attempt("--shell-limit-seconds", "2", script=[
            bash("sleep 30"), bash("sleep 3; echo finished", timeout=20), bash("sleep 30", timeout=1), bash("echo quick"),
        ])["pi_options"]["shell_limit"]
        stopped, longer, shorter, quick = self.tool_results()
        self.assertIn("Command timed out after 2 seconds", stopped)
        self.assertIn("finished", longer)
        self.assertIn("Command timed out after 1 seconds", shorter)
        self.assertIn("quick", quick)
        self.assertEqual(used, {"set": 2, "reached": 1})
        calls = [json.loads(call["function"]["arguments"]) for message in self.requests[-1]["messages"]
                 for call in message.get("tool_calls") or ()]
        self.assertEqual(calls[0], {"command": "sleep 30"}, "the model must not see a limit it didn't give")

    def test_a_hanging_command_is_stopped_with_no_flag_given(self):
        with mock.patch.object(pi_options, "DEFAULT_SHELL_LIMIT_SECONDS", 2):
            used = self.attempt(script=[bash("sleep 60"), bash("sleep 3; echo finished", timeout=20)])["pi_options"]
        stopped, longer = self.tool_results()
        self.assertIn("Command timed out after 2 seconds", stopped)
        self.assertIn("finished", longer)
        self.assertEqual(used, {"shell_limit": {"set": 1, "reached": 1}})

    def test_running_out_of_time_is_still_the_models_result(self):
        attempt = self.attempt("--timeout-seconds", "6", "--edit-reminder-seconds", "2", "--shell-limit-seconds", "60",
                               script=[bash("sleep 3"), bash("sleep 50")])
        self.assertIs(attempt["pass"], False)
        self.assertEqual(attempt["failure_category"], "timeout")
        self.assertTrue(attempt["pi_options"]["edit_reminder"]["fired"])
        self.assertEqual(attempt["pi_options"]["shell_limit"], {"set": 2, "reached": 0})

    def test_only_the_added_text_changes_the_first_request(self):
        self.attempt("--shell-limit-seconds", "0")
        (plain,) = self.requests
        extra = self.root / "extra.md"
        extra.write_text("Always whistle while you work.\n")
        self.attempt()
        self.assertEqual(self.requests, [plain])
        flags = ("--edit-reminder-seconds", "60", "--shell-limit-seconds", "60")
        self.attempt(*flags)
        self.assertEqual(self.requests, [plain])
        self.attempt(*flags, "--append-prompt", str(extra))
        self.assertIn("Always whistle while you work.", json.dumps(self.requests[0]["messages"][0]))
        self.assertEqual(self.requests[0]["messages"][1:], plain["messages"][1:])

    def test_a_compare_1_suite_takes_the_options(self):
        attempt = self.attempt("--profile", "compare-1", "--sampling", "{}", "--shell-limit-seconds", "2",
                               script=[bash("sleep 30")], suite=True)
        self.assertEqual(attempt["pi_options"], {"shell_limit": {"set": 1, "reached": 1}})
        self.assertTrue(self.record["comparison"]["eligible"])
        self.assertIn("pi_options", self.record["setup"])

    def test_a_broken_extension_is_an_infrastructure_error(self):
        real = pi_options.SOURCES / "edit-reminder.cjs"
        for name, source, message in (
            ("does not load", "module.exports = () => { throw new Error('broke at load'); };", "broke at load"),
            ("throws later", real.read_text().replace("checked = true;", "throw new Error('broke later');"), "broke later"),
        ):
            with self.subTest(name):
                folder = self.root / f"broken-{len(name)}"
                folder.mkdir()
                (folder / "edit-reminder.cjs").write_text(source)
                with mock.patch.object(pi_options, "SOURCES", folder):
                    attempt = self.attempt("--edit-reminder-seconds", "1", "--shell-limit-seconds", "0",
                                           script=[bash("sleep 2")], code=1)
                self.assertIsNone(attempt["pass"])
                self.assertEqual(attempt["failure_category"], "infrastructure_error")
                self.assertIn(message, attempt["infrastructure_error"])
                self.assertIn(message, self.record["aborted"])


if __name__ == "__main__":
    unittest.main()
