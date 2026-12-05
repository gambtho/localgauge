import contextlib
import errno
import json
import socket
import subprocess
import threading
import unittest
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from evals.schema2 import adapt_reference_directory, adapt_result
from evals.verdicts import detect_resident_setup
from evals.serve import make_server, parse_serve_args, resolve_result_paths
from evals.viewer import ViewerIndex


class _ExternalAttributeParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.external = []

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in {"href", "src"} and value and value.startswith(("http://", "https://", "//")):
                self.external.append((tag, name, value))


class ServeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, records = adapt_reference_directory("results/reference")
        resident = next(
            record["setup"]["id"] for record in records
            if record["run_id"].startswith("20261202T010000Z-caveling")
        )
        cls.index = ViewerIndex.from_paths(
            [Path("results/reference")],
            repo_root=Path("."),
            resident_setup_id=resident,
            resident_status="recognised",
        )
        cls.server = make_server(cls.index, host="127.0.0.1", port=0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        rows = cls.index.overview("polyglot-10")["rows"]
        cls.setup_a, cls.setup_b = rows[0]["setup_id"], rows[1]["setup_id"]
        cls.suite_id = "20261202T010000Z-caveling-q4-k-m-64k-polyglot-suite"
        cls.run_record = next(iter(cls.index.task_runs.values()))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def get(self, path, *, accept=None):
        request = Request(self.base + path, headers={"Accept": accept} if accept else {})
        with urlopen(request) as response:
            return response.status, dict(response.headers), response.read()

    def test_public_dispatcher_exposes_serve(self):
        completed = subprocess.run(
            [str(Path("localgauge").resolve()), "serve", "--help"],
            cwd=Path("."),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--host", completed.stdout)

    def test_ipv6_loopback_uses_an_ipv6_server_socket(self):
        try:
            server = make_server(self.index, host="::1", port=0)
        except OSError as error:
            if error.errno == errno.EADDRNOTAVAIL:
                self.skipTest("IPv6 loopback is unavailable on this host")
            raise
        self.addCleanup(server.server_close)
        self.assertEqual(server.address_family, socket.AF_INET6)

    def test_compare_defaults_a_to_the_detected_resident_setup(self):
        resident = detect_resident_setup(
            "http://127.0.0.1:8080/v1",
            self.index.records,
            get_json=lambda _url: {
                "model_alias": "caveman-so/caveling-2-mini-GGUF:Q4_K_M",
                "n_ctx": 65536,
                "total_slots": 1,
            },
        )
        self.index.resident_setup_id = resident["setup_id"]

        with urlopen(self.base + "/compare.json?set=polyglot-10") as response:
            data = json.load(response)

        self.assertEqual(data["a"]["setup_id"], resident["setup_id"])
        self.assertEqual(data["a"]["label"], "caveling-2-mini-GGUF Q4_K_M 64K")

    def test_custom_results_are_additive_to_committed_reference(self):
        paths = resolve_result_paths([Path("scratch/my-results")])
        self.assertEqual(paths[0], Path("results/reference"))
        self.assertIn(Path("scratch/my-results"), paths)

    def test_default_bind_is_loopback_and_non_loopback_requires_explicit_host(self):
        self.assertEqual(parse_serve_args([]).host, "127.0.0.1")
        self.assertTrue(parse_serve_args(["--host", "0.0.0.0"]).allow_non_loopback)
        self.assertFalse(parse_serve_args([]).allow_non_loopback)

    def test_every_phase_a_page_has_an_html_and_json_twin(self):
        compare = f"/compare?a={self.setup_a}&b={self.setup_b}&set=polyglot-10"
        pages = [
            ("/overview?set=polyglot-10", b"Localgauge overview"),
            (f"/suites/{self.suite_id}", b"Localgauge suite"),
            (f"/runs/{self.run_record['run_id']}/attempts/1", b"Localgauge attempt"),
            (compare, b"Localgauge compare"),
            ("/machines/personal-4060ti", b"Localgauge machine"),
        ]
        for path, marker in pages:
            with self.subTest(path=path):
                status, headers, body = self.get(path)
                self.assertEqual(status, 200)
                self.assertIn("text/html", headers["Content-Type"])
                self.assertIn(marker, body)
                json_path = path.split("?", 1)[0] + ".json"
                if "?" in path:
                    json_path += "?" + path.split("?", 1)[1]
                status, headers, body = self.get(json_path)
                self.assertEqual(status, 200)
                self.assertIn("application/json", headers["Content-Type"])
                self.assertIn("status", json.loads(body))

    def test_machine_page_labels_measured_hardware_facts(self):
        _, _, body = self.get("/machines/personal-4060ti")
        text = body.decode()
        for label in ("GPU", "VRAM", "CPU", "RAM", "Operating system", "Driver", "CUDA"):
            self.assertIn(f"<dt>{label}</dt>", text)
        self.assertIn("measured", text)

    def test_compare_exposes_paired_verdict_tasks_and_setup_differences(self):
        path = f"/compare?a={self.setup_a}&b={self.setup_b}&set=polyglot-10"
        _, _, body = self.get(path)
        text = body.decode()
        self.assertIn("Paired over tasks both setups ran", text)
        self.assertIn("Per task", text)
        self.assertIn("Settings that differ", text)
        self.assertIn("never a ranking", text)
        self.assertGreater(text.count("<option value="), 2)

    def test_attempt_places_timing_breakdown_and_evidence_in_semantic_sections(self):
        _, _, html_body = self.get(f"/runs/{self.run_record['run_id']}/attempts/1")
        text = html_body.decode()
        self.assertIn("Evidence and verdict", text)
        self.assertIn("Prompt reading", text)
        self.assertIn("answer writing", text)
        self.assertIn("unexplained remainder", text)
        self.assertIn("Tool calls", text)

        _, _, json_body = self.get(f"/runs/{self.run_record['run_id']}/attempts/1.json")
        timing = json.loads(json_body)["timing"]
        self.assertTrue(timing["reported"])
        self.assertIn("prompt_ms", timing["method"])

    def test_suite_attempt_badges_link_to_exact_result_runs(self):
        suite = self.index.suite(self.suite_id)
        _, _, body = self.get(f"/suites/{self.suite_id}")
        text = body.decode()
        for task in suite["tasks"]:
            self.assertIn(f"/runs/{task['result_run_id']}/attempts/1", text)
        self.assertNotIn('class="pf">?</span>', text)

    def test_overview_places_evidence_before_comparison_summary(self):
        _, _, body = self.get("/overview?set=polyglot-10")
        text = body.decode()
        self.assertIn("Pass rate · passes/attempts · 95% interval", text)
        self.assertIn("median per-task gap", text)
        self.assertIn("Mean generated tokens", text)
        self.assertIn("1×", text)

    def test_accept_json_and_content_security_apply_to_every_page(self):
        status, headers, body = self.get("/overview", accept="application/json")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["Content-Type"])
        self.assertEqual(headers["Content-Security-Policy"], "default-src 'self'; connect-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' data:; object-src 'none'")
        json.loads(body)

    def test_html_serves_no_external_links_fonts_or_scripts(self):
        _, _, body = self.get("/overview?set=polyglot-10")
        parser = _ExternalAttributeParser()
        parser.feed(body.decode())
        self.assertEqual(parser.external, [])

    def test_read_only_server_rejects_writes(self):
        request = Request(self.base + "/overview", method="POST")
        with self.assertRaises(HTTPError) as raised:
            urlopen(request)
        self.assertEqual(raised.exception.code, 405)
        raised.exception.close()

    def test_unknown_route_and_record_are_404(self):
        for path in ("/missing", "/suites/not-a-run"):
            with self.subTest(path=path), self.assertRaises(HTTPError) as raised:
                self.get(path)
            self.assertEqual(raised.exception.code, 404)
            raised.exception.close()

    def test_schema_and_llms_routes_are_machine_readable(self):
        _, headers, body = self.get("/schema/task_run.json")
        self.assertIn("application/json", headers["Content-Type"])
        self.assertIn("schema", json.loads(body))
        _, headers, body = self.get("/llms.txt")
        self.assertIn("text/plain", headers["Content-Type"])
        self.assertIn(b"/overview.json", body)


class ServeEdgeStateTests(unittest.TestCase):
    def serve(self, index):
        server = make_server(index, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def stop():
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.addCleanup(stop)
        return f"http://127.0.0.1:{server.server_port}"

    def test_json_overview_handles_an_empty_suite_without_rendering_html_first(self):
        record = adapt_result({
            "record_type": "suite_summary",
            "model": "empty/model",
            "tasks": [],
            "task_set": {"id": "empty-set", "version": "v1"},
        }, "empty-suite.json")
        index = ViewerIndex(
            [record], {"failed": 0, "files": []}, machines={}, repo_root=Path("."),
            resident_setup_id=record["setup"]["id"],
        )

        with urlopen(self.serve(index) + "/overview.json?set=empty-set") as response:
            data = json.load(response)

        self.assertEqual(response.status, 200)
        self.assertEqual(data["rows"][0]["mean_generated_tokens"], None)

    def test_compare_json_returns_an_explicit_no_results_state(self):
        index = ViewerIndex([], {"failed": 0, "files": []}, machines={}, repo_root=Path("."))

        with urlopen(self.serve(index) + "/compare.json?set=missing") as response:
            data = json.load(response)

        self.assertEqual(response.status, 200)
        self.assertEqual(data["status"], "no_results")
        self.assertEqual(data["tasks"], [])


if __name__ == "__main__":
    unittest.main()
