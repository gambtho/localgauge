"""`localgauge doctor`: every setup problem with its fix, as text or one JSON document."""

import http.client
import io
import json
import subprocess
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError

from evals import doctor
from tests.toolfixtures import ToolTree

MODEL = "example/model:Q4_K_M"
PROPS = {"n_ctx": 65536, "total_slots": 1, "model_alias": MODEL}


def models(*ids):
    return {"object": "list", "data": [{"id": item} for item in ids]}


def http_error(url, code):
    return HTTPError(url, code, "error", Message(), io.BytesIO(b""))


class FakeServer:
    """Stands in for get_json: answers /v1/models and /props, or raises."""

    def __init__(self, models_answer=None, props_answer=None):
        self.models_answer = models(MODEL) if models_answer is None else models_answer
        self.props_answer = dict(PROPS) if props_answer is None else props_answer
        self.calls = []

    def __call__(self, url, *, timeout, api_key=None):
        self.calls.append((url, api_key))
        answer = self.models_answer if url.endswith("/v1/models") else self.props_answer
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            raise http_error(url, answer)
        return answer


def runner(*, bwrap_ok=True, versions=None, gpu=None):
    versions = {"node": "v26.14.0", "go": "go version go1.26.5 linux/amd64", "bwrap": "bubblewrap 0.9.0",
                **(versions or {})}

    def run(command):
        name = Path(command[0]).name
        if name == "bwrap" and "--ro-bind" in command:
            return subprocess.CompletedProcess(command, 0 if bwrap_ok else 1, "",
                                               "" if bwrap_ok else "bwrap: setting up uid map: Permission denied")
        if name == "nvidia-smi":
            return subprocess.CompletedProcess(command, 0 if gpu else 127, gpu or "", "")
        return subprocess.CompletedProcess(command, 0, versions.get(name, ""), "")

    return run


class DoctorTestCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory()
        self.tree = ToolTree(Path(self._temporary.name))
        self.environ = self.tree.environ
        self.server = FakeServer()
        self.run_stub = runner(gpu="NVIDIA GeForce RTX 4060 Ti, 16380\n")

    def tearDown(self):
        self._temporary.cleanup()

    def stand_ins(self, **overrides):
        values = {"environ": self.environ, "which": self.tree.which, "probe": self.tree.probe,
                  "get_json": self.server, "run": self.run_stub, "system": "Linux",
                  "release": "6.6.0", "home": self.tree.home}
        values.update(overrides)
        return values

    def doctor(self, *arguments, **overrides):
        args = doctor.parser().parse_args(list(arguments))
        document = doctor.run_doctor(args, **self.stand_ins(**overrides))
        return document, {check["id"]: check for check in document["checks"]}

    def main(self, *arguments, **overrides):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = doctor.main(list(arguments), **self.stand_ins(**overrides))
            except SystemExit as exit_:
                code = exit_.code
        return code, stdout.getvalue(), stderr.getvalue()

    def write_config(self, document):
        path = self.tree.root / "config.json"
        path.write_text(json.dumps(document))
        self.environ = {**self.environ, "LOCALGAUGE_CONFIG": str(path)}
        return path


class PassingSetupTests(DoctorTestCase):
    def test_a_ready_machine_passes_with_only_the_machine_label_warning(self):
        document, checks = self.doctor()

        self.assertTrue(document["ok"])
        self.assertEqual(
            list(checks),
            ["platform", "bwrap", "node", "go", "python3", "pytest", "pi", "config", "server", "model",
             "context", "slots", "machine"],
        )
        self.assertEqual([c for c, check in checks.items() if check["status"] != "ok"], ["machine"])
        self.assertIn("user namespaces work", checks["bwrap"]["summary"])
        self.assertEqual(checks["model"]["summary"], f"{MODEL} (detected)")
        self.assertEqual(document["settings"]["model"], {"value": MODEL, "source": "detected"})
        self.assertEqual(checks["context"]["summary"], "65536 tokens (from /props)")
        self.assertIn("rtx-4060-ti-16gb", checks["machine"]["summary"])

    def test_doctor_reads_only_models_and_props(self):
        self.doctor()

        self.assertEqual([url for url, _key in self.server.calls],
                         ["http://127.0.0.1:8080/v1/models", "http://127.0.0.1:8080/props"])

    def test_doctor_writes_no_files(self):
        before = sorted(self.tree.root.rglob("*"))

        self.doctor()

        self.assertEqual(sorted(self.tree.root.rglob("*")), before)
        self.assertFalse((self.tree.home / ".config").exists())

    def test_a_machine_label_from_flag_passes(self):
        _document, checks = self.doctor("--machine-id", "rtx-4060-ti-16gb")

        self.assertEqual(checks["machine"]["status"], "ok")
        self.assertEqual(checks["machine"]["summary"], "rtx-4060-ti-16gb (flag)")


class FailureTextTests(DoctorTestCase):
    def assert_fail(self, check, summary_part, fix_part):
        self.assertEqual(check["status"], "fail", check)
        self.assertIn(summary_part, check["summary"])
        self.assertIn(fix_part, check["fix"] or "")

    def test_not_linux(self):
        document, checks = self.doctor(system="Darwin")

        self.assertFalse(document["ok"])
        self.assert_fail(checks["platform"], "Darwin is not Linux", "docs/remote-benchmarking.md")

    def test_user_namespaces_blocked(self):
        _document, checks = self.doctor(run=runner(bwrap_ok=False))

        self.assert_fail(checks["bwrap"], "Permission denied", "Unprivileged user namespaces are blocked")

    def test_the_bwrap_probe_uses_the_task_sandbox_namespace_flags(self):
        commands = []
        stub = runner()

        def run(command):
            commands.append(command)
            return stub(command)

        self.doctor(run=run)

        probe = next(command for command in commands if "--ro-bind" in command)
        for flag in ("--unshare-user", "--uid", "--gid", "--disable-userns"):
            self.assertIn(flag, probe)

    def test_tool_failures_come_from_the_shared_list(self):
        self.tree.tools["go"] = None
        self.tree.missing_packages = {"pytest"}

        _document, checks = self.doctor()

        self.assert_fail(checks["go"], "go executable was not found on PATH", "golang-go")
        self.assert_fail(checks["pytest"], "pytest package pytest was not found", "-m pip install pytest")

    def test_untested_tool_and_pi_versions_warn(self):
        other = Path(self._temporary.name) / "other"
        other.mkdir()
        self.tree = ToolTree(other, pi_version="1.7.0")
        self.environ = self.tree.environ

        document, checks = self.doctor(run=runner(versions={"node": "v24.1.0"}))

        self.assertTrue(document["ok"])
        self.assertEqual(checks["node"]["status"], "warn")
        self.assertIn("24.1.0", checks["node"]["summary"])
        self.assertIn("tested: 22 and 26", checks["node"]["summary"])
        self.assertEqual(checks["pi"]["status"], "warn")
        self.assertIn("Pi 1.8.0", checks["pi"]["summary"])

    def test_no_server_skips_the_server_checks(self):
        self.server.models_answer = URLError("Connection refused")

        document, checks = self.doctor()

        self.assertFalse(document["ok"])
        self.assert_fail(checks["server"], "nothing answered at http://127.0.0.1:8080/v1/models",
                         "This is expected until you start the server")
        self.assertIn("--base-url", checks["server"]["fix"])
        for check_id in ("model", "context", "slots"):
            self.assertEqual(checks[check_id]["status"], "skip")

    def test_a_truncated_answer_is_a_failed_check_not_a_crash(self):
        self.server.models_answer = http.client.IncompleteRead(b"{", 10)

        code, stdout, stderr = self.main("--json")

        self.assertEqual(code, 1)
        self.assertEqual(stderr, "")
        checks = {check["id"]: check for check in json.loads(stdout)["checks"]}
        self.assertEqual(checks["server"]["status"], "fail")

    def test_a_server_that_wants_a_key(self):
        self.server.models_answer = 401

        _document, checks = self.doctor()

        self.assert_fail(checks["server"], "refused the request (HTTP 401)", "pass --api-key-env NAME")

    def test_a_refused_key_names_its_variable(self):
        self.server.models_answer = 403
        self.environ = {**self.environ, "MY_KEY": "wrong"}

        _document, checks = self.doctor("--api-key-env", "MY_KEY")

        self.assert_fail(checks["server"], "HTTP 403", "The key in MY_KEY was refused")

    def test_an_unset_key_variable(self):
        _document, checks = self.doctor("--api-key-env", "MY_KEY")

        self.assert_fail(checks["server"], "MY_KEY is not set", "Export MY_KEY")
        self.assertEqual(self.server.calls, [])

    def test_a_key_is_not_sent_in_plaintext_off_loopback(self):
        self.environ = {**self.environ, "MY_KEY": "secret-value"}

        _document, checks = self.doctor("--api-key-env", "MY_KEY", "--base-url", "http://192.0.2.1:8080/v1")

        self.assert_fail(checks["server"], "HTTPS", "https://")
        self.assertEqual(self.server.calls, [])

    def test_several_models_without_a_choice(self):
        self.server.models_answer = models("a", "b")

        _document, checks = self.doctor()

        self.assert_fail(checks["model"], "lists 2 models (a, b)", "Pass --model ID")

    def test_a_model_flag_the_server_does_not_list(self):
        _document, checks = self.doctor("--model", "other")

        self.assert_fail(checks["model"], f"model other is not on the server (it lists: {MODEL})", "--model")

    def test_a_config_model_the_server_does_not_list_names_the_file(self):
        path = self.write_config({"endpoint": {"model": "stale-model"}})

        _document, checks = self.doctor()

        self.assert_fail(checks["model"], f"model stale-model in {path} is not on the server",
                         f"set endpoint.model in {path}")

    def test_a_server_with_no_model_list_needs_a_model(self):
        self.server.models_answer = 404

        _document, checks = self.doctor()

        self.assertEqual(checks["server"]["status"], "ok")
        self.assert_fail(checks["model"], "no /v1/models list", "Pass --model ID")

    def test_no_context_size(self):
        self.server.props_answer = {"total_slots": 1}

        _document, checks = self.doctor()

        self.assert_fail(checks["context"], "doesn't report its context size", "Pass --context-window N")

    def test_a_context_flag_that_differs_from_the_server_warns(self):
        _document, checks = self.doctor("--context-window", "32768")

        self.assertEqual(checks["context"]["status"], "warn")
        self.assertIn("/props reports 65536", checks["context"]["summary"])

    def test_more_than_one_slot_warns(self):
        self.server.props_answer = {**PROPS, "total_slots": 4}

        document, checks = self.doctor()

        self.assertTrue(document["ok"])
        self.assertEqual(checks["slots"]["status"], "warn")
        self.assertIn("--parallel 1", checks["slots"]["fix"])


class SettingsFileTests(DoctorTestCase):
    def test_a_missing_localgauge_config_file_is_flagged(self):
        missing = self.tree.root / "typo.json"
        self.environ = {**self.environ, "LOCALGAUGE_CONFIG": str(missing)}

        document, checks = self.doctor()

        self.assertFalse(document["ok"])
        self.assertEqual(checks["config"]["status"], "fail")
        self.assertIn(f"LOCALGAUGE_CONFIG names {missing}, which does not exist", checks["config"]["summary"])
        self.assertIn("unset LOCALGAUGE_CONFIG", checks["config"]["fix"])

    def test_no_settings_file_at_the_default_path_is_fine(self):
        environ = {key: value for key, value in self.environ.items() if key != "LOCALGAUGE_CONFIG"}

        _document, checks = self.doctor(environ=environ)

        self.assertEqual(checks["config"]["status"], "ok")
        self.assertIn("(optional)", checks["config"]["summary"])

    def test_a_broken_settings_file_fails_and_doctor_keeps_checking(self):
        path = self.tree.root / "config.json"
        path.write_text("{not json")
        self.environ = {**self.environ, "LOCALGAUGE_CONFIG": str(path)}

        _document, checks = self.doctor()

        self.assertEqual(checks["config"]["status"], "fail")
        self.assertIn("is not valid JSON", checks["config"]["summary"])
        self.assertEqual(checks["model"]["status"], "ok")

    def test_values_from_the_settings_file_are_used_and_attributed(self):
        self.write_config({"endpoint": {"base_url": "http://127.0.0.1:9000/v1", "model": MODEL},
                           "machine_id": "box-1"})

        document, checks = self.doctor()

        self.assertEqual(self.server.calls[0][0], "http://127.0.0.1:9000/v1/models")
        self.assertEqual(document["settings"]["base_url"]["source"], "config")
        self.assertEqual(checks["model"]["summary"], f"{MODEL} (config)")
        self.assertEqual(checks["machine"]["summary"], "box-1 (config)")


class OutputAndExitTests(DoctorTestCase):
    def test_exit_zero_when_nothing_fails(self):
        code, stdout, stderr = self.main()

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertTrue(stdout.startswith("Localgauge doctor\n"))
        self.assertIn("No problems; 1 warning. Save these settings with: ./localgauge doctor --write", stdout)

    def test_exit_one_and_every_fail_prints_its_fix(self):
        self.tree.tools["bwrap"] = None
        self.server.models_answer = URLError("refused")

        code, stdout, _stderr = self.main()

        self.assertEqual(code, 1)
        lines = stdout.splitlines()
        for index, line in enumerate(lines):
            if line.startswith("FAIL"):
                self.assertTrue(lines[index + 1].lstrip().startswith("fix: "), line)
        self.assertIn("2 problems. Fix them and run ./localgauge doctor again.", stdout)

    def test_exit_two_for_usage_errors(self):
        for arguments in (["--no-such-flag"], ["--context-window", "0"], ["--api-key-env", "not a name"],
                          ["--machine-id", "Not Portable"]):
            code, stdout, stderr = self.main(*arguments)
            self.assertEqual(code, 2, arguments)
            self.assertEqual(stdout, "")
            self.assertIn("usage: localgauge doctor", stderr)

    def test_all_of_stdout_is_one_json_document_on_pass_and_fail(self):
        code, stdout, _stderr = self.main("--json")
        document = json.loads(stdout)
        self.assertEqual(code, 0)
        self.assertTrue(document["ok"])
        self.assertEqual(document["schema_version"], 1)

        self.server.models_answer = URLError("refused")
        code, stdout, _stderr = self.main("--json")
        document = json.loads(stdout)
        self.assertEqual(code, 1)
        self.assertFalse(document["ok"])
        failed = [check for check in document["checks"] if check["status"] == "fail"]
        self.assertTrue(failed)
        self.assertTrue(all(check["fix"] for check in failed))
        self.assertEqual(set(document["checks"][0]), {"id", "status", "summary", "fix", "detail"})

    def test_launcher_python_differs_from_configured_python(self):
        _code, stdout, _stderr = self.main("--json")
        document = json.loads(stdout)

        configured = str((self.tree.bin / "python3.14").resolve())
        checks = {check["id"]: check for check in document["checks"]}
        self.assertEqual(checks["python3"]["detail"]["resolved"], configured)
        self.assertNotEqual(document["launcher_python"], configured)
        self.assertEqual(self.tree.probe_calls, [Path(configured)])


class _KeyedServer:
    """A real HTTP server that answers only with the right bearer key."""

    def __init__(self, key):
        self.headers = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.headers.append(self.headers.get("Authorization"))
                if self.headers.get("Authorization") != f"Bearer {key}":
                    self.send_response(401)
                    self.end_headers()
                    return
                body = models(MODEL) if self.path == "/v1/models" else PROPS
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def __enter__(self):
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class AuthenticatedEndpointTests(DoctorTestCase):
    SECRET = "sk-local-test-value-7f3a"

    def test_api_key_env_authenticates_and_the_key_never_appears(self):
        self.environ = {**self.environ, "ENDPOINT_KEY": self.SECRET}
        with _KeyedServer(self.SECRET) as server:
            outputs = []
            for extra in ([], ["--json"]):
                code, stdout, stderr = self.main("--base-url", server.url, "--api-key-env", "ENDPOINT_KEY",
                                                 *extra, get_json=doctor.http_get_json)
                outputs.append((code, stdout, stderr))

        for code, stdout, stderr in outputs:
            self.assertEqual(code, 0, stdout)
            self.assertNotIn(self.SECRET, stdout + stderr)
        self.assertIn(f"{MODEL} (detected)", outputs[0][1])
        self.assertEqual(json.loads(outputs[1][1])["settings"]["api_key_env"],
                         {"value": "ENDPOINT_KEY", "source": "flag"})
        self.assertEqual(set(server.headers), {f"Bearer {self.SECRET}"})

    def test_without_the_key_the_same_server_asks_for_api_key_env(self):
        with _KeyedServer(self.SECRET) as server:
            code, stdout, _stderr = self.main("--base-url", server.url, get_json=doctor.http_get_json)

        self.assertEqual(code, 1)
        self.assertIn("refused the request (HTTP 401)", stdout)
        self.assertIn("pass --api-key-env NAME", stdout)

    def test_the_configured_key_goes_only_to_its_own_origin(self):
        self.environ = {**self.environ, "ENDPOINT_KEY": self.SECRET}
        for configured, sent in (("http://127.0.0.1:8080/v1", self.SECRET), ("http://127.0.0.1:9/v1", None)):
            with self.subTest(configured=configured):
                self.write_config({"endpoint": {"base_url": configured, "api_key_env": "ENDPOINT_KEY"}})
                self.server.calls.clear()

                code, stdout, stderr = self.main("--base-url", "http://127.0.0.1:8080/v1")

                self.assertEqual(code, 0, stdout)
                self.assertEqual({key for _url, key in self.server.calls}, {sent})
                self.assertNotIn(self.SECRET, stdout + stderr)


class LauncherTests(unittest.TestCase):
    def test_launcher_lists_doctor(self):
        completed = subprocess.run([str(Path(__file__).resolve().parents[1] / "localgauge"), "--help"],
                                   capture_output=True, text=True, check=False)

        self.assertIn("doctor", completed.stdout)

    def test_launcher_runs_doctor_help(self):
        completed = subprocess.run([str(Path(__file__).resolve().parents[1] / "localgauge"), "doctor", "--help"],
                                   capture_output=True, text=True, check=False)

        self.assertEqual(completed.returncode, 0)
        self.assertIn("usage: localgauge doctor", completed.stdout)
        self.assertIn("exit status", completed.stdout)


if __name__ == "__main__":
    unittest.main()
