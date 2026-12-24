import argparse
import http.client
import io
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from bench.capture import parse_capture
from evals.capture_proxy import RecordingProxy, free_bridge_port
from evals.run_task import (
    _failure_category,
    _failure_modes,
    _read_events,
    _proxy_socket_path,
    _stop_process,
    attempt_artifact_paths,
    ensure_slot_available,
    evaluate,
    main,
    make_result_portable,
    parse_pi_events,
    parser,
    pi_local_environment,
    result_metrics,
    server_metadata,
    summarize_attempts,
    wait_for_slot_idle,
    write_summary,
)
from evals.sandbox import OfflineSandboxPaths, build_offline_bwrap_command
from evals.summarize_suite import markdown, summarize_suite


class PiLocalEnvironmentTests(unittest.TestCase):
    def test_preserves_only_explicit_sampling_override_for_oMLX_requests(self):
        environment = pi_local_environment(
            model="Qwen3-8B-4bit",
            context_window=32768,
            max_tokens=8192,
            inherited={
                "LOCALGAUGE_SERVING_ADAPTER": "omlx-v1",
                "PI_LOCAL_SAMPLING_PARAMS": '{"enable_thinking":false}',
                "SECRET": "keep-out",
            },
        )

        self.assertEqual(json.loads(environment["PI_LOCAL_SAMPLING_PARAMS"]), {"enable_thinking": False})
        self.assertNotIn("SECRET", environment)

    def test_rejects_sampling_overrides_owned_by_the_benchmark(self):
        with self.assertRaisesRegex(ValueError, "temperature"):
            pi_local_environment(
                model="Qwen3-8B-4bit",
                context_window=32768,
                max_tokens=8192,
                inherited={
                    "LOCALGAUGE_SERVING_ADAPTER": "omlx-v1",
                    "PI_LOCAL_SAMPLING_PARAMS": '{"temperature":0.7}',
                },
            )

    def test_does_not_forward_sampling_override_without_omlx_adapter(self):
        environment = pi_local_environment(
            model="qwen3-8b-q4-k-m",
            context_window=32768,
            max_tokens=8192,
            inherited={
                "LOCALGAUGE_SERVING_ADAPTER": "llama-v1",
                "PI_LOCAL_SAMPLING_PARAMS": '{"enable_thinking":false}',
            },
        )

        self.assertNotIn("PI_LOCAL_SAMPLING_PARAMS", environment)


class FailureCategoryTests(unittest.TestCase):
    def test_classifies_failed_attempt_once_from_verified_evidence(self):
        cases = (
            ({"pass": False, "failing_criteria": ["protected_test_hash_mismatch"]}, {"tool_errors": 0, "timed_out": False, "ran_tests": True}, "edited_tests"),
            ({"pass": False, "failing_criteria": ["no_implementation_diff"]}, {"tool_errors": 0, "timed_out": False, "ran_tests": False}, "no_edit"),
            ({"pass": False, "failing_criteria": ["test_failed"]}, {"tool_errors": 2, "timed_out": False, "ran_tests": True}, "tool_error"),
            ({"pass": False, "failing_criteria": ["test_failed"]}, {"tool_errors": 0, "timed_out": True, "ran_tests": True}, "timeout"),
            ({"pass": False, "failing_criteria": ["test_failed"],}, {"tool_errors": 0, "timed_out": False, "ran_tests": True}, "wrong_fix"),
        )
        for verification, events, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(_failure_category(verification, events), expected)

    def test_token_limit_precedes_no_edit_classification(self):
        verification = {"pass": False, "failing_criteria": ["test_failed", "no_implementation_diff"]}
        events = {"tool_errors": 0, "timed_out": False, "ran_tests": False}
        metrics = {"server_requests": [{"payload": {"usage": {"completion_tokens": 8192}}}]}

        self.assertEqual(_failure_category(verification, events, metrics, 8192), "out_of_tokens")

    def test_classifies_real_acceptance_failure_as_wrong_fix(self):
        verification = {"pass": False, "failing_criteria": ["behavioral_test_failed"]}
        events = {"tool_errors": 0, "timed_out": False, "ran_tests": True}

        self.assertEqual(_failure_category(verification, events), "wrong_fix")

    def test_review_does_not_require_test_execution_for_classification(self):
        verification = {"pass": False, "failing_criteria": ["review_known_defect_missed"]}
        events = {"tool_errors": 0, "timed_out": False, "ran_tests": False}

        self.assertIsNone(_failure_category(verification, events, tests_required=False))

    def test_returns_none_for_pass(self):
        self.assertIsNone(_failure_category({"pass": True}, {}))


class ProxySocketPathTests(unittest.TestCase):
    def test_keeps_short_scratch_socket_beneath_run_root(self):
        run_root = Path("/tmp/model-run")

        self.assertEqual(_proxy_socket_path(run_root, 2), run_root / "inference-2" / "proxy.sock")

    def test_moves_long_scratch_socket_to_short_host_path(self):
        run_root = Path("/very-long-scratch/" + "segment/" * 20 + "model-run")

        socket_path = _proxy_socket_path(run_root, 1)

        self.assertLess(len(os.fsencode(socket_path)), 108)
        self.assertTrue(socket_path.name.endswith(".sock"))
        self.assertTrue(socket_path.is_absolute())
        self.assertNotIn("inference-1", str(socket_path))
        self.assertNotEqual(socket_path.parent, Path("/tmp"))
        self.assertEqual(socket_path.parent.stat().st_mode & 0o777, 0o700)
        shutil.rmtree(socket_path.parent)

    def test_uses_the_platform_limit_for_the_scratch_socket(self):
        # sun_path holds 108 bytes on Linux and 104 on macOS, both including the final NUL.
        for platform, longest in (("linux", 107), ("darwin", 103)):
            for length in (longest, longest + 1):
                run_root = Path("/" + "r" * (length - len("//inference-1/proxy.sock")))
                preferred = run_root / "inference-1" / "proxy.sock"
                self.assertEqual(len(str(preferred)), length)
                with self.subTest(platform=platform, length=length):
                    socket_path = _proxy_socket_path(run_root, 1, platform=platform)
                    if length == longest:
                        self.assertEqual(socket_path, preferred)
                    else:
                        self.addCleanup(shutil.rmtree, socket_path.parent)
                        self.assertLessEqual(len(os.fsencode(socket_path)), longest)

    def test_falls_back_to_a_short_path_when_the_temporary_folder_is_long_too(self):
        with tempfile.TemporaryDirectory() as temporary:
            long_folder = Path(temporary) / ("t" * 100)
            long_folder.mkdir()
            with mock.patch("tempfile.tempdir", str(long_folder)):
                socket_path = _proxy_socket_path(long_folder / "model-run", 1, platform="darwin")
            self.addCleanup(shutil.rmtree, socket_path.parent)

            self.assertLessEqual(len(os.fsencode(socket_path)), 103)
            self.assertEqual(socket_path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(list(long_folder.iterdir()), [])


class BridgePortTests(unittest.TestCase):
    def test_each_attempt_gets_its_own_free_bridge_port(self):
        ports = []
        with tempfile.TemporaryDirectory() as temporary:
            for number in range(4):
                socket_path = Path(temporary) / f"{number}.sock"
                with RecordingProxy("http://127.0.0.1:9/v1", Path(temporary) / "c.jsonl", socket_path=socket_path) as proxy:
                    self.assertEqual(proxy.base_url, f"http://127.0.0.1:{proxy.bridge_port}/v1")
                    self.assertTrue(49152 <= proxy.bridge_port <= 65535, proxy.bridge_port)
                    ports.append(proxy.bridge_port)

        # Two random picks can match; four the same means the port is fixed.
        self.assertGreater(len(set(ports)), 1)

    def test_bridge_port_skips_ports_in_use(self):
        with socket.socket() as busy, socket.socket() as probe:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            probe.bind(("127.0.0.1", 0))
            free = probe.getsockname()[1]
            probe.close()

            self.assertEqual(free_bridge_port([busy.getsockname()[1], free]), free)
            with self.assertRaisesRegex(RuntimeError, "no free port"):
                free_bridge_port([busy.getsockname()[1]])


class ProcessCleanupTests(unittest.TestCase):
    def test_stop_process_reaps_a_live_process_group(self):
        process = subprocess.Popen(
            ["python3", "-c", "import time; time.sleep(30)"],
            start_new_session=True,
            text=True,
        )

        try:
            _stop_process(process)
            self.assertIsNotNone(process.returncode)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


class ResultPrivacyTests(unittest.TestCase):
    def test_redacts_machine_paths_but_preserves_relative_fixture_and_diff(self):
        host_home = "/" + "home" + "/owner"
        repo_root = host_home + "/work"
        document = {
            "fixture": "evals/tasks/example",
            "scratch_dir": "/run/user/1000/model-run",
            "verification": {"command": ["/usr/bin/bwrap", repo_root, "/sandbox"]},
            "source_path": "profiles/pi-frontier/sandbox.py",
            "git_diff": "diff --git a/example.py b/example.py\n",
        }

        portable = make_result_portable(document, repo_root=Path(repo_root), scratch_root=Path("/run/user/1000/model-run"))

        self.assertEqual(portable["fixture"], "evals/tasks/example")
        self.assertNotIn(host_home, json.dumps(portable))
        self.assertIn("<scratch>", portable["scratch_dir"])
        self.assertIn("<repo>", portable["verification"]["command"])
        self.assertIn("<sandbox-home>", portable["verification"]["command"])
        self.assertEqual(portable["source_path"], "profiles/pi-frontier/sandbox.py")
        self.assertIn("diff --git", portable["git_diff"])

    def test_normalizes_unrelated_unix_and_windows_home_paths(self):
        document = {
            "unix": "/" + "home" + "/another-user/private/cache",
            "windows": "C:" + "\\Users" + "\\another-user\\cache\\model.gguf",
        }

        portable = make_result_portable(
            document,
            repo_root=Path("/repo"),
            scratch_root=Path("/scratch"),
        )

        self.assertEqual(portable["unix"], "<home>/private/cache")
        self.assertEqual(portable["windows"], "<home>\\cache\\model.gguf")

    def test_replaces_directory_fields_without_changing_cache_measurements(self):
        document = {
            "scratch_dir": "/private/runtime/model-run",
            "settings": {
                "cache_dir": "/private/caller/cache-layout",
                "cache_only": True,
            },
            "attempt": {
                "state_dir": "/private/runtime/model-run/state",
                "metrics": {
                    "cache_read_tokens": 17,
                    "cache_write_tokens": 3,
                    "cache_reuse_percent": 12.5,
                },
            },
        }

        portable = make_result_portable(
            document,
            repo_root=Path("/repo"),
            scratch_root=Path("/different-scratch-root"),
        )

        self.assertEqual(portable["scratch_dir"], "<scratch>")
        self.assertEqual(portable["settings"]["cache_dir"], "<cache>")
        self.assertEqual(portable["attempt"]["state_dir"], "<scratch>")
        self.assertIs(portable["settings"]["cache_only"], True)
        self.assertEqual(portable["attempt"]["metrics"], document["attempt"]["metrics"])


class SuiteSummaryTests(unittest.TestCase):
    def test_aggregates_task_language_and_failure_category_metrics(self):
        documents = [{
            "task": "sample", "language": "python", "fixture": "evals/tasks/polyglot/python-sample",
            "aborted": None, "_source_path": "/" + "home" + "/runner/results/sample.json",
            "attempts": [{
                "attempt": 1, "pass": False, "failure_category": "ran_out_of_tokens_or_turns",
                "elapsed_wall_seconds": 2.5, "tool_calls": 3, "tool_errors": 1,
                "metrics": {"requests": 4, "cached_prompt_tokens": 10,
                            "new_prompt_tokens": 5, "generated_tokens": 20},
            }],
        }]

        summary = summarize_suite(documents, benchmark_commit="abc", selection_seed=20261130)

        self.assertEqual(summary["overall"]["pass_rate"], 0.0)
        self.assertEqual(summary["languages"][0]["requests"], 4)
        self.assertEqual(summary["tasks"][0]["failure_categories"], {
            "ran_out_of_tokens_or_turns": 1,
        })
        self.assertEqual(summary["tasks"][0]["result"], "<home>/results/sample.json")

    def test_missing_attempt_metrics_leave_aggregate_counters_unavailable(self):
        documents = [{
            "task": "sample", "language": "python", "fixture": "fixture", "aborted": None,
            "attempts": [
                {"attempt": 1, "pass": False, "metrics": {
                    "requests": 1, "cached_prompt_tokens": 0,
                    "new_prompt_tokens": 0, "generated_tokens": 0,
                }},
                {"attempt": 2, "pass": False, "metrics": None},
            ],
        }]

        summary = summarize_suite(documents, benchmark_commit="abc", selection_seed=1)

        self.assertIsNone(summary["overall"]["requests"])
        self.assertIsNone(summary["tasks"][0]["generated_tokens"])
        self.assertEqual(summary["languages"][0]["counter_unknown_attempts"], {
            "cached_prompt_tokens": 1,
            "generated_tokens": 1,
            "new_prompt_tokens": 1,
            "requests": 1,
        })
        self.assertIn("| unknown | unknown | unknown | unknown |", markdown(summary))

    def test_hosted_summary_keeps_one_identity_and_refuses_other_sets_or_versions(self):
        identity = {"id": "calibration", "version": "a" * 64}
        record = {"profile": "pi-frontier", "task": "sample", "task_set": identity,
                  "attempts": [{"attempt": 1, "pass": True}]}
        kwargs = {"benchmark_commit": "unused-for-hosted-identity", "selection_seed": 0}
        summary = summarize_suite([record, {**record, "task": "other"}], **kwargs)
        self.assertEqual(summary["task_set"], identity)
        self.assertEqual(summary["overall"]["attempts"], 2)
        for other in ({**identity, "id": "other"}, {**identity, "version": "b" * 64}):
            with self.subTest(other=other), self.assertRaisesRegex(ValueError, "different task sets or versions"):
                summarize_suite([record, {**record, "task_set": other}], **kwargs)


class SlotRecoveryTests(unittest.TestCase):
    def test_concurrent_preflight_rejects_insufficient_and_foreign_busy_slots(self):
        with mock.patch("evals.run_task.get_json", return_value=[{"is_processing": False}]):
            with self.assertRaisesRegex(RuntimeError, "at least 2 slots"):
                ensure_slot_available(
                    "http://127.0.0.1:8080/v1",
                    required_slots=2,
                    allowed_busy_slots=0,
                    fail_closed=True,
                )

        with mock.patch("evals.run_task.get_json", return_value=[
            {"is_processing": True},
            {"is_processing": True},
            {"is_processing": True},
            {"is_processing": False},
        ]):
            with self.assertRaisesRegex(RuntimeError, "foreign busy slot"):
                ensure_slot_available(
                    "http://127.0.0.1:8080/v1",
                    required_slots=4,
                    allowed_busy_slots=2,
                    fail_closed=True,
                )

    def test_concurrent_preflight_fails_closed_but_legacy_check_does_not(self):
        with mock.patch("evals.run_task.get_json", side_effect=OSError("missing")):
            ensure_slot_available("http://127.0.0.1:8080/v1")
            with self.assertRaisesRegex(RuntimeError, "could not inspect server slots"):
                ensure_slot_available(
                    "http://127.0.0.1:8080/v1",
                    required_slots=2,
                    allowed_busy_slots=0,
                    fail_closed=True,
                )

    def test_authenticated_slot_checks_keep_key_in_host_call_only(self):
        with mock.patch("evals.run_task.get_json", return_value=[{"is_processing": False}]) as get:
            ensure_slot_available(
                "http://127.0.0.1:8080/v1",
                model="model",
                api_key="upstream-secret",
                fail_closed=True,
            )

        get.assert_called_once_with(
            "http://127.0.0.1:8080/slots?model=model",
            api_key="upstream-secret",
        )

    def test_scopes_slot_polls_to_the_target_model(self):
        seen = []

        def get_slots(url):
            seen.append(url)
            return [{"is_processing": False}]

        waited = wait_for_slot_idle(
            "http://127.0.0.1:8080/v1",
            model="example-model",
            timeout_seconds=1,
            poll_interval=0,
            get_slots=get_slots,
            monotonic=iter((0.0, 0.1)).__next__,
            sleep=lambda seconds: None,
        )

        self.assertEqual(waited, 0.1)
        self.assertEqual(seen, ["http://127.0.0.1:8080/slots?model=example-model"])

    def test_concurrent_recovery_waits_only_for_own_slot_budget(self):
        states = iter((
            [{"is_processing": True}, {"is_processing": True}, {"is_processing": False}],
            [{"is_processing": True}, {"is_processing": False}, {"is_processing": False}],
        ))
        now = iter((10.0, 10.5, 11.0))

        waited = wait_for_slot_idle(
            "http://127.0.0.1:8080/v1",
            timeout_seconds=120,
            poll_interval=0.25,
            allowed_busy_slots=1,
            get_slots=lambda url: next(states),
            monotonic=lambda: next(now),
            sleep=lambda seconds: None,
        )

        self.assertAlmostEqual(waited, 1.0)

    def test_waits_for_timed_out_attempt_slot_to_become_idle(self):
        states = iter(([{"is_processing": True}], [{"is_processing": False}]))
        sleeps = []
        now = iter((10.0, 10.5, 11.0))

        waited = wait_for_slot_idle(
            "http://127.0.0.1:8080/v1",
            timeout_seconds=120,
            poll_interval=0.25,
            get_slots=lambda url: next(states),
            monotonic=lambda: next(now),
            sleep=sleeps.append,
        )

        self.assertAlmostEqual(waited, 1.0)
        self.assertEqual(sleeps, [0.25])

    def test_retries_slot_endpoint_errors_until_idle(self):
        calls = 0

        def get_slots(url):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OSError("temporarily unavailable")
            return [{"is_processing": False}]

        waited = wait_for_slot_idle(
            "http://127.0.0.1:8080/v1",
            timeout_seconds=2,
            poll_interval=0,
            get_slots=get_slots,
            monotonic=iter((0.0, 0.1, 0.2)).__next__,
            sleep=lambda seconds: None,
        )

        self.assertEqual(waited, 0.2)
        self.assertEqual(calls, 2)

    def test_rejects_slot_that_stays_busy_after_recovery_window(self):
        with self.assertRaisesRegex(RuntimeError, "still processing after 120 seconds"):
            wait_for_slot_idle(
                "http://127.0.0.1:8080/v1",
                timeout_seconds=120,
                get_slots=lambda url: [{"is_processing": True}],
                monotonic=iter((0.0, 120.0)).__next__,
                sleep=lambda seconds: None,
            )


class RunnerOptionTests(unittest.TestCase):
    def test_default_limits_match_pi_local_profile_and_runtime_budget(self):
        args = parser().parse_args([])
        self.assertEqual(args.max_tokens, 8192)
        self.assertEqual(args.timeout_seconds, 900)

    def test_accepts_an_existing_real_task_cache_without_fetching(self):
        args = parser().parse_args([
            "--cache-dir", "/scratch/existing-cache",
            "--cache-only",
        ])

        self.assertEqual(args.cache_dir, Path("/scratch/existing-cache"))
        self.assertTrue(args.cache_only)

    def test_cache_only_without_cache_dir_is_rejected_before_evaluation(self):
        with mock.patch("sys.argv", ["evals.run_task", "--cache-only"]):
            with self.assertRaises(SystemExit):
                main()


class ArtifactPathTests(unittest.TestCase):
    def test_host_writes_are_outside_model_writable_attempt_state(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            paths = attempt_artifact_paths(Path(temporary_dir), 2)
            state_dir = Path(temporary_dir) / "state-2"

        self.assertFalse(paths["events"].is_relative_to(state_dir))
        self.assertFalse(paths["stderr"].is_relative_to(state_dir))
        self.assertFalse(paths["capture"].is_relative_to(state_dir))


class RecordingProxyTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is required")
    def test_preload_cools_only_the_first_inference_request(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                body = b'data: {"usage":{"prompt_tokens":2,"completion_tokens":1},"timings":{"cache_n":0,"prompt_n":2,"predicted_n":1}}\n\n'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            preload = Path(__file__).resolve().parents[1] / "bench" / "pi_fetch_capture.cjs"
            env = os.environ.copy()
            env.update({
                "NODE_OPTIONS": f'--require="{preload}"',
                "PI_BENCH_CAPTURE": os.devnull,
                "PI_BENCH_SERVER_URL": f"http://127.0.0.1:{server.server_port}/v1",
                "PI_BENCH_CACHE_PROMPT": "first-cold",
            })
            completed = subprocess.run(
                [
                    "node", "-e",
                    "const request=()=>fetch(process.argv[1],{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({messages:[],stream:true})}).then(r=>r.text()); request().then(request).then(()=>{});",
                    f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                ],
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
                check=False,
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual([request.get("cache_prompt") for request in received], [False, True])

    @unittest.skipUnless(shutil.which("node"), "Node is required")
    def test_capture_preload_consumes_proxy_token_from_an_inherited_fd(self):
        preload = Path(__file__).resolve().parents[1] / "bench" / "pi_fetch_capture.cjs"
        with tempfile.TemporaryDirectory():
            env = os.environ.copy()
            read_fd, write_fd = os.pipe()
            os.write(write_fd, b"host-only-token")
            os.close(write_fd)
            env.update({
                "NODE_OPTIONS": f'--require="{preload}"',
                "PI_BENCH_CAPTURE": "/dev/null",
                "PI_BENCH_SERVER_URL": "http://127.0.0.1:8080/v1",
                "PI_BENCH_TOKEN_FD": str(read_fd),
            })
            completed = subprocess.run(
                [
                    "node",
                    "-e",
                    f"const fs=require('node:fs'); let link=''; try {{ link=fs.readlinkSync('/proc/self/fd/{read_fd}') }} catch {{}} process.stdout.write(JSON.stringify([process.env.PI_BENCH_API_KEY || '', process.env.PI_BENCH_TOKEN_FD || '', link.startsWith('pipe:')]))",
                ],
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
                check=False,
                pass_fds=(read_fd,),
            )
            os.close(read_fd)

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout), ["", "", False])

    def test_forwards_upstream_key_without_exposing_it_to_proxy_client(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(self.headers.get("Authorization"))
                if self.headers.get("Authorization") != "Bearer upstream-secret":
                    self.send_response(401)
                    self.end_headers()
                    return
                self.rfile.read(int(self.headers["Content-Length"]))
                body = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir, RecordingProxy(
                f"http://127.0.0.1:{upstream.server_port}/v1",
                Path(temporary_dir) / "capture.jsonl",
                expected_token="proxy-token",
                upstream_api_key="upstream-secret",
            ) as proxy:
                request = Request(
                    proxy.base_url + "/chat/completions",
                    data=b'{}',
                    headers={
                        "Authorization": "Bearer proxy-token",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                with urlopen(request, timeout=10) as response:
                    self.assertEqual(response.status, 200)
                    response.read()
                capture = proxy.capture_path.read_text()
        finally:
            upstream.shutdown()
            upstream.server_close()
            thread.join(timeout=2)

        self.assertEqual(received, ["Bearer upstream-secret"])
        self.assertNotIn("upstream-secret", capture)
        self.assertRegex(json.loads(capture)["started_at"], r"T.*\+00:00$")

    def test_records_the_upstream_response_outside_the_model_sandbox(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(self.rfile.read(int(self.headers["Content-Length"])))
                body = b'data: {"usage":{"prompt_tokens":3,"completion_tokens":1},"timings":{"cache_n":0,"prompt_n":3,"predicted_n":1}}\n\n'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir, RecordingProxy(
                f"http://127.0.0.1:{upstream.server_port}/v1",
                Path(temporary_dir) / "host-owned.jsonl",
                expected_token="proxy-secret",
            ) as proxy:
                request = Request(
                    proxy.base_url + "/chat/completions",
                    data=b'{"messages":[]}',
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": "Bearer proxy-secret",
                    },
                    method="POST",
                )
                with urlopen(request, timeout=10) as response:
                    response.read()

                records = [json.loads(line) for line in proxy.capture_path.read_text().splitlines()]
        finally:
            upstream.shutdown()
            upstream.server_close()
            thread.join(timeout=2)

        self.assertEqual(received, [b'{"messages":[]}'])
        self.assertEqual(records[0]["response_status"], 200)
        self.assertIn('"prompt_tokens":3', records[0]["response_text"])

    def test_counts_usage_in_process_and_refuses_requests_past_the_token_cap(self):
        forwarded = []
        # The usage frame comes after more than the capture limit, so counting must not rely on the capture.
        padding = b'data: {"choices":[{"delta":{"content":"' + b"x" * (5 * 1024 * 1024) + b'"}}]}\n\n'

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                forwarded.append(1)
                body = padding + b'data: {"usage":{"prompt_tokens":30,"completion_tokens":10}}\n\ndata: [DONE]\n\n'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()

        def post(proxy):
            request = Request(
                proxy.base_url + "/chat/completions", data=b"{}",
                headers={"Content-Type": "application/json"}, method="POST",
            )
            try:
                with urlopen(request, timeout=10) as response:
                    response.read()
                    return response.status
            except HTTPError as error:
                return error.code

        try:
            with tempfile.TemporaryDirectory() as temporary_dir, RecordingProxy(
                f"http://127.0.0.1:{upstream.server_port}/v1",
                Path(temporary_dir) / "capture.jsonl",
                token_cap=70,
            ) as proxy:
                self.assertEqual(post(proxy), 200)
                self.assertEqual(proxy.tokens_used, 40)
                self.assertFalse(proxy.cap_reached.is_set())
                self.assertEqual(post(proxy), 200)
                self.assertEqual(proxy.tokens_used, 80)
                self.assertTrue(proxy.cap_reached.is_set())
                self.assertEqual(post(proxy), 429)
                self.assertEqual((proxy.refused_requests, proxy.uncounted_responses), (1, 0))
                # A refusal closes the connection, so a retry starts on a clean one.
                port = int(proxy.base_url.rsplit(":", 1)[1].split("/")[0])
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                try:
                    connection.request("POST", "/v1/chat/completions", body=b'{"messages":[]}')
                    refused = connection.getresponse()
                    refused.read()
                    self.assertEqual(refused.status, 429)
                    self.assertTrue(refused.will_close)
                finally:
                    connection.close()
        finally:
            upstream.shutdown()
            upstream.server_close()
            thread.join(timeout=2)

        self.assertEqual(len(forwarded), 2)

    def serve_once(self, body):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir, RecordingProxy(
                f"http://127.0.0.1:{upstream.server_port}/v1", Path(temporary_dir) / "capture.jsonl",
            ) as proxy:
                request = Request(proxy.base_url + "/chat/completions", data=b"{}", method="POST")
                with urlopen(request, timeout=10) as response:
                    response.read()
                return proxy.tokens_used, proxy.uncounted_responses
        finally:
            upstream.shutdown()
            upstream.server_close()
            thread.join(timeout=2)

    def test_usage_count_survives_a_tail_cut_inside_a_frame_that_looks_like_data(self):
        from evals.capture_proxy import TAIL_CAPTURE_BYTES

        final = b'data: {"usage":{"prompt_tokens":30,"completion_tokens":10}}\n\ndata: [DONE]\n\n'
        closing = b'"}}]}\n\n'
        # The kept tail starts exactly at a `data:` that sits inside generated text.
        inside = b"data: not json " + b"b" * (TAIL_CAPTURE_BYTES - len(b"data: not json ") - len(closing) - len(final))
        body = b'data: {"choices":[{"delta":{"content":"' + b"a" * 1000 + inside + closing + final
        self.assertEqual(len(body) - body.index(b"data: not json"), TAIL_CAPTURE_BYTES)
        self.assertEqual(self.serve_once(body), (40, 0))

    def test_proxy_exit_waits_for_a_handler_that_is_still_counting(self):
        from evals import capture_proxy

        entered, release = threading.Event(), threading.Event()
        original = capture_proxy.RecordingProxy._count_tokens

        def slow_count(proxy, tail):
            entered.set()
            release.wait(5)
            original(proxy, tail)

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                body = b'data: {"usage":{"prompt_tokens":3,"completion_tokens":1}}\n\n'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir, \
                    mock.patch.object(capture_proxy.RecordingProxy, "_count_tokens", slow_count):
                proxy = RecordingProxy(f"http://127.0.0.1:{upstream.server_port}/v1", Path(temporary_dir) / "c.jsonl")
                with proxy:
                    request = Request(proxy.base_url + "/chat/completions", data=b"{}", method="POST")
                    with urlopen(request, timeout=10) as response:
                        # Take the whole reply without waiting for the proxy to close the connection.
                        response.read(len(b'data: {"usage":{"prompt_tokens":3,"completion_tokens":1}}\n\n'))
                        self.assertTrue(entered.wait(5))
                        threading.Timer(1.5, release.set).start()
                self.assertEqual(proxy.tokens_used, 4)
        finally:
            upstream.shutdown()
            upstream.server_close()
            thread.join(timeout=2)

    def test_response_without_usage_is_reported_as_uncounted(self):
        self.assertEqual(self.serve_once(b'data: {"choices":[]}\n\ndata: [DONE]\n\n'), (0, 1))

    def test_proxy_without_a_token_cap_still_counts_usage(self):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                body = b'data: {"usage":{"prompt_tokens":3,"completion_tokens":1}}\n\n'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir, RecordingProxy(
                f"http://127.0.0.1:{upstream.server_port}/v1", Path(temporary_dir) / "capture.jsonl",
            ) as proxy:
                request = Request(proxy.base_url + "/chat/completions", data=b"{}", method="POST")
                with urlopen(request, timeout=10) as response:
                    response.read()
                self.assertEqual(proxy.tokens_used, 4)
                self.assertFalse(proxy.cap_reached.is_set())
        finally:
            upstream.shutdown()
            upstream.server_close()
            thread.join(timeout=2)

    def test_closes_upstream_when_proxy_client_disconnects_during_stream(self):
        disconnected = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    for index in range(200):
                        readable, _, _ = __import__("select").select((self.connection,), (), (), 0)
                        if readable and not self.connection.recv(1, socket.MSG_PEEK):
                            disconnected.set()
                            return
                        self.wfile.write(f'data: {{"index":{index}}}\n\n'.encode())
                        self.wfile.flush()
                        import time
                        time.sleep(0.01)
                except (BrokenPipeError, ConnectionResetError):
                    disconnected.set()
                finally:
                    self.close_connection = True

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir, RecordingProxy(
                f"http://127.0.0.1:{upstream.server_port}/v1",
                Path(temporary_dir) / "capture.jsonl",
            ) as proxy:
                connection = socket.create_connection(("127.0.0.1", int(proxy.base_url.split(":")[-1].split("/")[0])), timeout=5)
                request = (
                    b"POST /v1/chat/completions HTTP/1.1\r\n"
                    b"Host: localhost\r\nContent-Length: 2\r\nContent-Type: application/json\r\n\r\n{}"
                )
                connection.sendall(request)
                connection.recv(4096)
                connection.shutdown(socket.SHUT_RDWR)
                connection.close()
                deadline = time.monotonic() + 2
                records = []
                capture = Path(temporary_dir) / "capture.jsonl"
                while time.monotonic() < deadline:
                    records = [json.loads(line) for line in capture.read_text().splitlines()] if capture.read_text() else []
                    if records and records[-1].get("error") == "proxy client disconnected":
                        break
                    time.sleep(0.02)
                self.assertTrue(records, "proxy did not record the downstream disconnect")
                self.assertEqual(records[-1]["error"], "proxy client disconnected")
        finally:
            upstream.shutdown()
            upstream.server_close()
            thread.join(timeout=2)

    def test_records_disconnect_racing_with_upstream_connection_setup(self):
        socket_established = threading.Event()
        release_connection = threading.Event()

        class SlowConnect(http.client.HTTPConnection):
            instance = None

            def connect(self):
                super().connect()
                SlowConnect.instance = self
                socket_established.set()
                release_connection.wait(2)

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.send_response(204)
                self.end_headers()

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        upstream_thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir, mock.patch(
                "evals.capture_proxy.http.client.HTTPConnection", SlowConnect
            ), RecordingProxy(
                f"http://127.0.0.1:{upstream.server_port}/v1",
                Path(temporary_dir) / "capture.jsonl",
            ) as proxy:
                client = socket.create_connection(("127.0.0.1", int(proxy.base_url.split(":")[-1].split("/")[0])), timeout=5)
                client.sendall(
                    b"POST /v1/chat/completions HTTP/1.1\r\n"
                    b"Host: localhost\r\nContent-Length: 2\r\nContent-Type: application/json\r\n\r\n{}"
                )
                self.assertTrue(socket_established.wait(1))
                client.shutdown(socket.SHUT_RDWR)
                client.close()
                deadline = time.monotonic() + 1
                while time.monotonic() < deadline:
                    active = SlowConnect.instance.sock if SlowConnect.instance else None
                    if active is not None and active.fileno() == -1:
                        break
                    time.sleep(0.01)
                instance = SlowConnect.instance
                self.assertIsNotNone(instance)
                assert instance is not None
                self.assertEqual(instance.sock.fileno(), -1)
                release_connection.set()
                for _ in range(50):
                    capture = Path(temporary_dir) / "capture.jsonl"
                    if capture.stat().st_size:
                        break
                    time.sleep(0.02)
                self.assertTrue(capture.stat().st_size, "disconnect/setup race lost the capture record")
        finally:
            release_connection.set()
            upstream.shutdown()
            upstream.server_close()
            upstream_thread.join(timeout=2)

    def test_closes_upstream_when_proxy_client_disconnects_before_headers(self):
        request_started = threading.Event()
        upstream_disconnected = threading.Event()
        release = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                request_started.set()
                while not release.wait(0.05):
                    readable, _, _ = __import__("select").select((self.connection,), (), (), 0)
                    if readable and not self.connection.recv(1, socket.MSG_PEEK):
                        upstream_disconnected.set()
                        return

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir, RecordingProxy(
                f"http://127.0.0.1:{upstream.server_port}/v1",
                Path(temporary_dir) / "capture.jsonl",
            ) as proxy:
                connection = socket.create_connection(("127.0.0.1", int(proxy.base_url.split(":")[-1].split("/")[0])), timeout=5)
                connection.sendall(
                    b"POST /v1/chat/completions HTTP/1.1\r\n"
                    b"Host: localhost\r\nContent-Length: 2\r\nContent-Type: application/json\r\n\r\n{}"
                )
                self.assertTrue(request_started.wait(1))
                connection.close()
                self.assertTrue(upstream_disconnected.wait(1), "pre-header upstream remained open after client disconnect")
        finally:
            release.set()
            upstream.shutdown()
            upstream.server_close()
            thread.join(timeout=2)

    def test_closes_stalled_upstream_after_proxy_client_disconnects(self):
        upstream_disconnected = threading.Event()
        release = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b'data: {"index":0}\n\n')
                self.wfile.flush()
                while not release.wait(0.05):
                    readable, _, _ = __import__("select").select((self.connection,), (), (), 0)
                    if readable:
                        try:
                            if not self.connection.recv(1, socket.MSG_PEEK):
                                upstream_disconnected.set()
                                return
                        except (BlockingIOError, InterruptedError):
                            pass
                        except OSError:
                            upstream_disconnected.set()
                            return

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir, RecordingProxy(
                f"http://127.0.0.1:{upstream.server_port}/v1",
                Path(temporary_dir) / "capture.jsonl",
            ) as proxy:
                connection = socket.create_connection(("127.0.0.1", int(proxy.base_url.split(":")[-1].split("/")[0])), timeout=5)
                connection.sendall(
                    b"POST /v1/chat/completions HTTP/1.1\r\n"
                    b"Host: localhost\r\nContent-Length: 2\r\nContent-Type: application/json\r\n\r\n{}"
                )
                connection.recv(4096)
                connection.close()
                self.assertTrue(upstream_disconnected.wait(1), "stalled upstream remained open after client disconnect")
        finally:
            release.set()
            upstream.shutdown()
            upstream.server_close()
            thread.join(timeout=2)

    def test_records_a_disconnect_during_a_chunked_stream_as_a_disconnect_not_a_502(self):
        release = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                chunk = b'data: {"index":0}\n\n'
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.flush()
                release.wait(5)

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir, RecordingProxy(
                f"http://127.0.0.1:{upstream.server_port}/v1",
                Path(temporary_dir) / "capture.jsonl",
            ) as proxy:
                connection = socket.create_connection(("127.0.0.1", int(proxy.base_url.split(":")[-1].split("/")[0])), timeout=5)
                connection.sendall(
                    b"POST /v1/chat/completions HTTP/1.1\r\n"
                    b"Host: localhost\r\nContent-Length: 2\r\nContent-Type: application/json\r\n\r\n{}"
                )
                # Wait for the streamed chunk, so the proxy is blocked reading upstream when the client leaves.
                received = b""
                while b'"index":0' not in received and (data := connection.recv(4096)):
                    received += data
                connection.close()
                deadline = time.monotonic() + 2
                records = []
                while time.monotonic() < deadline and not records:
                    text = proxy.capture_path.read_text()
                    records = [json.loads(line) for line in text.splitlines()]
                    time.sleep(0.02)
        finally:
            release.set()
            upstream.shutdown()
            upstream.server_close()
            thread.join(timeout=2)

        self.assertEqual(len(records), 1)
        self.assertEqual((records[0]["response_status"], records[0]["error"]), (200, "proxy client disconnected"))

    def test_records_upstream_result_when_client_disconnects_before_reply(self):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                body = b'data: {"usage":{"prompt_tokens":1,"completion_tokens":1}}\n\n'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir, RecordingProxy(
                f"http://127.0.0.1:{upstream.server_port}/v1",
                Path(temporary_dir) / "host-owned.jsonl",
            ) as proxy:
                connection = socket.create_connection(("127.0.0.1", int(proxy.base_url.split(":")[-1].split("/")[0])), timeout=5)
                request = (
                    b"POST /v1/chat/completions HTTP/1.1\r\n"
                    b"Host: localhost\r\nContent-Length: 2\r\nContent-Type: application/json\r\n\r\n{}"
                )
                connection.sendall(request)
                connection.close()
                for _ in range(50):
                    records = proxy.capture_path.read_text().splitlines()
                    if records:
                        break
                    import time
                    time.sleep(0.01)
                parsed = [json.loads(line) for line in records]
        finally:
            upstream.shutdown()
            upstream.server_close()
            thread.join(timeout=2)

        self.assertEqual(parsed[0]["response_status"], 200)

    def test_rejects_requests_without_the_host_only_proxy_token(self):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.send_response(204)
                self.end_headers()

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir, RecordingProxy(
                f"http://127.0.0.1:{upstream.server_port}/v1",
                Path(temporary_dir) / "host-owned.jsonl",
                expected_token="proxy-secret",
            ) as proxy:
                from urllib.error import HTTPError

                request = Request(proxy.base_url + "/chat/completions", data=b"{}", method="POST")
                with self.assertRaisesRegex(HTTPError, "401") as raised:
                    urlopen(request, timeout=10)
                raised.exception.close()
                self.assertEqual(proxy.capture_path.read_text(), "")
        finally:
            upstream.shutdown()
            upstream.server_close()
            thread.join(timeout=2)


class PiEventTests(unittest.TestCase):
    def test_counts_tool_calls_errors_settlement_and_repeated_loop(self):
        events = [
            {"type": "tool_execution_start", "toolCallId": "1", "toolName": "read", "args": {"path": "x"}},
            {"type": "tool_execution_end", "toolCallId": "1", "toolName": "read", "isError": False},
            *[
                event
                for index in range(12)
                for event in (
                    {"type": "tool_execution_start", "toolCallId": str(index + 2), "toolName": "bash", "args": {"command": "go test ./..."}},
                    {"type": "tool_execution_end", "toolCallId": str(index + 2), "toolName": "bash", "isError": index == 3},
                )
            ],
            {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "I cannot fix this."}]}},
            {"type": "agent_settled", "aborted": False},
        ]

        parsed = parse_pi_events(events)

        self.assertEqual(parsed["tool_calls"], 13)
        self.assertEqual(parsed["tool_errors"], 1)
        self.assertTrue(parsed["agent_settled"])
        self.assertIn("tool_loop", parsed["intervention_reasons"])
        self.assertIn("model_gave_up", parsed["intervention_reasons"])
        self.assertTrue(parsed["needed_intervention"])

    def test_correlates_start_and_end_events_for_recovery_acceptance(self):
        parsed = parse_pi_events([
            {"type": "tool_execution_start", "toolCallId": "a", "toolName": "bash", "args": {"command": "./flaky.sh"}},
            {"type": "tool_execution_end", "toolCallId": "a", "toolName": "bash", "isError": True},
            {"type": "tool_execution_start", "toolCallId": "b", "toolName": "bash", "args": {"command": "./flaky.sh"}},
            {"type": "tool_execution_end", "toolCallId": "b", "toolName": "bash", "isError": False},
            {"type": "agent_settled", "aborted": False},
        ])

        self.assertEqual(parsed["tool_executions"], [
            {"call_id": "a", "tool": "bash", "command": "./flaky.sh", "is_error": True},
            {"call_id": "b", "tool": "bash", "command": "./flaky.sh", "is_error": False},
        ])

    @unittest.skipUnless(shutil.which("bwrap") and shutil.which("go"), "bwrap and Go are required")
    def test_real_recovery_shim_produces_failed_then_successful_tool_events(self):
        paths = OfflineSandboxPaths.from_host()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task = root / "task"
            state = root / "state"
            cache = root / "cache"
            tools = task / "tools"
            tools.mkdir(parents=True)
            state.mkdir()
            cache.mkdir()
            shim = tools / "flaky-test.sh"
            shim.write_text("#!/bin/sh\nmarker=$HOME/recovery-once\nif [ -e \"$marker\" ]; then exit 0; fi\ntouch \"$marker\"\nexit 17\n")
            shim.chmod(0o755)
            commands = []
            for _ in range(2):
                command = build_offline_bwrap_command(
                    paths,
                    task_dir=task,
                    state_dir=state,
                    module_cache=cache,
                    inner_command=["./tools/flaky-test.sh"],
                )
                commands.append(subprocess.run(command, text=True, capture_output=True, timeout=30, check=False))

            parsed = parse_pi_events([
                {"type": "tool_execution_start", "toolCallId": "1", "toolName": "bash", "args": {"command": "./tools/flaky-test.sh"}},
                {"type": "tool_execution_end", "toolCallId": "1", "isError": commands[0].returncode != 0},
                {"type": "tool_execution_start", "toolCallId": "2", "toolName": "bash", "args": {"command": "./tools/flaky-test.sh"}},
                {"type": "tool_execution_end", "toolCallId": "2", "isError": commands[1].returncode != 0},
                {"type": "agent_settled", "aborted": False},
            ])

        self.assertEqual([completed.returncode for completed in commands], [17, 0])
        self.assertEqual([event["is_error"] for event in parsed["tool_executions"]], [True, False])

    def test_failure_modes_support_real_protected_paths_and_non_go_tasks(self):
        verification = {
            "pass": False,
            "failing_criteria": ["protected_file_hash_mismatch"],
        }
        events = {"ran_tests": False, "intervention_reasons": [], "final_text": ""}

        modes = _failure_modes(verification, events, skip_go_test=True)

        self.assertIn("edited_tests", modes)
        self.assertNotIn("never_ran_tests", modes)

    def test_accepts_settlement_samples_from_installed_pi_json_modes(self):
        for settled_event in (
            {"type": "agent_settled", "aborted": False},
            '{"type":"agent_settled","aborted":false}',
        ):
            with self.subTest(settled_event=settled_event):
                parsed = parse_pi_events([
                    {"type": "agent_end", "messages": [], "willRetry": False},
                    settled_event,
                ], returncode=0)

                self.assertIs(parsed["agent_settled"], True)
                self.assertNotIn("missing_agent_settled", parsed["intervention_reasons"])

    def test_does_not_treat_agent_end_as_final_settlement(self):
        parsed = parse_pi_events([
            {"type": "agent_end", "messages": [], "willRetry": False},
        ], returncode=0)

        self.assertEqual(parsed["agent_settled"], "unknown")
        self.assertNotIn("missing_agent_settled", parsed["intervention_reasons"])
        self.assertFalse(parsed["needed_intervention"])

    def test_records_aborted_settlement_as_intervention(self):
        parsed = parse_pi_events([
            {"type": "agent_settled", "aborted": True},
        ], returncode=0)

        self.assertIs(parsed["agent_settled"], False)
        self.assertIn("agent_aborted", parsed["intervention_reasons"])

    def test_rejects_non_json_mode_output_without_claiming_settlement(self):
        parsed = parse_pi_events(["not json"], returncode=0)

        self.assertEqual(parsed["tool_calls"], 0)
        self.assertEqual(parsed["agent_settled"], "unknown")
        self.assertNotIn("missing_agent_settled", parsed["intervention_reasons"])
        self.assertIn("invalid_json_events", parsed["intervention_reasons"])

    def test_summary_shows_each_attempt_intervention_reasons(self):
        with tempfile.TemporaryDirectory() as temporary:
            summary = Path(temporary) / "summary.md"
            write_summary(summary, {
                "base_url": "http://127.0.0.1:8080/v1",
                "model": "example",
                "attempts": [{
                    "attempt": 1,
                    "pass": False,
                    "needed_intervention": True,
                    "intervention_reasons": ["timeout", "tool_loop"],
                }],
            })
            text = summary.read_text()

        self.assertIn("Intervention reasons", text)
        self.assertIn("timeout, tool_loop", text)

    def test_reads_only_lf_as_jsonl_record_boundary(self):
        with tempfile.TemporaryDirectory() as temporary:
            events = Path(temporary) / "events.jsonl"
            text = json.dumps({
                "type": "message_end",
                "message": {"role": "assistant", "content": "alpha\u2028beta"},
            })
            events.write_text(text + "\n" + json.dumps({
                "type": "agent_settled", "aborted": False,
            }) + "\n")

            parsed = parse_pi_events(_read_events(events), returncode=0)

        self.assertEqual(parsed["invalid_json_events"], 0)
        self.assertEqual(parsed["final_text"], "alpha\u2028beta")


class ServerMetadataTests(unittest.TestCase):
    def test_explicit_context_window_still_captures_available_props(self):
        props = {
            "default_generation_settings": {"n_ctx": 65536},
            "build_info": "b12652",
            "model_alias": "example/model",
            "total_slots": 1,
        }
        with mock.patch("evals.run_task.get_json", side_effect=[{"status": "ok"}, props]) as get_json:
            metadata = server_metadata("https://endpoint.example/v1", 32768)

        self.assertEqual(metadata, {
            "n_ctx": 32768,
            "build_info": "b12652",
            "model_alias": "example/model",
            "total_slots": 1,
        })
        self.assertEqual(get_json.call_count, 2)

    def test_selects_the_target_model_on_router_props(self):
        props = {
            "default_generation_settings": {"n_ctx": 262144},
            "model_alias": "Dirk-Qwen3.8-27B-UD-Q4_K_XL",
        }
        with mock.patch("evals.run_task.get_json", side_effect=[{"status": "ok"}, props]) as get_json:
            metadata = server_metadata("http://127.0.0.1:8080/v1", None, "Dirk-Qwen3.8-27B-UD-Q4_K_XL")

        self.assertEqual(metadata, {
            "n_ctx": 262144,
            "build_info": None,
            "model_alias": "Dirk-Qwen3.8-27B-UD-Q4_K_XL",
            "total_slots": None,
        })
        health_url = get_json.call_args_list[0][0][0]
        props_url = get_json.call_args_list[1][0][0]
        self.assertEqual(health_url, "http://127.0.0.1:8080/health")
        self.assertIn("model=Dirk-Qwen3.8-27B-UD-Q4_K_XL", props_url)

    def test_without_a_model_props_stays_bare(self):
        props = {"default_generation_settings": {"n_ctx": 8192}}
        with mock.patch("evals.run_task.get_json", side_effect=[{"status": "ok"}, props]) as get_json:
            metadata = server_metadata("http://127.0.0.1:8080/v1", None)

        self.assertEqual(metadata["n_ctx"], 8192)
        self.assertNotIn("model=", get_json.call_args_list[1][0][0])

    def test_records_only_portable_non_sensitive_props_fields(self):
        props = {
            "default_generation_settings": {"n_ctx": 65536},
            "build_info": "b12652",
            "model_alias": "example/model",
            "total_slots": 1,
            "model_path": "/private/cache/model.gguf",
            "chat_template": "very large sensitive template",
        }
        with mock.patch("evals.run_task.get_json", side_effect=[{"status": "ok"}, props]):
            metadata = server_metadata("http://127.0.0.1:8080/v1", None)

        self.assertEqual(metadata, {
            "n_ctx": 65536,
            "build_info": "b12652",
            "model_alias": "example/model",
            "total_slots": 1,
        })


class CaptureMetricTests(unittest.TestCase):
    def test_shapes_capture_metrics_and_cache_reuse(self):
        capture = parse_capture(io.StringIO("\n".join(json.dumps(record) for record in (
            {
                "response_status": 200,
                "started_at": "2026-12-06T00:00:00+00:00",
                "response_text": 'data: {"usage":{"prompt_tokens":100,"completion_tokens":7},"timings":{"cache_n":75,"prompt_n":25,"predicted_n":7}}\n\n',
                "wall_milliseconds": 900,
                "time_to_first_token_milliseconds": 100,
            },
            {
                "response_status": 503,
                "response_text": '{"error":"retry"}',
                "wall_milliseconds": 50,
            },
        ))))

        metrics = result_metrics(capture, wall_seconds=1.25)

        self.assertEqual(metrics["requests"], 2)
        self.assertEqual(metrics["failed_requests"], 1)
        self.assertEqual(metrics["total_prompt_tokens"], 100)
        self.assertEqual(metrics["cached_prompt_tokens"], 75)
        self.assertEqual(metrics["new_prompt_tokens"], 25)
        self.assertEqual(metrics["generated_tokens"], 7)
        self.assertEqual(metrics["cache_reuse_percent"], 75.0)
        self.assertEqual(metrics["wall_seconds"], 1.25)
        self.assertEqual(metrics["initial_prompt_tokens"], 100)
        self.assertEqual(metrics["server_requests"][0]["started_at"], "2026-12-06T00:00:00+00:00")


class SummaryTests(unittest.TestCase):
    def test_writes_plain_attempt_summary_with_pass_count(self):
        document = {
            "base_url": "http://127.0.0.1:8080/v1",
            "model": "example/model",
            "started_at": "2026-11-30T00:00:00+00:00",
            "attempts": [
                {
                    "attempt": 1,
                    "pass": True,
                    "elapsed_wall_seconds": 3.5,
                    "tool_calls": 4,
                    "tool_errors": 0,
                    "metrics": {"requests": 2, "total_prompt_tokens": 10, "cached_prompt_tokens": 0,
                                "new_prompt_tokens": 10, "generated_tokens": 5, "cache_reuse_percent": 0.0},
                    "needed_intervention": False,
                    "failing_criteria": [],
                },
                {
                    "attempt": 2,
                    "pass": False,
                    "elapsed_wall_seconds": 4.5,
                    "tool_calls": 6,
                    "tool_errors": 1,
                    "metrics": None,
                    "needed_intervention": True,
                    "failing_criteria": ["go_test_failed"],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as temporary_dir:
            path = Path(temporary_dir) / "summary.md"

            write_summary(path, document)
            text = path.read_text()

        self.assertIn("Pass rate: 1/2", text)
        self.assertIn("| 1 | pass |", text)
        self.assertIn("go_test_failed", text)
        self.assertEqual(summarize_attempts(document["attempts"])["pass_count"], 1)


class RealTaskDispatchTests(unittest.TestCase):
    def test_evaluate_accepts_a_real_task_manifest_before_process_boundaries(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = root / "real-task"
            fixture.mkdir()
            (fixture / "TASK.md").write_text("Fix it.\n")
            (fixture / "hidden.patch").write_text("")
            (fixture / "reference.patch").write_text("")
            (fixture / "task.json").write_text(json.dumps({
                "schema_version": 1,
                "name": "real-sample",
                "category": "small-bugfix",
                "prompt_file": "TASK.md",
                "source": {
                    "url": "https://github.com/example/public.git",
                    "license": "MIT",
                    "start_commit": "1" * 40,
                    "reference_commit": "2" * 40,
                },
                "runtime": {"language": "go", "commands": [["go", "test", "./..."]], "timeout_seconds": 30},
                "paths": {"allowed": ["main.go"], "protected": ["main_test.go"]},
                "patches": {"hidden": "hidden.patch", "reference": "reference.patch"},
                "acceptance": {"kind": "workspace", "expected_start_failure": "behavioral_test_failed", "require_diff": True},
            }))
            args = argparse.Namespace(
                fixture=str(fixture / "task.json"),
                output_dir=str(root / "results"),
                base_url="http://unused.invalid/v1",
                model="example/model",
                context_window=4096,
                attempts=1,
                max_tokens=64,
                timeout_seconds=30,
                scratch_dir=root / "scratch",
                cache_dir=root / "caller-cache-layout",
                cache_only=True,
                server_command="llama serve -hf example/model --ctx-size 4096 --parallel 1",
                concurrency=2,
                _skip_slot_check=True,
                _slot_recovery_busy_limit=1,
            )
            attempt = {"attempt": 1, "pass": True, "failing_criteria": [], "needed_intervention": False,
                       "metrics": None, "elapsed_wall_seconds": 0.1, "tool_calls": 0, "tool_errors": 0}
            with mock.patch("evals.run_task.server_metadata", return_value={"n_ctx": 4096}), \
                 mock.patch("evals.run_task.ensure_slot_available") as slot_check, \
                 mock.patch("evals.run_task.SandboxPaths.from_repo", return_value=mock.Mock(pi_release=Path("/no-pi-release"))), \
                 mock.patch("evals.run_task.run_attempt", return_value=attempt) as run_attempt:
                status = evaluate(args)

            self.assertEqual(run_attempt.call_args.kwargs["cache_dir"], root / "caller-cache-layout")
            self.assertTrue(run_attempt.call_args.kwargs["cache_only"])
            self.assertEqual(run_attempt.call_args.kwargs["slot_recovery_busy_limit"], 1)
            slot_check.assert_not_called()

            document = json.loads(next((root / "results").glob("*.json")).read_text())
            progress = json.loads(next((root / "results").glob(".bench-progress-*.status")).read_text())

        self.assertEqual(status, 0)
        self.assertEqual(progress["attempts_done"], 1)
        self.assertEqual(progress["fixture"], str(fixture / "task.json"))
        self.assertEqual(document["task"], "real-sample")
        self.assertEqual(document["scratch_dir"], "<scratch>")
        self.assertEqual(document["settings"]["cache_dir"], "<cache>")
        self.assertEqual(document["schema_version"], 2)
        self.assertEqual(document["record_type"], "task_run")
        self.assertEqual(document["evidence"], "measured")
        self.assertEqual(document["setup"]["context"], 4096)
        self.assertEqual(document["attempts"][0]["attempt_id"], document["run_id"] + "/1")
        self.assertEqual(document["attempts"][0]["timeout_seconds"], 30)
        self.assertEqual(document["server"]["launch"]["slots"], 1)

    def test_records_subprocess_preparation_failures_as_aborted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = root / "fixture"
            fixture.mkdir()
            (fixture / "TASK.md").write_text("Fix it.\n")
            (fixture / "acceptance.json").write_text(json.dumps({
                "name": "legacy", "allowed_paths": ["main.go"], "test_paths": [], "criteria": []
            }))
            args = argparse.Namespace(
                fixture=str(fixture), output_dir=str(root / "results"),
                base_url="http://unused.invalid/v1", model="example/model",
                context_window=4096, attempts=1, max_tokens=64,
                timeout_seconds=30, scratch_dir=root / "scratch",
            )
            error = subprocess.CalledProcessError(2, ["git", "fetch"])
            with mock.patch("evals.run_task.server_metadata", return_value={"n_ctx": 4096}), \
                 mock.patch("evals.run_task.ensure_slot_available"), \
                 mock.patch("evals.run_task.SandboxPaths.from_repo", return_value=mock.Mock(pi_release=Path("/no-pi-release"))), \
                 mock.patch("evals.run_task.run_attempt", side_effect=error):
                status = evaluate(args)

            document = json.loads(next((root / "results").glob("*.json")).read_text())

        self.assertEqual(status, 1)
        self.assertIn("CalledProcessError", document["aborted"])


if __name__ == "__main__":
    unittest.main()
