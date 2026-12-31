import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from argparse import Namespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import URLError

from bench.capture import parse_capture
from bench.profile import extract_max_tokens, generate_agent_dir
from bench.portable import normalize_home_paths
from bench.metrics import (
    extract_metrics,
    final_server_payload,
    parse_sse_events,
    summarize_runs,
)
from bench.run import (
    MAX_SSE_FRAME_BYTES,
    benchmark,
    cold_prime_prompt,
    direct_completion,
    get_json,
    parse_gpu_memory,
    resolve_nvidia_smi,
    run_pi_measurement,
    write_summary,
)


class PiMeasurementTests(unittest.TestCase):
    def test_pi_does_not_read_the_callers_stdin(self):
        failed = mock.Mock(returncode=1, stderr="stopped")
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch("bench.run.subprocess.run", return_value=failed) as run, \
             self.assertRaisesRegex(RuntimeError, "Pi exited 1"):
            run_pi_measurement(
                ["pi", "-p", "hello"], repo_root=Path(temporary), base_url="http://127.0.0.1:8080/v1", model="m",
                context_window=None, api_key=None, max_tokens=1, temperature=0, cache_prompt=False,
            )

        self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)


class PortablePathTests(unittest.TestCase):
    def test_normalizes_unix_and_windows_home_paths_in_nested_values(self):
        unix_home = "/" + "home" + "/example"
        windows_home = "C:" + "\\Users" + "\\example"
        document = {
            unix_home + "/keyed": 1,
            "path": unix_home + "/.cache/model.gguf",
            "root_path": "/" + "root" + "/.cache/model.gguf",
            "command": [windows_home + "\\work\\task", "relative/path"],
            "portable_windows": "C:" + "/" + "Users/example/work/task",
            "spaced_windows": "C:" + "\\Users" + "\\Jane Doe\\models\\m.gguf",
            "spaced_unix": "/" + "Users/Jane Doe/models/m.gguf",
        }

        self.assertEqual(
            normalize_home_paths(document),
            {
                "<home>/keyed": 1,
                "path": "<home>/.cache/model.gguf",
                "root_path": "<home>/.cache/model.gguf",
                "command": ["<home>\\work\\task", "relative/path"],
                "portable_windows": "<home>/work/task",
                "spaced_windows": "<home>\\models\\m.gguf",
                "spaced_unix": "<home>/models/m.gguf",
            },
        )

    def test_rejects_normalized_key_collisions(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            normalize_home_paths({
                "/" + "home" + "/first/key": 1,
                "<home>/key": 2,
            })


class ColdPrimeTests(unittest.TestCase):
    def test_builds_long_unrelated_prompt_with_unique_nonce(self):
        first = cold_prime_prompt(10, "abc")
        second = cold_prime_prompt(10, "def")

        self.assertEqual(len(first.split()), 10)
        self.assertNotEqual(first, second)
        self.assertTrue(first.split()[0].startswith("abc"))


class ExtractMetricsTests(unittest.TestCase):
    def test_extracts_token_counts_and_server_timings(self):
        payload = {
            "usage": {"prompt_tokens": 125, "completion_tokens": 17},
            "timings": {
                "cache_n": 120,
                "prompt_n": 5,
                "prompt_ms": 24.0,
                "prompt_per_second": 208.333333,
                "predicted_n": 17,
                "predicted_ms": 900.0,
                "predicted_per_second": 18.888889,
            },
        }

        self.assertEqual(
            extract_metrics(payload, wall_seconds=1.25, ttft_seconds=0.03),
            {
                "input_tokens": 125,
                "cached_tokens": 120,
                "new_tokens": 5,
                "generated_tokens": 17,
                "prefill_tokens_per_second": 208.333333,
                "generation_tokens_per_second": 18.888889,
                "wall_seconds": 1.25,
                "time_to_first_token_seconds": 0.03,
            },
        )

    def test_derives_new_tokens_when_server_omits_timing_prompt_n(self):
        payload = {
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            "timings": {"cache_n": 7, "prompt_per_second": 4.0, "predicted_per_second": 3.0},
        }

        metrics = extract_metrics(payload)

        self.assertEqual(metrics["new_tokens"], 3)
        self.assertIsNone(metrics["time_to_first_token_seconds"])


class SseParsingTests(unittest.TestCase):
    def test_parses_json_sse_events_and_ignores_done_marker(self):
        stream = io.StringIO(
            'data: {"choices": [{"delta": {"content": "Hello"}}]}\n\n'
            'data: {"usage":{"prompt_tokens":4,"completion_tokens":1},'
            '"timings":{"cache_n":0,"prompt_n":4,"predicted_n":1}}\n\n'
            'data: [DONE]\n\n'
        )

        events = parse_sse_events(stream)

        self.assertEqual(len(events), 2)
        self.assertEqual(events[-1]["usage"]["prompt_tokens"], 4)

    def test_ignores_unterminated_final_frame(self):
        events = parse_sse_events(io.StringIO('data: {"usage":{"prompt_tokens":4}}'))
        self.assertEqual(events, [])

    def test_accepts_cr_only_delimiters(self):
        events = parse_sse_events(io.StringIO('data: {"usage":{"prompt_tokens":4}}\r\r'))
        self.assertEqual(events[0]["usage"]["prompt_tokens"], 4)

    def test_ignores_non_object_json_events(self):
        events = parse_sse_events(io.StringIO("data: null\n\ndata: []\n\ndata: [DONE]\n\n"))
        self.assertEqual(events, [])


class MetadataRequestTests(unittest.TestCase):
    def test_passes_optional_bearer_token_to_json_requests(self):
        authorization = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                authorization.append(self.headers.get("Authorization"))
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            self.assertTrue(get_json(f"http://127.0.0.1:{server.server_port}/props", api_key="secret")["ok"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(authorization, ["Bearer secret"])

    def test_authenticated_loopback_requests_disable_environment_proxies(self):
        from bench import http as http_helpers
        from urllib.request import Request

        with mock.patch("bench.http.build_opener", return_value=mock.Mock()) as opener:
            http_helpers.open_url(
                Request("http://127.0.0.1:18080/health", headers={"Authorization": "Bearer secret"}),
                timeout=1,
            )

        self.assertTrue(any(getattr(handler, "proxies", None) == {} for handler in opener.call_args.args))

    def test_rejects_remote_plaintext_credentials(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            get_json("http://example.invalid/props", api_key="secret")

    def test_rejects_control_characters_without_echoing_the_key(self):
        with self.assertRaises(ValueError) as raised:
            get_json("http://127.0.0.1:1/props", api_key="TOP-SECRET\n")
        self.assertNotIn("TOP-SECRET", str(raised.exception))

    def test_rejects_cross_origin_metadata_redirects_before_forwarding_credentials(self):
        target_authorization = []

        class Target(BaseHTTPRequestHandler):
            def do_GET(self):
                target_authorization.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, format, *args):
                pass

        target = ThreadingHTTPServer(("127.0.0.1", 0), Target)
        target_thread = threading.Thread(target=target.serve_forever, daemon=True)
        target_thread.start()

        class Redirect(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{target.server_port}/props")
                self.end_headers()

            def log_message(self, format, *args):
                pass

        redirect = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        redirect_thread = threading.Thread(target=redirect.serve_forever, daemon=True)
        redirect_thread.start()
        try:
            with self.assertRaises(URLError):
                get_json(f"http://127.0.0.1:{redirect.server_port}/props", api_key="secret")
        finally:
            redirect.shutdown()
            redirect.server_close()
            redirect_thread.join(timeout=2)
            target.shutdown()
            target.server_close()
            target_thread.join(timeout=2)

        self.assertEqual(target_authorization, [])


class GpuParsingTests(unittest.TestCase):
    def test_parses_nvidia_smi_memory_csv(self):
        self.assertEqual(parse_gpu_memory("1655 MiB, 16380 MiB\n"), {"used_mib": 1655, "total_mib": 16380})

    def test_returns_none_when_gpu_query_fails(self):
        self.assertIsNone(parse_gpu_memory("unavailable"))

    def test_gpu_probe_tolerates_missing_executable(self):
        from bench.run import gpu_memory

        self.assertIsNone(gpu_memory("/definitely/missing/nvidia-smi"))


class NvidiaSmiResolutionTests(unittest.TestCase):
    def test_default_finds_nvidia_smi_on_path(self):
        with mock.patch("bench.run.shutil.which", return_value="/usr/bin/nvidia-smi") as which:
            self.assertEqual(resolve_nvidia_smi(), "/usr/bin/nvidia-smi")
        which.assert_called_once_with("nvidia-smi")

    def test_default_falls_back_to_the_wsl_copy_when_path_has_no_nvidia_smi(self):
        with mock.patch("bench.run.shutil.which", return_value=None):
            self.assertEqual(resolve_nvidia_smi(), "/usr/lib/wsl/lib/nvidia-smi")

    def test_given_path_is_used_as_it_is(self):
        with mock.patch("bench.run.shutil.which") as which:
            self.assertEqual(resolve_nvidia_smi(given="/opt/custom/nvidia-smi"), "/opt/custom/nvidia-smi")
        which.assert_not_called()


class CaptureParsingTests(unittest.TestCase):
    def test_aggregates_all_pi_inference_requests_and_retains_each_request(self):
        records = [
            {
                "response_status": 200,
                "response_text": 'data: {"usage":{"prompt_tokens":100,"completion_tokens":10},"timings":{"cache_n":80,"prompt_n":20,"prompt_ms":100,"predicted_n":10,"predicted_ms":500}}\n\n',
                "wall_milliseconds": 700,
                "time_to_first_token_milliseconds": 100,
            },
            {
                "response_status": 200,
                "response_text": 'data: {"usage":{"prompt_tokens":120,"completion_tokens":5},"timings":{"cache_n":100,"prompt_n":20,"prompt_ms":50,"predicted_n":5,"predicted_ms":250}}\n\n',
                "wall_milliseconds": 400,
                "time_to_first_token_milliseconds": 50,
            },
        ]
        capture = io.StringIO("".join(json.dumps(record) + "\n" for record in records))

        parsed = parse_capture(capture)

        self.assertEqual(parsed["request_count"], 2)
        self.assertEqual(parsed["initial_input_tokens"], 100)
        self.assertEqual(parsed["payload"]["usage"], {"prompt_tokens": 220, "completion_tokens": 15})
        self.assertEqual(parsed["payload"]["timings"]["cache_n"], 180)
        self.assertEqual(len(parsed["server_requests"]), 2)
        self.assertEqual(parsed["wall_seconds"], 1.1)

    def test_uses_timing_fallback_for_each_request_before_summing(self):
        capture = io.StringIO("".join(json.dumps(record) + "\n" for record in (
            {
                "response_status": 200,
                "response_text": 'data: {"usage":{"prompt_tokens":4,"completion_tokens":10},"timings":{"prompt_n":4,"predicted_n":10}}\n\n',
            },
            {
                "response_status": 200,
                "response_text": 'data: {"usage":{"prompt_tokens":6},"timings":{"prompt_n":6,"predicted_n":5}}\n\n',
            },
        )))

        usage = parse_capture(capture)["payload"]["usage"]

        self.assertEqual(usage, {"prompt_tokens": 10, "completion_tokens": 15})

    def test_preserves_rate_only_timings_during_aggregation(self):
        response = 'data: {{"usage":{{"prompt_tokens":{prompt},"completion_tokens":1}},"timings":{{"cache_n":8,"prompt_n":4,"prompt_per_second":100.0,"predicted_n":1,"predicted_per_second":20.0}}}}\n\n'
        capture = io.StringIO("".join(
            json.dumps({
                "response_status": 200,
                "response_text": response.format(prompt=prompt),
                "wall_milliseconds": 100,
                "time_to_first_token_milliseconds": 10,
            }) + "\n"
            for prompt in (12, 12)
        ))

        parsed = parse_capture(capture)

        self.assertEqual(parsed["payload"]["timings"]["prompt_per_second"], 100.0)
        self.assertEqual(parsed["payload"]["timings"]["predicted_per_second"], 20.0)

    def test_does_not_derive_throughput_from_incomplete_durations(self):
        records = [
            {"prompt_ms": None},
            {"prompt_ms": 50},
        ]
        capture = io.StringIO("".join(
            json.dumps({
                "response_status": 200,
                "response_text": 'data: ' + json.dumps({
                    "usage": {"prompt_tokens": 14, "completion_tokens": 1},
                    "timings": {"prompt_n": 4 if index == 0 else 10, **({} if timings["prompt_ms"] is None else timings)},
                }) + "\n\n",
            }) + "\n"
            for index, timings in enumerate(records)
        ))

        timings = parse_capture(capture)["payload"]["timings"]

        self.assertNotIn("prompt_per_second", timings)
        self.assertNotIn("prompt_ms", timings)

    def test_retains_failed_attempts_without_mixing_them_into_metrics(self):
        capture = io.StringIO("".join(json.dumps(record) + "\n" for record in (
            {
                "response_status": 503,
                "response_text": '{"error":"temporarily unavailable"}',
                "wall_milliseconds": 50,
            },
            {
                "response_status": 200,
                "response_text": 'data: {"usage":{"prompt_tokens":12,"completion_tokens":1},"timings":{"cache_n":8,"prompt_n":4,"predicted_n":1}}\n\n',
                "wall_milliseconds": 100,
                "time_to_first_token_milliseconds": 10,
            },
        )))

        parsed = parse_capture(capture)

        self.assertEqual(parsed["request_count"], 2)
        self.assertEqual(parsed["failed_request_count"], 1)
        self.assertEqual([request["response_status"] for request in parsed["server_requests"]], [503, 200])
        self.assertEqual(parsed["payload"]["usage"], {"prompt_tokens": 12, "completion_tokens": 1})

    def test_retains_in_band_sse_errors_without_aggregating_them(self):
        capture = io.StringIO("".join(json.dumps(record) + "\n" for record in (
            {
                "response_status": 200,
                "response_text": 'data: {"usage":{"prompt_tokens":99,"completion_tokens":9},"error":{"message":"model error"}}\n\n',
            },
            {
                "response_status": 200,
                "response_text": 'data: {"usage":{"prompt_tokens":12,"completion_tokens":1},"timings":{"cache_n":8,"prompt_n":4,"predicted_n":1}}\n\n',
            },
        )))

        parsed = parse_capture(capture)

        self.assertEqual(parsed["request_count"], 2)
        self.assertEqual(parsed["failed_request_count"], 1)
        self.assertEqual(parsed["server_requests"][0]["error"], {"message": "model error"})
        self.assertEqual(parsed["payload"]["usage"], {"prompt_tokens": 12, "completion_tokens": 1})

    def test_preserves_http_error_response_diagnostic(self):
        capture = io.StringIO(json.dumps({
            "response_status": 503,
            "response_text": '{"error":{"message":"temporarily unavailable"}}',
        }) + "\n" + json.dumps({
            "response_status": 200,
            "response_text": 'data: {"usage":{"prompt_tokens":4,"completion_tokens":1},"timings":{"prompt_n":4,"predicted_n":1}}\n\n',
        }) + "\n")

        parsed = parse_capture(capture)

        self.assertEqual(parsed["failed_request_count"], 1)
        self.assertEqual(parsed["server_requests"][0]["error"], {"message": "temporarily unavailable"})

    def test_reads_last_successful_pi_server_response(self):
        capture = io.StringIO(
            json.dumps({
                "response_status": 200,
                "response_text": 'data: {"usage":{"prompt_tokens":9,"completion_tokens":2},"timings":{"cache_n":5,"prompt_n":4,"predicted_n":2}}\n\ndata: [DONE]\n\n',
                "wall_milliseconds": 1234,
                "time_to_first_token_milliseconds": 45,
            })
            + "\n"
        )

        parsed = parse_capture(capture)
        self.assertEqual(
            parsed["payload"],
            {
                "usage": {"prompt_tokens": 9, "completion_tokens": 2},
                "timings": {"cache_n": 5, "prompt_n": 4, "predicted_n": 2},
            },
        )
        self.assertEqual(parsed["wall_seconds"], 1.234)
        self.assertEqual(parsed["ttft_seconds"], 0.045)
        self.assertEqual(parsed["request_count"], 1)
        self.assertEqual(parsed["initial_input_tokens"], 9)


class DirectCompletionTests(unittest.TestCase):
    def test_rejects_unbounded_sse_frame(self):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                self.rfile.read(length)
                body = b"data: " + b"x" * (MAX_SSE_FRAME_BYTES + 1)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with self.assertRaisesRegex(RuntimeError, "SSE frame"):
                direct_completion(
                    f"http://127.0.0.1:{server.server_port}/v1",
                    "example/model",
                    "question",
                    api_key=None,
                    max_tokens=3,
                    temperature=0.0,
                    cache_prompt=False,
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_rejects_in_band_error_even_when_usage_is_present(self):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                self.rfile.read(length)
                body = b'data: {"usage":{"prompt_tokens":99,"completion_tokens":9},"error":{"message":"model error"}}\n\ndata: [DONE]\n\n'
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with self.assertRaisesRegex(RuntimeError, "model error"):
                direct_completion(
                    f"http://127.0.0.1:{server.server_port}/v1",
                    "example/model",
                    "question",
                    api_key=None,
                    max_tokens=3,
                    temperature=0.0,
                    cache_prompt=False,
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_requests_stream_usage_and_starts_ttft_at_first_content(self):
        request_body = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                request_body.update(json.loads(self.rfile.read(length)))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n')
                self.wfile.flush()
                time.sleep(0.05)
                self.wfile.write(
                    b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'
                    b'data: {"usage":{"prompt_tokens":4,"completion_tokens":1},'
                    b'"timings":{"cache_n":0,"prompt_n":4,"predicted_n":1}}\n\n'
                    b'data: [DONE]\n\n'
                )

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            measured = direct_completion(
                f"http://127.0.0.1:{server.server_port}/v1",
                "example/model",
                "question",
                api_key=None,
                max_tokens=3,
                temperature=0.0,
                cache_prompt=False,
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertTrue(request_body["stream_options"]["include_usage"])
        self.assertFalse(request_body["cache_prompt"])
        self.assertGreaterEqual(measured["ttft_seconds"], 0.04)
        self.assertEqual(measured["payload"]["usage"]["completion_tokens"], 1)


class PiFetchCaptureTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is required")
    def test_records_transport_failure_before_rethrowing(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            capture = Path(temporary_dir) / "capture.jsonl"
            env = os.environ.copy()
            env.update({
                "NODE_OPTIONS": f'--require="{Path(__file__).resolve().parents[1] / "bench" / "pi_fetch_capture.cjs"}"',
                "PI_BENCH_CAPTURE": str(capture),
                "PI_BENCH_SERVER_URL": "http://127.0.0.1:1/v1",
                "PI_BENCH_MAX_TOKENS": "3",
                "PI_BENCH_TEMPERATURE": "0",
            })
            completed = subprocess.run(
                [
                    "node",
                    "-e",
                    "fetch(process.argv[1], {method:'POST',body:'{}'}).catch(()=>process.exit(0))",
                    "http://127.0.0.1:1/v1/chat/completions",
                ],
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
                check=False,
            )
            records = [json.loads(line) for line in capture.read_text().splitlines()]

        self.assertEqual(completed.returncode, 0)
        self.assertEqual(records[0]["response_status"], None)
        self.assertIn("fetch failed", records[0]["error"])
        self.assertIsInstance(records[0]["wall_milliseconds"], int)

    @unittest.skipUnless(shutil.which("node"), "Node is required")
    def test_cancelled_request_aborts_passthrough_fetch(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            capture = Path(temporary_dir) / "capture.jsonl"
            env = os.environ.copy()
            env.update({
                "NODE_OPTIONS": f'--require="{Path(__file__).resolve().parents[1] / "bench" / "pi_fetch_capture.cjs"}"',
                "PI_BENCH_CAPTURE": str(capture),
                "PI_BENCH_SERVER_URL": "http://example.test/v1",
            })
            completed = subprocess.run(
                [
                    "node",
                    "-e",
                    """
                    globalThis.fetch = (url, init) => new Promise((resolve, reject) => {
                      if (!init.signal) {
                        reject(new Error("missing request signal"));
                        return;
                      }
                      init.signal.addEventListener("abort", () => reject(new Error("request aborted")), { once: true });
                    });
                    process.exitCode = 1;
                    const controller = new AbortController();
                    const pending = fetch(process.argv[1], {
                      method: "POST",
                      body: "{}",
                      signal: controller.signal,
                    });
                    setTimeout(() => controller.abort(), 10);
                    pending.then(
                      () => { console.error("request unexpectedly completed"); process.exit(2); },
                      error => {
                        if (error.message === "request aborted") {
                          process.exitCode = 0;
                          return;
                        }
                        console.error(error.message);
                        process.exit(3);
                      },
                    );
                    """,
                    "http://example.test/v1/chat/completions",
                ],
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
                check=False,
            )

        self.assertEqual(completed.returncode, 0, completed.stderr)

    @unittest.skipUnless(shutil.which("pi") and shutil.which("node"), "Pi and Node are required")
    def test_survives_real_pi_http_dispatcher_initialization(self):
        from bench.profile import generate_agent_dir

        received = []
        authorization = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                received.append(json.loads(self.rfile.read(length)))
                authorization.append(self.headers.get("Authorization"))
                body = (
                    b'data: {"choices":[{"index":0,"delta":{"role":"assistant","content":"Hi"},"finish_reason":null}]}\n\n'
                    b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}],'
                    b'"usage":{"prompt_tokens":4,"completion_tokens":1},'
                    b'"timings":{"cache_n":0,"prompt_n":4,"predicted_n":1}}\n\n'
                    b'data: [DONE]\n\n'
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir:
                root = Path(temporary_dir)
                agent_dir = root / "agent"
                capture = root / "capture.jsonl"
                generate_agent_dir(
                    Path(__file__).resolve().parents[1] / "profiles" / "pi-local" / "templates",
                    agent_dir,
                    base_url="http://127.0.0.1:1/v1",
                    model="example/model",
                    context_window=65536,
                )
                env = os.environ.copy()
                env.pop("PI_BENCH_API_KEY", None)
                env.update(
                    {
                        "PI_CODING_AGENT_DIR": str(agent_dir),
                        "PI_LOCAL_API_KEY": "local",
                        "NODE_OPTIONS": f'--require="{Path(__file__).resolve().parents[1] / "bench" / "pi_fetch_capture.cjs"}"',
                        "PI_BENCH_CAPTURE": str(capture),
                        "PI_BENCH_SERVER_URL": f"http://127.0.0.1:{server.server_port}/v1",
                        "PI_BENCH_MAX_TOKENS": "3",
                        "PI_BENCH_TEMPERATURE": "0",
                        "PI_BENCH_CACHE_PROMPT": "false",
                        "PI_BENCH_REDIRECT": "1",
                    }
                )
                completed = subprocess.run(
                    [
                        "pi",
                        "--provider", "local-llama",
                        "--model", "example/model",
                        "--no-session",
                        "--no-extensions",
                        "--no-skills",
                        "--no-mcp",
                        "--no-prompt-templates",
                        "--offline",
                        "-p", "Say hi.",
                    ],
                    cwd=root,
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                records = [json.loads(line) for line in capture.read_text().splitlines()]
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(received[-1]["max_tokens"], 3)
        self.assertIsNone(authorization[-1])
        self.assertIn('"predicted_n":1', records[-1]["response_text"])
    @unittest.skipUnless(shutil.which("node"), "Node is required to exercise Pi's fetch capture")
    def test_overrides_generation_fields_and_captures_stream_timings(self):
        requests = []
        request_headers = []
        request_paths = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                requests.append(json.loads(self.rfile.read(length)))
                request_headers.append(dict(self.headers.items()))
                request_paths.append(self.path)
                role = b'data: {"choices":[{"delta":{"role":"assistant"}}]}\r\n\r\n'
                content = b'data: {"choices":[{"delta":{"content":"Hi"}}]}\r\n\r\n'
                tail = (
                    b'data: {"usage":{"prompt_tokens":4,"completion_tokens":1},'
                    b'"timings":{"cache_n":0,"prompt_n":4,"predicted_n":1}}\r\n\r\n'
                    b'data: [DONE]\r\n\r\n'
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(role + content + tail)))
                self.end_headers()
                self.wfile.write(role)
                self.wfile.flush()
                time.sleep(0.05)
                self.wfile.write(content[:-4])
                self.wfile.write(b"\r")
                self.wfile.flush()
                time.sleep(0.01)
                self.wfile.write(b"\n\r")
                self.wfile.flush()
                time.sleep(0.01)
                self.wfile.write(b"\n" + tail)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir:
                root = Path(temporary_dir)
                capture = root / "capture.jsonl"
                agent_dir = root / "agent"
                generate_agent_dir(
                    Path(__file__).resolve().parents[1] / "profiles" / "pi-local" / "templates",
                    agent_dir,
                    base_url="http://127.0.0.1:8080/v1",
                    model="x",
                    context_window=65536,
                    max_tokens=3,
                )
                generated_profile = json.loads((agent_dir / "models.json").read_text())
                env = os.environ.copy()
                env.update(
                    {
                        "NODE_OPTIONS": f'--require="{Path(__file__).resolve().parents[1] / "bench" / "pi_fetch_capture.cjs"}"',
                        "PI_BENCH_CAPTURE": str(capture),
                        "PI_BENCH_SERVER_URL": f"http://127.0.0.1:{server.server_port}/v1",
                        "PI_BENCH_MAX_TOKENS": "3",
                        "PI_BENCH_TEMPERATURE": "0",
                        "PI_BENCH_API_KEY": "benchmark-only",
                        "PI_BENCH_CACHE_PROMPT": "false",
                        "PI_BENCH_REDIRECT": "1",
                    }
                )
                completed = subprocess.run(
                    [
                        "node",
                        "-e",
                        "fetch(process.argv[1], {method:'POST', headers:{'content-type':'application/json'}, body:JSON.stringify({model:'x',messages:[{role:'user',content:'benchmark-only'}],max_completion_tokens:99,temperature:0.9,stream:true})}).then(r=>r.text()).then(()=>{})",
                        f"http://127.0.0.1:{server.server_port}/v10/chat/completions",
                    ],
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                records = [json.loads(line) for line in capture.read_text().splitlines()]
                capture_mode = capture.stat().st_mode & 0o777

            self.assertEqual(request_paths[0], "/v1/chat/completions")
            self.assertEqual(extract_max_tokens(generated_profile), 3)
            self.assertEqual(requests[0]["max_completion_tokens"], 3)
            self.assertNotIn("max_tokens", requests[0])
            self.assertEqual(requests[0]["temperature"], 0)
            self.assertFalse(requests[0]["cache_prompt"])
            self.assertEqual({key.lower(): value for key, value in request_headers[0].items()}["authorization"], "Bearer benchmark-only")
            self.assertIn('"predicted_n":1', records[0]["response_text"])
            self.assertGreaterEqual(records[0]["time_to_first_token_milliseconds"], 40)
            self.assertNotIn("benchmark-only", json.dumps(records))
            self.assertIn("[REDACTED]", json.dumps(records))
            self.assertEqual(capture_mode, 0o600)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    @unittest.skipUnless(shutil.which("node"), "Node is required to exercise Pi's fetch capture")
    def test_refuses_native_cross_origin_redirects_with_custom_credentials(self):
        destination_keys = []
        redirect_requests = []

        class Destination(BaseHTTPRequestHandler):
            def do_POST(self):
                destination_keys.append(self.headers.get("x-api-key"))
                self.send_response(200)
                self.end_headers()

            def log_message(self, format, *args):
                pass

        destination = ThreadingHTTPServer(("127.0.0.1", 0), Destination)
        destination_thread = threading.Thread(target=destination.serve_forever, daemon=True)
        destination_thread.start()

        class Redirect(BaseHTTPRequestHandler):
            def do_POST(self):
                redirect_requests.append(self.path)
                self.send_response(307)
                self.send_header("Location", f"http://127.0.0.1:{destination.server_port}/v1/chat/completions")
                self.end_headers()

            def log_message(self, format, *args):
                pass

        redirect = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        redirect_thread = threading.Thread(target=redirect.serve_forever, daemon=True)
        redirect_thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir:
                env = os.environ.copy()
                env.update(
                    {
                        "NODE_OPTIONS": f'--require="{Path(__file__).resolve().parents[1] / "bench" / "pi_fetch_capture.cjs"}"',
                        "PI_BENCH_CAPTURE": str(Path(temporary_dir) / "capture.jsonl"),
                        "PI_BENCH_SERVER_URL": f"http://127.0.0.1:{redirect.server_port}/v1",
                        "PI_BENCH_MAX_TOKENS": "3",
                        "PI_BENCH_TEMPERATURE": "0",
                    }
                )
                completed = subprocess.run(
                    [
                        "node",
                        "-e",
                        "fetch(process.argv[1], {method:'POST', headers:{'content-type':'application/json','x-api-key':'provider-key'}, body:JSON.stringify({messages:[],stream:true})}).then(()=>process.exit(1)).catch(()=>process.exit(0))",
                        f"http://127.0.0.1:{redirect.server_port}/v1/chat/completions",
                    ],
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
        finally:
            redirect.shutdown()
            redirect.server_close()
            redirect_thread.join(timeout=2)
            destination.shutdown()
            destination.server_close()
            destination_thread.join(timeout=2)

        self.assertEqual(redirect_requests, ["/v1/chat/completions"])
        self.assertEqual(destination_keys, [])


class FinalPayloadTests(unittest.TestCase):
    def test_rejects_malformed_and_non_finite_token_counts(self):
        for usage in ({"prompt_tokens": True}, {"prompt_tokens": float("inf")}):
            with self.subTest(usage=usage), self.assertRaises(ValueError):
                final_server_payload([{"usage": usage}])

    def test_combines_usage_and_timings_from_different_stream_events(self):
        events = [
            {"choices": [{"delta": {"content": "Hi"}}]},
            {"usage": {"prompt_tokens": 8, "completion_tokens": 1}},
            {"timings": {"cache_n": 6, "prompt_n": 2, "predicted_n": 1}},
        ]

        self.assertEqual(
            final_server_payload(events),
            {
                "usage": {"prompt_tokens": 8, "completion_tokens": 1},
                "timings": {"cache_n": 6, "prompt_n": 2, "predicted_n": 1},
            },
        )


class BenchmarkIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("pi") and shutil.which("node"), "Pi and Node are required")
    def test_runs_all_five_configurations_through_real_pi_and_local_http(self):
        from bench.profile import generate_agent_dir

        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                request_body = json.loads(self.rfile.read(length))
                requests.append(request_body)
                has_tool_result = any(message.get("role") == "tool" for message in request_body.get("messages", []))
                if request_body.get("tools") and not has_tool_result:
                    body = (
                        b'data: {"choices":[{"index":0,"delta":{"role":"assistant",'
                        b'"tool_calls":[{"index":0,"id":"call_read","type":"function",'
                        b'"function":{"name":"read","arguments":"{\\\"path\\\":\\\"README.md\\\"}"}}]},'
                        b'"finish_reason":null}]}\n\n'
                        b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}],'
                        b'"usage":{"prompt_tokens":12,"completion_tokens":1},'
                        b'"timings":{"cache_n":8,"prompt_n":4,"predicted_n":1,'
                        b'"prompt_per_second":100.0,"predicted_per_second":20.0}}\n\n'
                        b'data: [DONE]\n\n'
                    )
                else:
                    body = (
                        b'data: {"choices":[{"index":0,"delta":{"role":"assistant","content":"Hi"},"finish_reason":null}]}\n\n'
                        b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}],'
                        b'"usage":{"prompt_tokens":12,"completion_tokens":1},'
                        b'"timings":{"cache_n":8,"prompt_n":4,"predicted_n":1,'
                        b'"prompt_per_second":100.0,"predicted_per_second":20.0}}\n\n'
                        b'data: [DONE]\n\n'
                    )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir:
                root = Path(temporary_dir)
                full_agent = root / "full-agent"
                local_agent = root / "local-agent"
                base_url = f"http://127.0.0.1:{server.server_port}/v1"
                template_dir = Path(__file__).resolve().parents[1] / "profiles" / "pi-local" / "templates"
                generate_agent_dir(
                    template_dir,
                    full_agent,
                    base_url=base_url,
                    model="example/model",
                    context_window=65536,
                )
                args = Namespace(
                    api_key_env=None,
                    base_url=base_url,
                    model="example/model",
                    pi_provider="local-llama",
                    question="Say hi.",
                    repetitions=1,
                    max_tokens=3,
                    temperature=0.0,
                    output_dir=str(root / "results"),
                    nvidia_smi="/bin/false",
                    context_window=65536,
                    cold_prime_words=10,
                )
                with mock.patch.dict(
                    os.environ,
                    {
                        "PI_CODING_AGENT_DIR": str(full_agent),
                        "PI_LOCAL_AGENT_DIR": str(local_agent),
                        "PI_LOCAL_API_KEY": "local",
                    },
                ):
                    self.assertEqual(benchmark(args), 0)
                result_paths = list((root / "results").glob("*.json"))
                document = json.loads(result_paths[0].read_text())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(
            [run["configuration"] for run in document["runs"]],
            ["direct_http", "full_pi_cold", "full_pi_warm", "pi_local_cold", "pi_local_warm"],
        )
        self.assertTrue(all(run["status"] == "ok" for run in document["runs"]))
        self.assertEqual(set(document["medians"]), {run["configuration"] for run in document["runs"]})
        self.assertGreaterEqual(sum(body.get("max_tokens") == 3 for body in requests), 9)
        self.assertEqual(len(requests), 12)
        pi_runs = [run for run in document["runs"] if run["configuration"] != "direct_http"]
        self.assertTrue(all(run["server_request_count"] == 2 for run in pi_runs))
        self.assertTrue(all(len(run["server_requests"]) == 2 for run in pi_runs))
        self.assertTrue(all(run["metrics"]["initial_input_tokens"] == 12 for run in pi_runs))
        self.assertTrue(all(run["metrics"]["time_to_first_token_seconds"] is not None for run in pi_runs))
        self.assertTrue(all(run["metrics"]["prefill_tokens_per_second"] == 100.0 for run in pi_runs))
        self.assertTrue(all(run["metrics"]["generation_tokens_per_second"] == 20.0 for run in pi_runs))

    @unittest.skipUnless(shutil.which("pi") and shutil.which("node"), "Pi and Node are required")
    def test_redacts_api_key_from_persisted_pi_failure(self):
        from bench.profile import generate_agent_dir

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                request_body = json.loads(self.rfile.read(length))
                if request_body.get("tools"):
                    body = b'{"error":{"message":"Invalid key: REVIEW-SYNTHETIC-KEY-NOT-REAL"}}'
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = (
                    b'data: {"choices":[{"index":0,"delta":{"content":"Hi"},"finish_reason":null}]}\n\n'
                    b'data: {"usage":{"prompt_tokens":4,"completion_tokens":1},'
                    b'"timings":{"cache_n":0,"prompt_n":4,"predicted_n":1}}\n\n'
                    b'data: [DONE]\n\n'
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary_dir:
                root = Path(temporary_dir)
                agent_dir = root / "agent"
                base_url = f"http://127.0.0.1:{server.server_port}/v1"
                generate_agent_dir(
                    Path(__file__).resolve().parents[1] / "profiles" / "pi-local" / "templates",
                    agent_dir,
                    base_url=base_url,
                    model="example/model",
                    context_window=65536,
                )
                args = Namespace(
                    api_key_env="REVIEW_BENCHMARK_KEY",
                    base_url=base_url,
                    model="example/model",
                    pi_provider="local-llama",
                    question="Say hi.",
                    repetitions=1,
                    max_tokens=3,
                    temperature=0.0,
                    output_dir=str(root / "results"),
                    nvidia_smi="/bin/false",
                    context_window=65536,
                    cold_prime_words=10,
                )
                with mock.patch.dict(
                    os.environ,
                    {
                        "PI_CODING_AGENT_DIR": str(agent_dir),
                        "PI_LOCAL_AGENT_DIR": str(root / "local-agent"),
                        "PI_LOCAL_API_KEY": "REVIEW-SYNTHETIC-KEY-NOT-REAL",
                        "REVIEW_BENCHMARK_KEY": "REVIEW-SYNTHETIC-KEY-NOT-REAL",
                    },
                ):
                    self.assertEqual(benchmark(args), 1)
                result_paths = list((root / "results").glob("*.json"))
                result_text = result_paths[0].read_text()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertNotIn("REVIEW-SYNTHETIC-KEY-NOT-REAL", result_text)
        self.assertIn("[REDACTED]", result_text)


class PartialResultTests(unittest.TestCase):
    def test_keyboard_interrupt_still_persists_json_and_summary(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            args = Namespace(
                api_key_env=None,
                base_url="http://127.0.0.1:8080/v1",
                model="example/model",
                pi_provider="local-llama",
                question="question",
                repetitions=1,
                max_tokens=3,
                temperature=0.0,
                output_dir=temporary_dir,
                nvidia_smi="unused",
                context_window=65536,
                cold_prime_words=10,
            )
            prime = {
                "payload": {
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                    "timings": {"cache_n": 0, "prompt_n": 1},
                },
                "wall_seconds": 0.1,
                "ttft_seconds": 0.01,
            }
            with (
                mock.patch("bench.run.direct_completion", return_value=prime),
                mock.patch("bench.run.run_measurement", side_effect=KeyboardInterrupt),
                self.assertRaises(KeyboardInterrupt),
            ):
                benchmark(args)

            json_paths = list(Path(temporary_dir).glob("*.json"))
            self.assertEqual(len(json_paths), 1)
            document = json.loads(json_paths[0].read_text())
            self.assertEqual(document["aborted"], "benchmark interrupted")
            self.assertEqual(document["schema_version"], 2)
            self.assertEqual(document["record_type"], "speed_probe")
            self.assertEqual(len(list(Path(temporary_dir).glob("*-summary.md"))), 1)


class SummaryTests(unittest.TestCase):
    def test_writes_summary_when_optional_server_metrics_are_missing(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            path = Path(temporary_dir) / "summary.md"
            write_summary(path, {
                "base_url": "https://example.test/v1",
                "model": "example/model",
                "server": {},
                "repetitions": 1,
                "medians": {"direct_http": {"input_tokens": 4, "generated_tokens": 1}},
            })
            self.assertIn("| direct_http | n/a | 4 | n/a | n/a | 1 | n/a | n/a | n/a | n/a |", path.read_text())

    def test_warm_cache_misses_are_not_included_in_success_medians(self):
        runs = [
            {"configuration": "full_pi_warm", "status": "warm_cache_miss", "metrics": {"wall_seconds": 9, "cached_tokens": 0}},
            {"configuration": "full_pi_warm", "status": "ok", "metrics": {"wall_seconds": 3, "cached_tokens": 10}},
        ]

        self.assertEqual(summarize_runs(runs)["full_pi_warm"], {"wall_seconds": 3, "cached_tokens": 10})

    def test_summarizes_numeric_medians_by_configuration(self):
        runs = [
            {"configuration": "direct_cold", "status": "ok", "metrics": {"wall_seconds": 1.0, "generated_tokens": 5}},
            {"configuration": "direct_cold", "status": "ok", "metrics": {"wall_seconds": 3.0, "generated_tokens": 7}},
            {"configuration": "direct_cold", "status": "ok", "metrics": {"wall_seconds": 2.0, "generated_tokens": 6}},
            {"configuration": "full_pi_warm", "status": "error", "metrics": None},
        ]

        self.assertEqual(
            summarize_runs(runs),
            {"direct_cold": {"wall_seconds": 2.0, "generated_tokens": 6}},
        )


if __name__ == "__main__":
    unittest.main()
