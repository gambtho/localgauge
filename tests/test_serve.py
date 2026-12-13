import errno
import json
import socket
import subprocess
import threading
import unittest
from unittest import mock
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from evals.bench_control import load_presets
from evals.schema2 import adapt_reference_directory, adapt_result
from evals.serve import (
    make_server,
    parse_serve_args,
    resident_probe,
    resolve_result_paths,
)
from evals.verdicts import detect_resident_setup
from evals.viewer import ViewerIndex


class _ExternalAttributeParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.external = []

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in {"href", "src"} and value and value.startswith(("http://", "https://", "//")):
                self.external.append((tag, name, value))


class _FakeBenchController:
    def __init__(self):
        self.presets = load_presets(Path("."))
        self.token = "bench-test-token"
        self.queued = []

    def probe(self):
        return {
            "reachable": True,
            "base_url": "http://127.0.0.1:9999/v1",
            "slots": 1,
            "alias": "example/model:Q4",
            "setup_id": None,
            "setup_label": "Unknown model",
            "reason": None,
        }

    def status(self):
        return {"runs": list(self.queued), "queue_depth": len(self.queued)}

    def queue(self, preset_id):
        if preset_id not in self.presets:
            from evals.bench_control import BenchRefusal
            raise BenchRefusal(f"unknown preset: {preset_id}")
        row = {"id": f"run-{len(self.queued) + 1}", "preset_id": preset_id, "state": "queued"}
        self.queued.append(row)
        return row

    def stop(self, run_id):
        return {"id": run_id, "state": "stopping"}

    def remove(self, run_id):
        return {"id": run_id, "removed": True}

    def log_text(self, run_id):
        if not any(row["id"] == run_id for row in self.queued):
            from evals.bench_control import BenchRefusal
            raise BenchRefusal(f"unknown run: {run_id}")
        return "fake suite log\n"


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
        cls.server = make_server(cls.index, host="127.0.0.1", port=0, no_resident_check=True)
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
        self.assertEqual(data["a"]["label"], "caveling-2-mini-GGUF Q4_K_M 64K · max 8K · 900 s")

    def test_resident_probe_matches_the_stub_without_contacting_another_endpoint(self):
        requested = []
        def stub(url, *, timeout):
            requested.append((url, timeout))
            return {
                "model_alias": "caveman-so/caveling-2-mini-GGUF:Q4_K_M",
                "n_ctx": 65536,
                "total_slots": 1,
            }

        endpoint = resident_probe(
            self.index,
            "http://127.0.0.1:9011/v1",
            get_json_func=stub,
        )

        self.assertEqual(requested, [("http://127.0.0.1:9011/props", 2)])
        self.assertTrue(endpoint["reachable"])
        self.assertEqual(endpoint["slots"], 1)
        self.assertEqual(endpoint["setup_id"], self.index.resident_setup_id)

    def test_reachable_unknown_resident_clears_previous_identity(self):
        previous = self.index.resident_setup_id
        self.index.resident_setup_id = "known-before-refresh"

        endpoint = resident_probe(
            self.index,
            "http://127.0.0.1:9011/v1",
            get_json_func=lambda _url, timeout: {
                "model_alias": "new/unknown:model",
                "n_ctx": 12345,
                "total_slots": 1,
            },
        )

        self.assertIsNone(endpoint["setup_id"])
        self.assertIsNone(self.index.resident_setup_id)
        self.index.resident_setup_id = previous

    def test_custom_results_are_additive_to_committed_reference(self):
        paths = resolve_result_paths([Path("scratch/my-results")])
        self.assertEqual(paths[0], Path("results/reference"))
        self.assertIn(Path("scratch/my-results"), paths)

    def test_default_bind_is_loopback_and_non_loopback_requires_explicit_host(self):
        with mock.patch.dict("os.environ", {"LOCALGAUGE_CONFIG": "/nonexistent/localgauge/config.json"}):
            self.assertEqual(parse_serve_args([]).host, "127.0.0.1")
            self.assertTrue(parse_serve_args(["--host", "0.0.0.0"]).allow_non_loopback)
            self.assertFalse(parse_serve_args([]).allow_non_loopback)

    def test_every_phase_a_page_has_an_html_and_json_twin(self):
        compare = f"/compare?a={self.setup_a}&b={self.setup_b}&set=polyglot-10"
        pages = [
            ("/overview?set=polyglot-10", b"Localgauge overview"),
            ("/bench", b"Localgauge bench"),
            (f"/suites/{self.suite_id}", b"Localgauge suite"),
            (f"/runs/{self.run_record['run_id']}/attempts/1", b"Localgauge attempt"),
            (compare, b"Localgauge compare"),
            ("/machines/personal-4060ti", b"Localgauge machine"),
            ("/suites", b"Localgauge suites"),
            ("/machines", b"Localgauge machines"),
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

    def test_bench_page_has_semantic_control_sections_and_json_twin(self):
        _, headers, body = self.get("/bench")
        self.assertIn("connect-src 'self'", headers["Content-Security-Policy"])
        text = body.decode()
        for label in ("Running now:", "Run a benchmark", "Queue", "Recent results", "Run control is off"):
            self.assertIn(label, text)
        self.assertIn("<table", text)
        self.assertIn("data-control-token", text)
        self.assertIn('href="/bench" aria-current="page"', text)
        self.assertIn("queueSignature", text)
        self.assertIn("document.activeElement", text)

        _, _, body = self.get("/bench.json")
        data = json.loads(body)
        self.assertIn("endpoint", data)
        self.assertIn("presets", data)
        self.assertIn("runs", data)
        self.assertIn("control_token", data)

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
        self.assertIn("Compared on the tasks both models ran", text)
        self.assertIn("Per task", text)
        self.assertIn("Settings that differ", text)
        self.assertNotIn("ranking", text)
        self.assertGreater(text.count("<option value="), 2)

    def test_attempt_places_timing_breakdown_and_evidence_in_semantic_sections(self):
        _, _, html_body = self.get(f"/runs/{self.run_record['run_id']}/attempts/1")
        text = html_body.decode()
        self.assertIn(">Result</h2>", text)
        self.assertIn("Reading prompt", text)
        self.assertIn("writing", text)
        self.assertIn("tools and other", text)
        self.assertNotIn("unexplained remainder", text)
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
        self.assertIn("Pass rate", text)
        self.assertIn('title="Measured: read straight from the result files."', text)
        self.assertNotIn('class="evidence measured">measured</span> <', text.split("How these numbers are made")[0])
        self.assertIn("median, tasks both passed", text)
        self.assertIn("Mean generated tokens", text)
        self.assertIn("1×", text)

    def test_html_pages_use_plain_display_vocabulary(self):
        for path in (
            "/overview?set=polyglot-10",
            f"/suites/{self.suite_id}",
            f"/runs/{self.run_record['run_id']}/attempts/1",
            f"/compare?a={self.setup_a}&b={self.setup_b}&set=polyglot-10",
            "/bench",
        ):
            with self.subTest(path=path):
                _, _, body = self.get(path)
                text = body.decode()
                self.assertNotIn("ran_out_of_tokens_or_turns", text)
                self.assertNotIn("a_better", text)
                self.assertNotIn("b_better", text)
                self.assertNotIn("indistinguishable", text)

    def test_accept_json_and_content_security_apply_to_every_page(self):
        status, headers, body = self.get("/overview", accept="application/json")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["Content-Type"])
        self.assertEqual(headers["Content-Security-Policy"], "default-src 'self'; connect-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' data:; font-src 'self'; object-src 'none'")
        json.loads(body)

    def test_html_serves_no_external_links_fonts_or_scripts(self):
        _, _, body = self.get("/overview?set=polyglot-10")
        parser = _ExternalAttributeParser()
        parser.feed(body.decode())
        self.assertEqual(parser.external, [])
        self.assertIn('/assets/fonts/PlexSansVar.woff2', body.decode())

    def test_bundled_fonts_and_license_are_served_same_origin(self):
        for path, content_type, marker in (
            ("/assets/fonts/PlexSansVar.woff2", "font/woff2", b"wOF2"),
            ("/assets/fonts/OFL.txt", "text/plain", b"SIL OPEN FONT LICENSE"),
        ):
            with self.subTest(path=path):
                status, headers, body = self.get(path)
                self.assertEqual(status, 200)
                self.assertIn(content_type, headers["Content-Type"])
                self.assertIn(marker, body)

    def test_navigation_targets_index_pages(self):
        _, _, body = self.get("/overview?set=polyglot-10")
        text = body.decode()
        self.assertIn('href="/suites"', text)
        self.assertIn('href="/machines"', text)
        self.assertNotIn('href="/overview?set=polyglot-10" aria-current="page"', text)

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
        self.assertIn(b"/bench.json", body)
        self.assertIn(b"queue_run", body)


class BenchMutationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = ViewerIndex.from_paths([Path("results/reference")], repo_root=Path("."))

    def serve(self, *, host="127.0.0.1"):
        controller = _FakeBenchController()
        server = make_server(
            self.index,
            host=host,
            port=0,
            bench_controller=controller,
            control_token=controller.token,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        def stop():
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.addCleanup(stop)
        return base, controller

    def post(self, base, path, payload, *, origin=None, token="bench-test-token"):
        headers = {"Content-Type": "application/json"}
        if origin is not None:
            headers["Origin"] = origin
        if token is not None:
            headers["X-Localgauge-Token"] = token
        request = Request(base + path, method="POST", data=json.dumps(payload).encode(), headers=headers)
        with urlopen(request) as response:
            return response.status, json.load(response)

    def assert_http_error(self, base, path, payload, *, origin=None, token="bench-test-token", status=403):
        with self.assertRaises(HTTPError) as raised:
            self.post(base, path, payload, origin=origin, token=token)
        self.assertEqual(raised.exception.code, status)
        raised.exception.close()

    def test_loopback_mutation_requires_matching_origin_and_token(self):
        base, controller = self.serve()

        self.assert_http_error(base, "/queue_run", {"preset_id": "polyglot-10"}, origin="http://evil.invalid")
        self.assert_http_error(base, "/queue_run", {"preset_id": "polyglot-10"}, origin=base, token=None)
        self.assertEqual(controller.queued, [])

        status, data = self.post(base, "/queue_run", {"preset_id": "polyglot-10"}, origin=base)
        self.assertEqual(status, 200)
        self.assertEqual(data["state"], "queued")
        self.assertEqual(len(controller.queued), 1)

    def test_control_actions_accept_post_only(self):
        base, controller = self.serve()
        for method in ("PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                with self.assertRaises(HTTPError) as raised:
                    request = Request(
                        base + "/queue_run",
                        method=method,
                        data=json.dumps({"preset_id": "polyglot-10"}).encode(),
                        headers={
                            "Content-Type": "application/json",
                            "Origin": base,
                            "X-Localgauge-Token": "bench-test-token",
                        },
                    )
                    urlopen(request)
                self.assertEqual(raised.exception.code, 405)
                raised.exception.close()
        self.assertEqual(controller.queued, [])

    def test_mutations_refuse_unknown_presets_and_extra_caller_arguments(self):
        base, controller = self.serve()

        self.assert_http_error(base, "/queue_run", {"preset_id": "unknown"}, origin=base, status=400)
        self.assert_http_error(
            base,
            "/queue_run",
            {"preset_id": "polyglot-10", "argv": ["touch", "no"]},
            origin=base,
            status=400,
        )
        self.assertEqual(controller.queued, [])

    def test_run_log_is_available_only_for_a_controller_owned_run(self):
        base, controller = self.serve()
        controller.queue("polyglot-10")

        with urlopen(base + "/run_logs/run-1") as response:
            self.assertIn("text/plain", response.headers["Content-Type"])
            self.assertEqual(response.read(), b"fake suite log\n")
        with self.assertRaises(HTTPError) as raised:
            urlopen(base + "/run_logs/not-a-run")
        self.assertEqual(raised.exception.code, 404)
        raised.exception.close()

    def test_run_status_exposes_queue_without_mutation(self):
        base, controller = self.serve()
        controller.queue("polyglot-10")

        with urlopen(base + "/run_status") as response:
            data = json.load(response)

        self.assertEqual(len(data["runs"]), 1)
        self.assertEqual(data["runs"][0]["state"], "queued")
        self.assertNotIn("control_token", data)

    def test_non_loopback_bind_disables_and_refuses_control_routes(self):
        base, controller = self.serve(host="0.0.0.0")

        with urlopen(base + "/bench") as response:
            body = response.read().decode()
        self.assertIn("Run control is off", body)
        self.assertIn("non-loopback", body)
        self.assert_http_error(base, "/queue_run", {"preset_id": "polyglot-10"}, origin=base)
        self.assertEqual(controller.queued, [])


class BenchResultRefreshTests(unittest.TestCase):
    def test_completed_bench_results_refresh_without_replacing_controller(self):
        import tempfile

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            result_dir = root / "runs"
            result_dir.mkdir()
            index = ViewerIndex([], {"failed": 0, "files": []}, machines={}, repo_root=root)
            controller = _FakeBenchController()
            server = make_server(
                index,
                host="127.0.0.1",
                port=0,
                result_paths=[result_dir],
                bench_controller=controller,
                no_resident_check=True,
            )
            self.addCleanup(server.server_close)
            (result_dir / "new-summary.json").write_text(json.dumps({
                "record_type": "suite_summary",
                "run_id": "new-run",
                "model": "new/model",
                "started_at": "2026-01-01T00:00:00Z",
                "finished_at": "2026-01-01T00:01:00Z",
                "tasks": [{"task": "task-1", "passes": 1, "attempts": 1}],
                "task_set": {"id": "real-tasks", "version": "v1"},
            }))

            server.refresh_result_index()

            self.assertIs(server.bench_controller, controller)
            self.assertIn("new-run", server.viewer_index.suites)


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
