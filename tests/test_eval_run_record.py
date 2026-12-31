"""What a task-run record says about the run itself: harness, prepared files, limits and the submitted patch."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from evals.run_task import evaluate
from evals.schema2 import adapt_result
from evals.submission import prepared_tree_sha256
from evals.task import prepare_attempt
from evals.viewer import ViewerIndex
from evals.viewer_html import render_attempt
from tests.test_eval_ignored_files import FIXED, make_task, run_on_host

REPO = Path(__file__).resolve().parents[1]
NEW_ROOT_FIELDS = ("harness",)
NEW_ATTEMPT_FIELDS = ("prepared_sha256", "limit_stop", "sent_settings", "submitted_patch")
# The id this exact setup had before the fields above existed.
SETUP_ID_BEFORE = "bd97dd5cc472e97d06c50d4eba54d0d1b598bc16ac8c155143d3f7b1b4665553"

# Stands in for Pi inside the sandbox: asks the model once through the proxy,
# edits the task folder, then reports the stop reason the model server gave.
FAKE_PI = """
import http.client, json, os, pathlib, socket, sys, time
plan = json.loads(sys.argv[1])
task = pathlib.Path(sys.argv[2])
token = os.read(int(sys.argv[4]), 200).decode()
for body in plan["requests"]:
    connection = http.client.HTTPConnection("localhost")
    connection.sock = socket.socket(socket.AF_UNIX)
    connection.sock.connect(sys.argv[3])
    connection.request("POST", "/v1/chat/completions", json.dumps(body),
                       {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    connection.getresponse().read()
for name, text in plan["write"].items():
    (task / name).parent.mkdir(parents=True, exist_ok=True)
    (task / name).write_bytes(text.encode("latin-1"))
for name in plan["delete"]:
    (task / name).unlink()
for name in plan["executable"]:
    (task / name).chmod(0o755)
for reason in plan["stop_reasons"]:
    print(json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [], "stopReason": reason}}))
print(json.dumps({"type": "agent_settled"}), flush=True)
time.sleep(plan["sleep"])
"""

REQUEST = {
    "model": "example/model", "stream": True, "temperature": 0, "max_tokens": 64, "cache_prompt": False,
    "messages": [{"role": "user", "content": "PRIVATE PROMPT TEXT"}], "tools": [{"name": "read"}],
}


class ModelServer(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers["Content-Length"]))
        body = b'data: {"usage":{"prompt_tokens":10,"completion_tokens":5}}\n\ndata: [DONE]\n\n'
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class RunRecordTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.fixture = self.root / "fixture"
        self.fixture.mkdir()
        (self.fixture / "TASK.md").write_text("Fix it.\n")
        (self.fixture / "main.txt").write_text("broken\n")
        (self.fixture / "old.txt").write_text("remove me\n")
        (self.fixture / ".gitignore").write_text("*.out\n")
        (self.fixture / "acceptance.json").write_text(json.dumps({
            "name": "sample", "language": "python", "test_paths": [], "criteria": [],
            "allowed_paths": ["main.txt", "old.txt", "new.txt", "built.out", "run.sh"],
            "test_command": [sys.executable, "-c", "open('main.txt').read()"],
        }))
        self.release = self.root / "pi-release"
        package = self.release / "node_modules" / "@earendil-works" / "pi-coding-agent"
        package.mkdir(parents=True)
        (package / "package.json").write_text('{"version": "9.8.7"}')
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ModelServer)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.results = self.root / "results"

    def run_task(self, *, timeout_seconds=30, attempts=1, headroom=None, **plan):
        plan = {"requests": [REQUEST], "write": {"main.txt": "fixed\n"}, "delete": [], "executable": [],
                "stop_reasons": ["stop"], "sleep": 0, **plan}

        def sandbox(_paths, *, task_dir, inner_command, inference_socket=None, extra_env=None, **_kwargs):
            if inference_socket is None:
                return inner_command
            return [sys.executable, "-c", FAKE_PI, json.dumps(plan), str(task_dir), str(inference_socket),
                    extra_env["PI_BENCH_TOKEN_FD"]]

        args = argparse.Namespace(
            fixture=str(self.fixture), output_dir=str(self.results), model="example/model",
            base_url=f"http://127.0.0.1:{self.server.server_port}/v1", context_window=4096, attempts=attempts,
            max_tokens=64, timeout_seconds=timeout_seconds, scratch_dir=self.root / "scratch",
            server_command="llama serve -hf example/model --ctx-size 4096 --parallel 1",
            _headroom=headroom,
        )
        before = set(self.results.glob("*.json"))
        with mock.patch("evals.run_task.server_metadata", return_value={"n_ctx": 4096, "build": "b1"}), \
             mock.patch("evals.run_task.ensure_slot_available"), \
             mock.patch("evals.run_task.wait_for_slot_idle", return_value=0.0), \
             mock.patch("evals.run_task.SandboxPaths.from_repo", return_value=mock.Mock(pi_release=self.release)), \
             mock.patch("evals.run_task.build_bwrap_command", side_effect=sandbox):
            evaluate(args)
        (self.record_path,) = set(self.results.glob("*.json")) - before
        record = json.loads(self.record_path.read_text())
        self.assertIsNone(record["aborted"])
        return record


class HarnessTests(RunRecordTestCase):
    def test_record_names_the_pi_version_and_the_settings_pi_ran_with(self):
        record = self.run_task()

        self.assertEqual(record["harness"], {
            "pi_version": "9.8.7",
            "pi_source": "sandbox_release",
            "context_window": 4096,
            "compaction": {"enabled": True, "reserveTokens": 8192, "keepRecentTokens": 12000},
            "context_files": True,
            "max_tokens": 64,
            "timeout_seconds": 30,
        })

    def test_attempt_lists_the_sampling_and_effort_that_reached_the_server(self):
        later = {**REQUEST, "cache_prompt": True}
        louder = {**REQUEST, "reasoning_effort": "high", "top_p": 0.9}
        attempt = self.run_task(requests=[REQUEST, later, louder])["attempts"][0]

        self.assertEqual(attempt["sent_settings"], [
            {"temperature": 0, "max_tokens": 64},
            {"temperature": 0, "max_tokens": 64, "reasoning_effort": "high", "top_p": 0.9},
        ])
        self.assertNotIn("PRIVATE PROMPT TEXT", self.record_path.read_text())


    def test_a_setting_the_proxy_does_not_know_is_still_visible(self):
        attempt = self.run_task(requests=[{**REQUEST, "xtc_probability": 0.5, "user": "PRIVATE NAME"}])["attempts"][0]

        self.assertEqual(attempt["sent_settings"], [
            {"temperature": 0, "max_tokens": 64, "xtc_probability": 0.5, "user": "<not recorded>"},
        ])

    def test_settings_of_a_request_that_never_left_are_not_listed(self):
        self.server.shutdown()
        self.server.server_close()
        self.assertEqual(self.run_task()["attempts"][0]["sent_settings"], [])


class PreparedFilesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tree = self.root / "tree"
        (self.tree / "pkg").mkdir(parents=True)
        (self.tree / "pkg" / "main.py").write_text("print(1)\n")
        (self.tree / "run.sh").write_text("true\n")
        (self.tree / "link").symlink_to("pkg/main.py")
        self.original = prepared_tree_sha256(self.tree)

    def test_two_preparations_of_one_task_match(self):
        (self.tree / "acceptance.json").write_text("{}")
        (self.tree / "link").unlink()
        first, second = (prepare_attempt(self.tree, self.root / name) for name in ("first", "second"))
        (second / ".git" / "extra").write_text("only in one .git")

        self.assertEqual(prepared_tree_sha256(first), prepared_tree_sha256(second))
        self.assertEqual(prepared_tree_sha256(first), prepared_tree_sha256(self.tree))

    def test_any_change_to_the_files_changes_the_hash(self):
        def relink(target):
            (self.tree / "link").unlink()
            (self.tree / "link").symlink_to(target)

        changes = {
            "content": lambda: (self.tree / "pkg" / "main.py").write_text("print(2)\n"),
            "executable bit": lambda: (self.tree / "run.sh").chmod(0o755),
            "symlink target": lambda: relink("run.sh"),
            "name": lambda: (self.tree / "run.sh").rename(self.tree / "go.sh"),
        }
        seen = {self.original}
        for name, change in changes.items():
            with self.subTest(name):
                change()
                digest = prepared_tree_sha256(self.tree)
                self.assertNotIn(digest, seen)
                seen.add(digest)

    def test_modes_that_follow_the_umask_do_not_count(self):
        (self.tree / "run.sh").chmod(0o600)
        self.assertEqual(prepared_tree_sha256(self.tree), self.original)


class LimitStopTests(RunRecordTestCase):
    def test_says_which_limit_ended_the_attempt(self):
        cases = {
            "finished": (dict(stop_reasons=["toolUse", "stop"]), "none"),
            "cut off at the end": (dict(stop_reasons=["toolUse", "length"]), "token_limit"),
            "cut off once but went on": (dict(stop_reasons=["length", "stop"]), "none"),
            "out of time": (dict(stop_reasons=["toolUse"], sleep=60, timeout_seconds=2), "time_limit"),
            "no reply to judge by": (dict(stop_reasons=[]), None),
        }
        for name, (plan, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.run_task(**plan)["attempts"][0]["limit_stop"], expected)


class SubmittedPatchTests(RunRecordTestCase):
    def test_attempt_records_the_hash_of_the_files_it_started_from(self):
        record = self.run_task(attempts=2)
        self.assertEqual([attempt["prepared_sha256"] for attempt in record["attempts"]],
                         [prepared_tree_sha256(self.fixture)] * 2)

    def replay(self, patch: Path) -> Path:
        replayed = self.root / "replayed"
        shutil.copytree(self.fixture, replayed)
        subprocess.run(["git", "apply", "--whitespace=nowarn", str(patch)], cwd=replayed, check=True,
                       env={**os.environ, "GIT_CEILING_DIRECTORIES": str(self.root)})
        return replayed

    def test_saved_patch_rebuilds_the_graded_files(self):
        record = self.run_task(
            write={"main.txt": "fixed\r\n/home/sandbox\n", "new.txt": "added\n", "built.out": "ignored by git\n",
                   "run.sh": "\x00\xff", ".gitattributes": "* text=auto\n"},
            delete=["old.txt"], executable=["run.sh"],
        )

        saved = record["attempts"][0]["submitted_patch"]
        patch = self.record_path.parent / saved["file"]
        self.assertEqual(saved["file"], f"{self.record_path.stem}-attempt-1.patch")
        self.assertEqual(saved["bytes"], patch.stat().st_size)
        self.assertEqual(saved["sha256"], hashlib.sha256(patch.read_bytes()).hexdigest())
        replayed = self.replay(patch)
        self.assertEqual((replayed / "main.txt").read_bytes(), b"fixed\r\n/home/sandbox\n")
        self.assertEqual((replayed / "new.txt").read_text(), "added\n")
        self.assertEqual((replayed / "built.out").read_text(), "ignored by git\n")
        self.assertEqual((replayed / "run.sh").read_bytes(), b"\x00\xff")
        self.assertTrue(os.access(replayed / "run.sh", os.X_OK))
        self.assertFalse((replayed / "old.txt").exists())

    def test_an_attempt_without_changes_saves_an_empty_patch(self):
        record = self.run_task(write={})

        saved = record["attempts"][0]["submitted_patch"]
        self.assertEqual(saved["bytes"], 0)
        self.assertEqual((self.record_path.parent / saved["file"]).read_bytes(), b"")

    def test_a_patch_over_the_limit_is_left_out_and_the_record_says_so(self):
        with mock.patch("evals.submission.MAX_PATCH_BYTES", 100):
            record = self.run_task(write={"main.txt": "x" * 1000})

        saved = record["attempts"][0]["submitted_patch"]
        self.assertIsNone(saved["file"])
        self.assertGreater(saved["bytes"], 1000)
        self.assertIn("larger than", saved["reason"])
        self.assertEqual(list(self.results.glob("*.patch")), [])

    def test_a_nested_repository_costs_the_patch_but_not_the_verdict(self):
        head = "ref: refs/heads/main\n"
        record = self.run_task(write={"main.txt": "fixed\n", "sub/.git/HEAD": head, "sub/.git/refs/x": "",
                                      "sub/.git/objects/x": "", "sub/a.txt": "lost\n"})

        attempt = record["attempts"][0]
        self.assertEqual(attempt["failing_criteria"], ["diff_out_of_scope"])
        self.assertIsNone(attempt["submitted_patch"]["file"])
        self.assertTrue(attempt["submitted_patch"]["reason"])

    def test_a_real_task_patch_matches_the_files_left_after_ignored_ones_are_removed(self):
        self.fixture = make_task(self.root, "*.log\n")
        with mock.patch("evals.run_task.make_offline_verification_runner", return_value=run_on_host):
            record = self.run_task(write={"app.py": FIXED, "debug.log": "left by a test run\n"})

        attempt = record["attempts"][0]
        self.assertEqual(attempt["verification"]["ignored_files"]["removed"], ["debug.log"])
        self.assertTrue(attempt["pass"])
        patch = (self.record_path.parent / attempt["submitted_patch"]["file"]).read_text()
        self.assertIn("app.py", patch)
        self.assertNotIn("debug.log", patch)

    def test_the_patch_is_kept_when_grading_crashes(self):
        with mock.patch("evals.run_task.verify_submission", side_effect=RuntimeError("grader broke")), \
             self.assertRaises(AssertionError):  # run_task expects a record that wasn't aborted.
            self.run_task()

        self.assertEqual(json.loads(self.record_path.read_text())["attempts"], [])
        (patch,) = self.results.glob("*.patch")
        self.assertIn("+fixed", patch.read_text())


class CompatibilityTests(RunRecordTestCase):
    def older(self, record):
        old = {key: value for key, value in record.items() if key not in NEW_ROOT_FIELDS}
        old["attempts"] = [
            {key: value for key, value in attempt.items() if key not in NEW_ATTEMPT_FIELDS}
            for attempt in record["attempts"]
        ]
        return old

    def test_only_the_pi_version_makes_the_setup_id_a_new_one(self):
        record = self.run_task()
        self.assertNotEqual(record["setup"]["id"], SETUP_ID_BEFORE)
        del record["setup"], record["harness"]["pi_version"]
        self.assertEqual(adapt_result(record, self.record_path, repo_root=REPO)["setup"]["id"], SETUP_ID_BEFORE)

    def test_a_record_without_the_fields_still_reads_and_gains_none_of_them(self):
        old = self.older(self.run_task())
        self.record_path.write_text(json.dumps(old))

        self.assertEqual(adapt_result(old, self.record_path, repo_root=REPO), old)
        index = ViewerIndex.from_paths([self.results], repo_root=REPO)
        page = render_attempt(index, index.attempt(old["run_id"], 1), "")
        self.assertIn("main.txt", page)


if __name__ == "__main__":
    unittest.main()
