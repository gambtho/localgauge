"""The compare-1 profile: one harness for local and hosted models, and what its records say."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from bench.profile import generate_agent_dir
from bench.replies import ReplyObserver
from evals import run_suite
from evals.submission import prepared_tree_sha256
from tests.test_eval_run_record import FAKE_PI, RunRecordTestCase

REPO = Path(__file__).resolve().parents[1]
CHAT = "/v1/chat/completions"
RESPONSES = "/v1/responses"
# What may differ between two compare-1 launches: which model, over which API, with which sampling.
PROVIDER_VARIABLES = {"PI_LOCAL_MODEL", "PI_LOCAL_API", "PI_LOCAL_SAMPLING_PARAMS", "PI_BENCH_CACHE_PROMPT"}

CHAT_REQUEST = {
    "model": "example/model", "stream": True, "max_tokens": 32768, "temperature": 0.6,
    "messages": [{"role": "user", "content": "PRIVATE PROMPT TEXT"}], "tools": [{"name": "read"}],
}
RESPONSES_REQUEST = {
    "model": "example/model", "stream": True, "store": False, "max_output_tokens": 32768,
    "reasoning": {"effort": "high", "summary": "auto"}, "include": ["reasoning.encrypted_content"],
    "prompt_cache_key": "PRIVATE KEY", "instructions": "PRIVATE PROMPT TEXT",
    "input": [{"role": "user", "content": "PRIVATE PROMPT TEXT"}], "tools": [{"name": "read"}],
}


def sse(*events):
    return b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events)


def responses_reply(*, kind="response.completed", padding=0, **response):
    usage = {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 60},
             "output_tokens": 20, "output_tokens_details": {"reasoning_tokens": 8}, "total_tokens": 120}
    deltas = [{"type": "response.output_text.delta", "delta": "x" * 65536}] * padding
    return sse({"type": "response.created", "response": {"model": "returned-2026-12-01"}}, *deltas,
               {"type": kind, "response": {"model": "returned-2026-12-01", "usage": usage, **response}})


def chat_reply(*, padding=0):
    usage = {"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 60},
             "completion_tokens_details": {"reasoning_tokens": 8}}
    deltas = [{"model": "returned-chat", "choices": [{"delta": {"content": "x" * 65536}}]}] * padding
    return sse(*deltas, {"model": "returned-chat", "choices": [{"delta": {}, "finish_reason": "stop"}]},
               {"model": "returned-chat", "choices": [], "usage": usage,
                "timings": {"cache_n": 60, "prompt_n": 40, "predicted_n": 20}}) + b"data: [DONE]\n\n"


class CompareTestCase(RunRecordTestCase):
    def setUp(self):
        super().setUp()
        self.replies = {CHAT: (200, chat_reply()), RESPONSES: (200, responses_reply())}
        self.seen = []
        self.launches = []
        test = self

        class Endpoint(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                self.rfile.read(int(self.headers["Content-Length"]))
                test.seen.append(self.path)
                self.answer(*test.replies[self.path])

            def do_GET(self):  # noqa: N802
                test.seen.append(self.path)
                self.answer(*test.gets.get(self.path.split("?")[0], (404, b"{}")))

            def answer(self, status, body):
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                with contextlib.suppress(OSError):
                    self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.gets = {
            "/props": (200, b'{"default_generation_settings": {"n_ctx": 65536}, "build_info": "b1"}'),
            "/health": (200, b"{}"), "/slots": (200, b'[{"is_processing": false}]'),
        }
        self.endpoint = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
        threading.Thread(target=self.endpoint.serve_forever, daemon=True).start()
        self.addCleanup(self.endpoint.server_close)
        self.addCleanup(self.endpoint.shutdown)
        package = self.release / "node_modules" / "@earendil-works" / "pi-coding-agent" / "package.json"
        self.set_pi_version = lambda version: package.write_text(json.dumps({"version": version}))
        self.set_pi_version("1.10.0")
        self.runs = 0

    def suite(self, *flags, path=RESPONSES, request=None, timeout_hits=False, stop_reasons=("stop",), resume=False, fixtures=None):
        """Run the suite command and return its exit code, the output folder and its printed text."""
        if not resume:
            self.runs += 1
        output = self.root / f"suite-{self.runs}"
        request = request or (RESPONSES_REQUEST if path == RESPONSES else CHAT_REQUEST)
        plan = {"requests": [request], "write": {"main.txt": "fixed\n"}, "delete": [], "executable": [],
                "stop_reasons": list(stop_reasons), "sleep": 60 if timeout_hits else 0}

        def sandbox(_paths, *, task_dir, state_dir, inner_command, inference_socket=None, extra_env=None, **options):
            if inference_socket is None:
                return inner_command
            # Every launch has its own bridge port; the worker must be sent to that same port.
            bridge = f"http://127.0.0.1:{options.pop('inference_port')}/v1"
            environment = {key: "BRIDGE" if value == bridge else value
                           for key, value in extra_env.items() if key != "PI_BENCH_TOKEN_FD"}
            self.launches.append({"command": inner_command, "environment": environment, "options": options})
            return [sys.executable, "-c", FAKE_PI.replace(CHAT, path), json.dumps(plan), str(task_dir),
                    str(inference_socket), extra_env["PI_BENCH_TOKEN_FD"]]

        argv = ["run_suite", *map(str, fixtures or [self.fixture]), "--attempts", "1", "--model", "example/model",
                "--base-url", f"http://127.0.0.1:{self.endpoint.server_port}/v1",
                "--output-dir", str(output), "--scratch-dir", str(self.root / "scratch"),
                *(["--resume"] if resume else []), *flags]
        metadata = {"benchmark_commit": "c1", "selection_seed": 0, "task_set_id": "t", "task_set_version": "c1"}
        printed = io.StringIO()
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.dict(os.environ, {"LOCALGAUGE_CONFIG": str(self.root / "no-config.json")}), \
             mock.patch.multiple(run_suite, REPO_ROOT=self.root, POLYGLOT_ROOT=self.root,
                                 load_suite_metadata=mock.Mock(return_value=metadata)), \
             mock.patch("evals.run_task.SandboxPaths.from_repo", return_value=mock.Mock(pi_release=self.release)), \
             mock.patch("evals.run_task.build_bwrap_command", side_effect=sandbox), \
             contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            try:
                code = run_suite.main()
            except SystemExit as stop:
                code = stop.code
        return code, output, printed.getvalue()

    def record(self, *flags, **options):
        code, output, text = self.suite(*flags, **options)
        self.assertEqual(code, 0, text)
        (path,) = (path for path in output.glob("*.json") if path.name not in {"suite-run.json", "summary.json"})
        self.record_path = path
        return json.loads(path.read_text())

    def hosted(self, *flags, endpoint="hosted-responses", **options):
        return self.record("--profile", "compare-1", "--endpoint", endpoint, "--route", "example-route",
                           "--context-window", "200000", "--sampling", "{}", "--reasoning-effort", "high",
                           *flags, **options)

    def local(self, *flags, **options):
        return self.record("--profile", "compare-1", "--sampling", '{"temperature": 0.6, "top_p": 0.95}',
                           *flags, path=CHAT, **options)


class HostedRecordTests(CompareTestCase):
    def test_a_responses_only_model_leaves_a_complete_record(self):
        record = self.hosted()
        attempt = record["attempts"][0]

        self.assertEqual(self.seen, [RESPONSES])
        self.assertEqual(record["profile"], "compare-1")
        self.assertEqual(record["setup"]["profile"], "compare-1")
        self.assertEqual(record["comparison"], {
            "profile": "compare-1", "eligible": True, "ineligible_reasons": [],
            "endpoint": "hosted-responses", "served_context_window": 200000,
            "sampling": {}, "reasoning_effort": "high",
        })
        self.assertEqual(record["harness"], {
            "pi_version": "1.10.0", "pi_source": "sandbox_release", "context_window": 131072,
            "compaction": {"enabled": True, "reserveTokens": 8192, "keepRecentTokens": 12000},
            "context_files": True, "max_tokens": 32768, "timeout_seconds": 1800,
        })
        self.assertEqual({key: record["server"][key] for key in ("engine", "api", "route", "n_ctx")}, {
            "engine": "hosted", "api": "openai-responses", "route": "example-route", "n_ctx": 131072,
        })
        self.assertIsNone(record["machine_id"])
        self.assertEqual(attempt["models"], {"requested": ["example/model"], "returned": ["returned-2026-12-01"]})
        self.assertEqual(attempt["sent_settings"], [
            {"max_output_tokens": 32768, "reasoning": {"effort": "high", "summary": "auto"}},
        ])
        self.assertEqual(attempt["prepared_sha256"], prepared_tree_sha256(self.fixture))
        self.assertEqual(attempt["limit_stop"], "none")
        self.assertIn("+fixed", (self.record_path.parent / attempt["submitted_patch"]["file"]).read_text())
        self.assertTrue(attempt["pass"])
        self.assertNotIn("PRIVATE", self.record_path.read_text())

    def test_hosted_tokens_carry_the_provider_labels(self):
        for endpoint, path in (("hosted-responses", RESPONSES), ("hosted-chat", CHAT)):
            with self.subTest(endpoint):
                record = self.hosted(endpoint=endpoint, path=path)
                self.assertEqual(record["token_source"], "provider")
                metrics = record["attempts"][0]["metrics"]
                self.assertEqual(
                    {name: metrics[name] for name in (
                        "requests", "failed_requests", "total_prompt_tokens", "input_tokens", "cache_read_tokens",
                        "output_tokens", "reasoning_tokens")},
                    {"requests": 1, "failed_requests": 0, "total_prompt_tokens": 100, "input_tokens": 40,
                     "cache_read_tokens": 60, "output_tokens": 20, "reasoning_tokens": 8},
                )
                self.assertNotIn("token_unknown_reason", record["attempts"][0])

    def test_hosted_chat_goes_to_the_chat_route_without_asking_about_slots(self):
        record = self.hosted(endpoint="hosted-chat", path=CHAT)
        self.assertEqual(self.seen, [CHAT])
        self.assertNotIn("cache_prompt", record["settings"])
        self.assertNotIn("PI_BENCH_CACHE_PROMPT", self.launches[0]["environment"])
        self.assertEqual(record["server"]["api"], "openai-completions")
        self.assertEqual(record["attempts"][0]["models"]["returned"], ["returned-chat"])

    def test_a_reply_larger_than_the_capture_still_counts(self):
        for endpoint, path, reply in (("hosted-responses", RESPONSES, responses_reply(padding=80)),
                                      ("hosted-chat", CHAT, chat_reply(padding=80))):
            with self.subTest(endpoint):
                self.replies[path] = (200, reply)
                attempt = self.hosted(endpoint=endpoint, path=path)["attempts"][0]
                self.assertEqual(attempt["metrics"]["output_tokens"], 20)

    def test_a_responses_length_stop_is_a_token_limit(self):
        self.replies[RESPONSES] = (200, responses_reply(
            kind="response.incomplete", status="incomplete", incomplete_details={"reason": "max_output_tokens"}))
        attempt = self.hosted(stop_reasons=["length"])["attempts"][0]
        self.assertEqual(attempt["limit_stop"], "token_limit")
        self.assertEqual(attempt["metrics"]["server_requests"][0]["finish_reason"], "max_output_tokens")

    def test_running_out_of_time_does_not_wait_for_slots(self):
        with mock.patch("evals.compare_profile.TIMEOUT_SECONDS", 2):
            attempt = self.hosted(timeout_hits=True)["attempts"][0]
        self.assertEqual(attempt["limit_stop"], "time_limit")
        self.assertIsNone(attempt["slot_recovery_error"])
        self.assertEqual(self.seen, [RESPONSES])

    def test_provider_failures_stay_visible(self):
        failed = sse({"type": "response.failed", "response": {"error": {"code": "server_error", "message": "broke"}}})
        cut_off = sse({"type": "response.created", "response": {"model": "m"}})
        for name, reply, status, message in (
            ("refused", (429, b'{"error": {"message": "slow down"}}'), 429, "slow down"),
            ("failed in the stream", (200, failed), 200, "broke"),
            ("cut off", (200, cut_off), 200, "ended without"),
        ):
            with self.subTest(name):
                self.replies[RESPONSES] = reply
                attempt = self.hosted()["attempts"][0]
                (error,) = attempt["request_errors"]
                self.assertEqual(error["response_status"], status)
                self.assertIn(message, json.dumps(error["error"]))

    def test_tokens_of_a_failed_request_are_kept_beside_its_error(self):
        self.replies[RESPONSES] = (200, responses_reply(kind="response.failed", error={"message": "broke"}))
        attempt = self.hosted()["attempts"][0]
        self.assertIsNone(attempt["metrics"])
        self.assertEqual(attempt["request_errors"][0]["usage"]["completion_tokens"], 20)

    def test_an_unreadable_capture_costs_the_counters_but_not_the_attempt(self):
        with mock.patch("evals.capture_proxy.RecordingProxy._record",
                        lambda proxy, *_args, **_options: proxy.capture_path.write_text('{"cut')):
            attempt = self.hosted()["attempts"][0]
        self.assertTrue(attempt["pass"])
        self.assertIn("JSONDecodeError", attempt["capture_error"])
        self.assertEqual(attempt["request_errors"], [])

    def test_an_oversized_event_is_dropped_instead_of_held_in_memory(self):
        with mock.patch("bench.replies.MAX_EVENT_BYTES", 1000):
            observer = ReplyObserver("openai-responses")
            for _ in range(50):
                observer.feed(b"data: " + b"x" * 100)
                self.assertLessEqual(len(observer._pending), 1000)
            observer.feed(b"\n\n" + responses_reply())
        self.assertIn("too large", observer.result()["error"])

    def test_another_pi_version_makes_the_record_ineligible(self):
        self.set_pi_version("1.8.0")
        comparison = self.hosted()["comparison"]
        self.assertFalse(comparison["eligible"])
        self.assertIn("1.8.0", comparison["ineligible_reasons"][0])


class MatchedLaunchTests(CompareTestCase):
    def test_hosted_and_local_launches_differ_only_in_the_provider(self):
        self.gets["/props"] = (200, b'{"default_generation_settings": {"n_ctx": 200000}}')
        local = self.local()
        responses = self.hosted()
        chat = self.hosted(endpoint="hosted-chat", path=CHAT)
        self.assertEqual(local["harness"], responses["harness"])
        self.assertEqual(local["harness"], chat["harness"])
        reference, *others = self.launches
        for launch in others:
            self.assertEqual(launch["command"], reference["command"])
            self.assertEqual(launch["options"], reference["options"])
            changed = {name for name in launch["environment"].keys() | reference["environment"].keys()
                       if launch["environment"].get(name) != reference["environment"].get(name)}
            self.assertLessEqual(changed, PROVIDER_VARIABLES)

    def test_pi_gets_the_same_settings_file_whatever_the_api(self):
        for name, api in (("chat", "openai-completions"), ("responses", "openai-responses")):
            generate_agent_dir(REPO / "profiles/pi-local/templates", self.root / name, base_url="http://x/v1",
                               model="m", context_window=131072, max_tokens=32768, api=api)
        read = lambda name, file: json.loads((self.root / name / file).read_text())  # noqa: E731
        self.assertEqual(read("chat", "settings.json"), read("responses", "settings.json"))
        chat, responses = (read(name, "models.json")["providers"]["local-llama"] for name in ("chat", "responses"))
        self.assertEqual(responses["api"], "openai-responses")
        self.assertEqual(chat["models"], responses["models"])

    def test_local_record_keeps_llama_counters_and_its_own_context(self):
        record = self.local()
        self.assertEqual(record["token_source"], "llama.cpp")
        self.assertEqual(record["harness"]["context_window"], 65536)
        self.assertEqual(record["comparison"]["served_context_window"], 65536)
        self.assertEqual(record["setup"]["sampling"], {
            "temperature": 0.6, "top_p": 0.95, "max_tokens": 32768,
            "cache_prompt": "first_request_false_then_true"})
        self.assertEqual(record["attempts"][0]["metrics"]["cached_prompt_tokens"], 60)
        self.assertEqual(record["attempts"][0]["models"]["returned"], ["returned-chat"])
        sent = json.loads(self.launches[0]["environment"]["PI_LOCAL_SAMPLING_PARAMS"])
        self.assertEqual(sent, {"temperature": 0.6, "top_p": 0.95})
        self.assertNotIn("PI_BENCH_TEMPERATURE", self.launches[0]["environment"])

    def test_reasoning_effort_takes_the_form_each_api_expects(self):
        self.hosted()
        self.hosted(endpoint="hosted-chat", path=CHAT)
        responses, chat = (json.loads(launch["environment"]["PI_LOCAL_SAMPLING_PARAMS"]) for launch in self.launches)
        self.assertEqual(responses, {"reasoning": {"effort": "high", "summary": "auto"}})
        self.assertEqual(chat, {"reasoning_effort": "high"})

    def test_each_setup_has_its_own_id(self):
        records = [self.record("--shell-limit-seconds", "0", path=CHAT), self.local(), self.hosted(),
                   self.hosted(endpoint="hosted-chat", path=CHAT), self.hosted("--reasoning-effort", "low")]
        self.assertEqual(len({record["setup"]["id"] for record in records}), len(records))


class SuiteCommandTests(CompareTestCase):
    def test_resume_accepts_the_same_profile_and_refuses_another(self):
        self.hosted()
        flags = ["--profile", "compare-1", "--endpoint", "hosted-responses", "--route", "example-route",
                 "--context-window", "200000", "--sampling", "{}", "--reasoning-effort"]
        requests = len(self.seen)
        code, output, text = self.suite(*flags, "high", resume=True)
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.seen), requests)
        self.assertEqual(json.loads((output / "summary.json").read_text())["overall"]["passes"], 1)
        code, _output, text = self.suite(*flags, "low", resume=True)
        self.assertEqual(code, 2)
        self.assertIn("resume settings do not match", text)

    def test_the_summary_says_when_a_result_in_it_cannot_be_compared(self):
        for version, eligible in (("1.10.0", True), ("1.8.0", False)):
            with self.subTest(version):
                self.set_pi_version(version)
                self.hosted()
                summary = json.loads((self.record_path.parent / "summary.json").read_text())
                self.assertEqual(summary["comparison"]["eligible"], eligible)
                text = (self.record_path.parent / "summary.md").read_text()
                self.assertEqual("can't be compared" in text, not eligible)

    def test_flags_that_would_break_the_match_are_refused(self):
        hosted = ["--profile", "compare-1", "--endpoint", "hosted-responses", "--sampling", "{}"]
        full = [*hosted, "--route", "r", "--context-window", "9", "--reasoning-effort", "high"]
        for name, flags, message in (
            ("other token limit", [*full, "--max-tokens", "8192"], "--max-tokens"),
            ("other time limit", [*full, "--timeout-seconds", "900"], "--timeout-seconds"),
            ("no sampling", ["--profile", "compare-1"], "--sampling"),
            ("no served limit", [*hosted, "--route", "r", "--reasoning-effort", "high"], "--context-window"),
            ("no route", [*hosted, "--context-window", "9", "--reasoning-effort", "high"], "--route"),
            ("no effort", [*hosted, "--route", "r", "--context-window", "9"], "--reasoning-effort"),
            ("sampling sets a limit", [*full, "--sampling", '{"max_tokens": 5}'], "max_tokens"),
            ("hosted without the profile", ["--endpoint", "hosted-chat"], "--profile compare-1"),
        ):
            with self.subTest(name):
                code, _output, text = self.suite(*flags)
                self.assertEqual(code, 2)
                self.assertIn(message, text)
        self.assertEqual(self.seen, [])

    def test_a_run_without_the_profile_is_unchanged(self):
        record = self.record("--shell-limit-seconds", "0", path=CHAT)
        self.assertNotIn("comparison", record)
        self.assertNotIn("profile", record)
        self.assertNotIn("models", record["attempts"][0])
        self.assertNotIn("request_errors", record["attempts"][0])
        self.assertEqual(self.launches[0]["environment"], {
            "PI_LOCAL_BASE_URL": "BRIDGE", "PI_LOCAL_MODEL": "example/model",
            "PI_LOCAL_CONTEXT_WINDOW": "65536", "NODE_OPTIONS": "--require=/opt/model/bench/pi_fetch_capture.cjs",
            "PI_BENCH_CAPTURE": "/dev/null", "PI_BENCH_SERVER_URL": "BRIDGE",
            "PI_BENCH_MAX_TOKENS": "8192", "PI_BENCH_TEMPERATURE": "0", "PI_BENCH_CACHE_PROMPT": "first-cold",
            "PI_BENCH_REDIRECT": "1",
        })
        manifest = json.loads((self.record_path.parent / "suite-run.json").read_text())
        self.assertEqual(set(manifest["settings"]), {
            "base_url", "model", "attempts", "max_tokens", "timeout_seconds", "context_window",
            "server_command", "machine_id",
        })


@unittest.skipUnless(shutil.which("node"), "Node is required")
class ResponsesPreloadTests(unittest.TestCase):
    def test_preload_sets_the_output_limit_and_key_on_responses_requests(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((self.path, self.headers["Authorization"], body))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}/v1"
        script = ("fetch(process.argv[1],{method:'POST',body:JSON.stringify({input:[],max_output_tokens:5,"
                  "reasoning:{effort:'high'}})}).then(r=>r.text())")
        completed = subprocess.run(
            ["node", "-e", script, f"{base}/responses"], text=True, capture_output=True, timeout=10,
            env={**os.environ, "NODE_OPTIONS": f'--require="{REPO / "bench" / "pi_fetch_capture.cjs"}"',
                 "PI_BENCH_CAPTURE": os.devnull, "PI_BENCH_SERVER_URL": base, "PI_LOCAL_API": "openai-responses",
                 "PI_BENCH_MAX_TOKENS": "32768", "PI_BENCH_API_KEY": "proxy-token"},
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(received, [("/v1/responses", "Bearer proxy-token",
                                     {"input": [], "max_output_tokens": 32768, "reasoning": {"effort": "high"}})])


if __name__ == "__main__":
    unittest.main()
