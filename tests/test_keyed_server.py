"""The viewer's server check and ``route`` send the configured key, and never print it."""

import contextlib
import io
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from evals import route
from evals.schema2 import adapt_reference_directory
from evals.serve import make_server
from evals.viewer import ViewerIndex

REPO = Path(__file__).resolve().parents[1]
KEY = "test-key-value"


class KeyedServer(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        allowed = self.headers.get("Authorization") == f"Bearer {KEY}"
        self.server.keys.append(self.headers.get("Authorization"))
        body = json.dumps({"model_alias": "keyed-model", "n_ctx": 8192, "total_slots": 1} if allowed else {}).encode()
        self.send_response(200 if allowed else 401)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class KeyedServerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), KeyedServer)
        self.server.keys = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def environ(self, *, saved_url=None, **extra):
        config = self.root / "config.json"
        config.write_text(json.dumps({"schema_version": 1, "endpoint": {
            "base_url": saved_url or self.url, "api_key_env": "LG_TEST_KEY"}}))
        return {"LOCALGAUGE_CONFIG": str(config), "HOME": str(self.root), **extra}

    def bench(self, environ, host="127.0.0.1"):
        with mock.patch.dict("os.environ", environ, clear=True):
            index = ViewerIndex([], {"failed": 0, "files": []}, machines={}, repo_root=REPO)
            server = make_server(index, host=host, port=0, resident_url=self.url)
            try:
                return server.resident_probe()
            finally:
                server.bench_controller.shutdown()
                server.server_close()

    def test_bench_reaches_a_keyed_server(self):
        endpoint = self.bench(self.environ(LG_TEST_KEY=KEY))
        self.assertEqual((endpoint["reachable"], endpoint["alias"]), (True, "keyed-model"))
        self.assertNotIn(KEY, json.dumps(endpoint))

    def test_bench_says_what_is_wrong_with_the_key(self):
        cases = {
            "not set": (self.environ(), "LG_TEST_KEY is not set"),
            "with a line break": (self.environ(LG_TEST_KEY="wrong-value\n"), "invalid control characters"),
            "wrong": (self.environ(LG_TEST_KEY="wrong-value"), "HTTP 401"),
        }
        for name, (environ, text) in cases.items():
            with self.subTest(name):
                endpoint = self.bench(environ)
                self.assertFalse(endpoint["reachable"])
                self.assertIn(text, endpoint["reason"])
                self.assertNotIn("wrong-value", endpoint["reason"])

    def test_a_viewer_open_to_the_network_does_not_use_the_key(self):
        endpoint = self.bench(self.environ(LG_TEST_KEY=KEY), host="0.0.0.0")
        self.assertIn("listens on this computer alone", endpoint["reason"])
        self.assertEqual(self.server.keys, [])

    def test_bench_never_sends_another_servers_key(self):
        endpoint = self.bench(self.environ(saved_url="http://127.0.0.1:9/v1", LG_TEST_KEY=KEY))
        self.assertIn("HTTP 401", endpoint["reason"])
        self.assertEqual(self.server.keys, [None])

    def test_the_key_is_never_sent_in_plain_text_to_another_machine(self):
        self.url = "http://192.0.2.1:8080/v1"
        environ = self.environ(LG_TEST_KEY=KEY)
        with mock.patch("bench.http.open_url", side_effect=AssertionError("a request was sent")):
            self.assertIn("API keys require HTTPS", self.bench(environ)["reason"])
            self.assertIn("API keys require HTTPS", self.route(environ))

    def route(self, environ):
        _report, records = adapt_reference_directory(REPO / "results/reference", repo_root=REPO)
        suite = next(record for record in records if record["record_type"] == "suite_summary")
        (self.root / "results/runs/one").mkdir(parents=True, exist_ok=True)
        (self.root / "results/runs/one/summary.json").write_text(json.dumps({**suite, "machine_id": None}))
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            route.main([], repo_root=REPO, results_dir=self.root / "results", environ=environ)
        self.assertNotIn(KEY, output.getvalue())
        return output.getvalue()

    def test_route_reaches_a_keyed_server(self):
        self.assertIn("the setup running now (keyed-model)", self.route(self.environ(LG_TEST_KEY=KEY)))

    def test_route_says_the_server_refused_the_key(self):
        self.assertIn("HTTP 401", self.route(self.environ(LG_TEST_KEY="wrong-value")))


if __name__ == "__main__":
    unittest.main()
