import argparse
import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

from evals import settings
from evals.settings import SettingsError


def _models(*ids):
    return {"object": "list", "data": [{"id": item, "object": "model"} for item in ids]}


def _unreachable(url, **_kwargs):
    raise URLError("connection refused")


class ConfigPathTests(unittest.TestCase):
    def test_override_wins(self):
        path = settings.config_path({"LOCALGAUGE_CONFIG": "/x/y.json", "XDG_CONFIG_HOME": "/xdg", "HOME": "/h"})

        self.assertEqual(path, Path("/x/y.json"))

    def test_xdg_config_home(self):
        path = settings.config_path({"XDG_CONFIG_HOME": "/xdg", "HOME": "/h"})

        self.assertEqual(path, Path("/xdg/localgauge/config.json"))

    def test_relative_xdg_is_ignored(self):
        path = settings.config_path({"XDG_CONFIG_HOME": "relative", "HOME": "/h"})

        self.assertEqual(path, Path("/h/.config/localgauge/config.json"))

    def test_default_under_home(self):
        path = settings.config_path({"HOME": "/h"})

        self.assertEqual(path, Path("/h/.config/localgauge/config.json"))


class LoadConfigTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "config.json"

    def test_missing_file_is_empty(self):
        self.assertEqual(settings.load_config(self.path), {})

    def test_reads_endpoint_and_machine(self):
        self.path.write_text(json.dumps({
            "schema_version": 1,
            "endpoint": {"base_url": "http://h:1/v1", "model": "m", "context_window": 4096, "api_key_env": "MY_KEY"},
            "machine_id": "rtx-4090-24gb",
            "unknown": {"kept": True},
        }))

        config = settings.load_config(self.path)

        self.assertEqual(config["endpoint"]["model"], "m")
        self.assertEqual(config["machine_id"], "rtx-4090-24gb")

    def test_invalid_json_names_the_file(self):
        self.path.write_text("{not json")

        with self.assertRaises(SettingsError) as caught:
            settings.load_config(self.path)

        self.assertIn(str(self.path), str(caught.exception))

    def test_rejects_wrong_types(self):
        cases = [
            [],
            {"schema_version": 2},
            {"endpoint": "http://h/v1"},
            {"endpoint": {"base_url": ""}},
            {"endpoint": {"model": 3}},
            {"endpoint": {"context_window": 0}},
            {"endpoint": {"context_window": True}},
            {"endpoint": {"api_key_env": "has space"}},
            {"machine_id": 7},
        ]
        for document in cases:
            with self.subTest(document=document):
                self.path.write_text(json.dumps(document))
                with self.assertRaises(SettingsError) as caught:
                    settings.load_config(self.path)
                self.assertIn(str(self.path), str(caught.exception))

    def test_nulls_mean_unset(self):
        self.path.write_text(json.dumps({"endpoint": {"model": None, "context_window": None, "api_key_env": None}}))

        resolved = settings.resolve(environ={"LOCALGAUGE_CONFIG": str(self.path)}, get_json=lambda url, **_: _models("only"))

        self.assertEqual(resolved.model, "only")
        self.assertEqual(resolved.sources["model"], "detected")
        self.assertIsNone(resolved.context_window)


class PickTests(unittest.TestCase):
    """The precedence table: flag > env > config > detected > built-in."""

    def test_precedence_table(self):
        rows = [
            ({"flag": "F", "env": "E", "config": "C", "detected": "D", "default": "B"}, ("F", "flag")),
            ({"flag": None, "env": "E", "config": "C", "detected": "D", "default": "B"}, ("E", "env")),
            ({"flag": None, "env": None, "config": "C", "detected": "D", "default": "B"}, ("C", "config")),
            ({"flag": None, "env": None, "config": None, "detected": "D", "default": "B"}, ("D", "detected")),
            ({"flag": None, "env": None, "config": None, "detected": None, "default": "B"}, ("B", "default")),
            ({"flag": None, "env": None, "config": None, "detected": None, "default": None}, (None, "default")),
        ]
        for layers, expected in rows:
            with self.subTest(layers=layers):
                flag = layers.pop("flag")
                self.assertEqual(settings.pick(flag, **layers), expected)

    def test_detection_runs_only_when_needed(self):
        calls = []

        def detect():
            calls.append(1)
            return "D"

        self.assertEqual(settings.pick("F", detected=detect), ("F", "flag"))
        self.assertEqual(settings.pick(None, config="C", detected=detect), ("C", "config"))
        self.assertEqual(calls, [])
        self.assertEqual(settings.pick(None, detected=detect, default="B"), ("D", "detected"))
        self.assertEqual(calls, [1])


class ResolveTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "config.json"
        self.environ = {"LOCALGAUGE_CONFIG": str(self.path), "HOME": self.temporary.name}

    def write(self, document):
        self.path.write_text(json.dumps(document))

    def test_missing_config_and_no_server_matches_todays_defaults(self):
        resolved = settings.resolve(environ=self.environ, get_json=_unreachable)

        self.assertEqual(resolved.base_url, "http://127.0.0.1:8080/v1")
        self.assertEqual(resolved.model, settings.BUILTIN_MODEL)
        self.assertIsNone(resolved.context_window)
        self.assertIsNone(resolved.api_key_env)
        self.assertIsNone(resolved.machine_id)
        self.assertEqual(resolved.sources["base_url"], "default")
        self.assertEqual(resolved.sources["model"], "default")

    def test_flags_beat_config(self):
        self.write({"endpoint": {"base_url": "http://cfg:1/v1", "model": "cfg-model", "context_window": 1000, "api_key_env": "CFG_KEY"}, "machine_id": "cfg-machine"})

        resolved = settings.resolve(
            base_url="http://flag:2/v1", model="flag-model", context_window=2000, api_key_env="FLAG_KEY", machine_id="flag-machine",
            environ={**self.environ, "FLAG_KEY": "k"}, get_json=_unreachable,
        )

        self.assertEqual(
            (resolved.base_url, resolved.model, resolved.context_window, resolved.api_key_env, resolved.machine_id),
            ("http://flag:2/v1", "flag-model", 2000, "FLAG_KEY", "flag-machine"),
        )
        self.assertEqual(set(resolved.sources.values()), {"flag"})

    def test_config_beats_detection(self):
        self.write({"endpoint": {"base_url": "http://cfg:1/v1", "model": "cfg-model", "context_window": 1000}, "machine_id": "cfg-machine"})
        seen = []

        def get_json(url, **_kwargs):
            seen.append(url)
            return _models("served-model")

        resolved = settings.resolve(environ=self.environ, get_json=get_json)

        self.assertEqual(resolved.base_url, "http://cfg:1/v1")
        self.assertEqual(resolved.model, "cfg-model")
        self.assertEqual(resolved.context_window, 1000)
        self.assertEqual(resolved.machine_id, "cfg-machine")
        self.assertEqual(resolved.sources["model"], "config")
        self.assertEqual(seen, [])

    def test_detects_the_single_served_model_at_the_configured_endpoint(self):
        self.write({"endpoint": {"base_url": "http://cfg:1/v1/"}})
        seen = []

        def get_json(url, **_kwargs):
            seen.append(url)
            return _models("ggml-org/Qwen4-35B-A3B-GGUF:IQ3_XXS")

        resolved = settings.resolve(environ=self.environ, get_json=get_json)

        self.assertEqual(resolved.model, "ggml-org/Qwen4-35B-A3B-GGUF:IQ3_XXS")
        self.assertEqual(resolved.sources["model"], "detected")
        self.assertEqual(seen, ["http://cfg:1/v1/models"])

    def test_several_models_name_the_ids_and_the_fix(self):
        with self.assertRaises(SettingsError) as caught:
            settings.resolve(environ=self.environ, get_json=lambda url, **_: _models("a", "b", "c"))

        message = str(caught.exception)
        self.assertIn("3 models", message)
        for item in ("a", "b", "c"):
            self.assertIn(item, message)
        self.assertIn("--model", message)
        self.assertIn(str(self.path), message)

    def test_an_answer_without_a_model_id_stops_with_the_fix(self):
        for document in ({}, {"data": []}, {"data": "x"}, {"data": [{"name": "no-id"}]}, []):
            with self.subTest(document=document):
                with self.assertRaisesRegex(SettingsError, "without a model id; pass --model"):
                    settings.resolve(environ=self.environ, get_json=lambda url, document=document, **_: document)

    def test_a_server_without_a_model_list_keeps_the_built_in_default(self):
        def missing_route(url, **_kwargs):
            raise HTTPError(url, 404, "Not Found", {}, None)

        resolved = settings.resolve(environ=self.environ, get_json=missing_route)

        self.assertEqual(resolved.model, settings.BUILTIN_MODEL)
        self.assertEqual(resolved.sources["model"], "default")

    def test_detection_can_be_turned_off(self):
        resolved = settings.resolve(environ=self.environ, get_json=lambda url, **_: self.fail("detected"), detect=False)

        self.assertEqual(resolved.model, settings.BUILTIN_MODEL)


class ApiKeyTests(unittest.TestCase):
    SECRET = "sk-test-not-a-real-key-0123456789"

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "config.json"
        self.path.write_text(json.dumps({"endpoint": {"api_key_env": "MY_ENDPOINT_KEY"}}))
        self.environ = {"LOCALGAUGE_CONFIG": str(self.path), "MY_ENDPOINT_KEY": self.SECRET}

    def test_config_holds_the_name_and_detection_sends_the_value(self):
        seen = []

        def get_json(url, **kwargs):
            seen.append(kwargs.get("api_key"))
            return _models("a", "b")

        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            with self.assertRaises(SettingsError) as caught:
                settings.resolve(environ=self.environ, get_json=get_json)

        self.assertEqual(seen, [self.SECRET])
        self.assertNotIn(self.SECRET, str(caught.exception))
        self.assertNotIn(self.SECRET, output.getvalue())

    def test_detection_refuses_to_send_the_key_in_plaintext_off_loopback(self):
        self.path.write_text(json.dumps({"endpoint": {"base_url": "http://192.0.2.10:8080/v1", "api_key_env": "MY_ENDPOINT_KEY"}}))

        with self.assertRaisesRegex(ValueError, "HTTPS"):
            settings.resolve(environ=self.environ, get_json=lambda url, **_: self.fail("key sent in plaintext"))

    def test_missing_key_variable_stops_before_detection(self):
        environ = {"LOCALGAUGE_CONFIG": str(self.path)}

        with self.assertRaisesRegex(SettingsError, "MY_ENDPOINT_KEY is not set"):
            settings.resolve(environ=environ, get_json=lambda url, **_: self.fail("detected without the key"))

    def test_key_value_is_never_in_resolved_settings(self):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            resolved = settings.resolve(environ=self.environ, get_json=lambda url, **_: _models("only"))

        self.assertEqual(resolved.api_key_env, "MY_ENDPOINT_KEY")
        self.assertEqual(resolved.sources["api_key_env"], "config")
        self.assertNotIn(self.SECRET, repr(resolved))
        self.assertNotIn(self.SECRET, json.dumps(resolved.as_dict()))
        self.assertNotIn(self.SECRET, output.getvalue())

    def test_resolution_writes_nothing(self):
        before = self.path.read_bytes()
        directory = sorted(Path(self.temporary.name).iterdir())

        settings.resolve(environ=self.environ, get_json=lambda url, **_: _models("only"))

        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(sorted(Path(self.temporary.name).iterdir()), directory)

    def test_missing_config_file_is_not_created(self):
        missing = Path(self.temporary.name) / "nested" / "config.json"

        settings.resolve(environ={"LOCALGAUGE_CONFIG": str(missing)}, get_json=_unreachable)

        self.assertFalse(missing.exists())
        self.assertFalse(missing.parent.exists())


class KeyOriginTests(unittest.TestCase):
    """The configured key goes only to the origin of the endpoint it was configured for."""

    SECRET = "sk-test-not-a-real-key-0123456789"
    CONFIGURED = "http://127.0.0.1:8080/v1"

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "config.json"
        self.write({"endpoint": {"base_url": self.CONFIGURED, "api_key_env": "MY_ENDPOINT_KEY"}})
        self.environ = {"LOCALGAUGE_CONFIG": str(self.path), "MY_ENDPOINT_KEY": self.SECRET, "OTHER_KEY": "sk-other-dummy"}
        self.sent = []

    def write(self, document):
        self.path.write_text(json.dumps(document))

    def get_json(self, url, **kwargs):
        self.sent.append((url, kwargs.get("api_key")))
        return _models("only")

    def test_another_origin_gets_no_key(self):
        for other in (
            "https://127.0.0.1:8080/v1",  # scheme
            "http://localhost:8080/v1",  # host
            "http://127.0.0.1:8081/v1",  # port
        ):
            with self.subTest(base_url=other):
                self.sent.clear()
                resolved = settings.resolve(base_url=other, environ=self.environ, get_json=self.get_json)

                self.assertEqual(self.sent, [(other + "/models", None)])
                self.assertIsNone(resolved.api_key_env)
                self.assertEqual(resolved.model, "only")

    def test_a_key_set_for_the_built_in_endpoint_stays_there(self):
        self.write({"endpoint": {"api_key_env": "MY_ENDPOINT_KEY"}})

        resolved = settings.resolve(base_url="http://127.0.0.1:9000/v1", environ=self.environ, get_json=self.get_json)

        self.assertEqual(self.sent, [("http://127.0.0.1:9000/v1/models", None)])
        self.assertIsNone(resolved.api_key_env)

    def test_the_same_origin_still_gets_the_key(self):
        for same in ("http://127.0.0.1:8080/v1", "http://127.0.0.1:8080/v1/", "HTTP://127.0.0.1:8080/other/v1"):
            with self.subTest(base_url=same):
                self.sent.clear()
                resolved = settings.resolve(base_url=same, environ=self.environ, get_json=self.get_json)

                self.assertEqual([key for _url, key in self.sent], [self.SECRET])
                self.assertEqual(resolved.api_key_env, "MY_ENDPOINT_KEY")

    def test_default_ports_count_as_the_same_origin(self):
        self.write({"endpoint": {"base_url": "https://api.example.test/v1", "api_key_env": "MY_ENDPOINT_KEY"}})

        resolved = settings.resolve(base_url="https://api.example.test:443/v1", environ=self.environ, get_json=self.get_json)

        self.assertEqual([key for _url, key in self.sent], [self.SECRET])
        self.assertEqual(resolved.api_key_env, "MY_ENDPOINT_KEY")

    def test_a_key_given_for_the_other_origin_is_sent(self):
        resolved = settings.resolve(
            base_url="http://127.0.0.1:8081/v1", api_key_env="OTHER_KEY", environ=self.environ, get_json=self.get_json,
        )

        self.assertEqual(self.sent, [("http://127.0.0.1:8081/v1/models", "sk-other-dummy")])
        self.assertEqual(resolved.api_key_env, "OTHER_KEY")
        self.assertEqual(resolved.sources["api_key_env"], "flag")

    def test_the_flag_may_name_the_configured_variable_for_the_other_origin(self):
        settings.resolve(
            base_url="http://127.0.0.1:8081/v1", api_key_env="MY_ENDPOINT_KEY", environ=self.environ, get_json=self.get_json,
        )

        self.assertEqual([key for _url, key in self.sent], [self.SECRET])

    def test_a_refused_detection_says_why_and_names_the_flag(self):
        def refuse(url, **kwargs):
            self.sent.append((url, kwargs.get("api_key")))
            raise HTTPError(url, 401, "Unauthorized", {}, None)

        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output), self.assertRaises(SettingsError) as caught:
            settings.resolve(base_url="http://127.0.0.1:8081/v1", environ=self.environ, get_json=refuse)

        message = str(caught.exception)
        self.assertEqual(self.sent, [("http://127.0.0.1:8081/v1/models", None)])
        self.assertIn("refused", message)
        self.assertIn("HTTP 401", message)
        self.assertIn("MY_ENDPOINT_KEY", message)
        self.assertIn("http://127.0.0.1:8080", message)
        self.assertIn("--api-key-env", message)
        self.assertIn("--model", message)
        self.assertNotIn(self.SECRET, message)
        self.assertNotIn(self.SECRET, output.getvalue())

    def test_apply_leaves_the_run_without_the_configured_key(self):
        args = argparse.Namespace(base_url="http://127.0.0.1:8081/v1", model=None, context_window=None, api_key_env=None, machine_id=None)

        settings.apply(args, environ=self.environ, get_json=self.get_json)

        self.assertIsNone(args.api_key_env)

    def test_the_key_never_appears_in_settings_or_output(self):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            for base_url in (None, "http://127.0.0.1:8081/v1"):
                resolved = settings.resolve(base_url=base_url, environ=self.environ, get_json=self.get_json)
                self.assertNotIn(self.SECRET, repr(resolved))
                self.assertNotIn(self.SECRET, json.dumps(resolved.as_dict()))

        self.assertNotIn(self.SECRET, output.getvalue())


class DirectCallerTests(unittest.TestCase):
    def test_evaluate_and_run_resolve_unset_endpoint_values(self):
        from evals import run_suite, run_task

        for module, call in ((run_task, "evaluate"), (run_suite, "run")):
            with self.subTest(module=module.__name__):
                args = argparse.Namespace(base_url=None, model=None, context_window=None, api_key_env=None, machine_id=None)
                stop = RuntimeError("resolved")
                with mock.patch.object(settings, "apply", side_effect=stop) as apply:
                    with self.assertRaises(RuntimeError):
                        getattr(module, call)(args)
                apply.assert_called_once_with(args)


class ApplyTests(unittest.TestCase):
    def test_fills_only_unset_attributes(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.json"
            path.write_text(json.dumps({"endpoint": {"context_window": 8192}, "machine_id": "cfg-machine"}))
            args = argparse.Namespace(base_url=None, model="flag-model", context_window=None, api_key_env=None, machine_id=None)

            resolved = settings.apply(args, environ={"LOCALGAUGE_CONFIG": str(path)}, get_json=_unreachable)

        self.assertEqual(args.base_url, "http://127.0.0.1:8080/v1")
        self.assertEqual(args.model, "flag-model")
        self.assertEqual(args.context_window, 8192)
        self.assertEqual(args.machine_id, "cfg-machine")
        self.assertEqual(resolved.sources["model"], "flag")


class _SingleModelServer:
    """A stub OpenAI-compatible endpoint that lists one model."""

    def __init__(self, *ids):
        payload = json.dumps(_models(*ids)).encode()
        self.paths = []
        self.authorization = []
        paths = self.paths
        authorization = self.authorization

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                paths.append(self.path)
                authorization.append(self.headers.get("Authorization"))
                if self.path != "/v1/models":
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class CommandDefaultTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.config = Path(self.temporary.name) / "config.json"

    def _environ(self):
        return mock.patch.dict("os.environ", {"LOCALGAUGE_CONFIG": str(self.config)})

    def test_run_task_without_model_uses_the_detected_id(self):
        from evals import run_task

        seen = []
        with _SingleModelServer("vendor/served-model:Q4") as server, self._environ():
            self.config.write_text(json.dumps({"endpoint": {"base_url": server.base_url}}))
            with mock.patch("sys.argv", ["run_task", "--attempts", "1"]), \
                    mock.patch.object(run_task, "evaluate", side_effect=lambda args: seen.append(args) or 0):
                self.assertEqual(run_task.main(), 0)

        self.assertEqual(seen[0].model, "vendor/served-model:Q4")
        self.assertEqual(seen[0].base_url, server.base_url)
        self.assertIn("/v1/models", server.paths)

    def test_run_task_multi_model_server_stops_with_the_fix(self):
        from evals import run_task

        with _SingleModelServer("a", "b") as server, self._environ():
            output = io.StringIO()
            with mock.patch("sys.argv", ["run_task", "--base-url", server.base_url]), \
                    mock.patch.object(run_task, "evaluate", side_effect=AssertionError("ran")), \
                    redirect_stdout(output):
                self.assertEqual(run_task.main(), 2)

        self.assertIn("2 models (a, b)", output.getvalue())
        self.assertIn("--model", output.getvalue())

    def test_run_task_missing_config_behaves_as_today(self):
        from evals import run_task

        seen = []
        with self._environ(), \
                mock.patch("sys.argv", ["run_task", "--base-url", "http://127.0.0.1:9/v1"]), \
                mock.patch.object(run_task, "evaluate", side_effect=lambda args: seen.append(args) or 0), \
                mock.patch("evals.settings.get_json", side_effect=_unreachable):
            self.assertEqual(run_task.main(), 0)

        self.assertEqual(seen[0].model, settings.BUILTIN_MODEL)
        self.assertIsNone(seen[0].context_window)
        self.assertIsNone(seen[0].machine_id)
        self.assertIsNone(seen[0].api_key_env)

    def test_run_suite_takes_endpoint_and_machine_from_config(self):
        from evals import run_suite

        seen = []
        with _SingleModelServer("vendor/served-model:Q4") as server, self._environ():
            self.config.write_text(json.dumps({"endpoint": {"base_url": server.base_url}, "machine_id": "cfg-machine"}))
            with mock.patch("sys.argv", ["run_suite", "evals/tasks/polyglot/go-alphametics"]), \
                    mock.patch.object(run_suite, "run", side_effect=lambda args: seen.append(args) or 0):
                self.assertEqual(run_suite.main(), 0)

        self.assertEqual(seen[0].model, "vendor/served-model:Q4")
        self.assertEqual(seen[0].base_url, server.base_url)
        self.assertEqual(seen[0].machine_id, "cfg-machine")

    def test_run_task_and_run_suite_send_the_configured_key_only_to_its_origin(self):
        from evals import run_suite, run_task

        commands = (
            (run_task, "evaluate", ["run_task", "--attempts", "1"]),
            (run_suite, "run", ["run_suite", "evals/tasks/polyglot/go-alphametics"]),
        )
        secret = "sk-test-not-a-real-key-0123456789"
        for module, entry, argv in commands:
            for same_origin in (True, False):
                with self.subTest(command=argv[0], same_origin=same_origin):
                    seen = []
                    with _SingleModelServer("vendor/served-model:Q4") as server, \
                            mock.patch.dict("os.environ", {"LOCALGAUGE_CONFIG": str(self.config), "MY_ENDPOINT_KEY": secret}):
                        configured = server.base_url if same_origin else "http://127.0.0.1:9/v1"
                        self.config.write_text(json.dumps({"endpoint": {"base_url": configured, "api_key_env": "MY_ENDPOINT_KEY"}}))
                        output = io.StringIO()
                        with mock.patch("sys.argv", [*argv, "--base-url", server.base_url]), \
                                mock.patch.object(module, entry, side_effect=lambda args, seen=seen: seen.append(args) or 0), \
                                redirect_stdout(output), redirect_stderr(output):
                            self.assertEqual(module.main(), 0)

                    self.assertEqual(server.authorization, [f"Bearer {secret}"] if same_origin else [None])
                    self.assertEqual(seen[0].api_key_env, "MY_ENDPOINT_KEY" if same_origin else None)
                    self.assertNotIn(secret, output.getvalue())

    def test_serve_resident_url_comes_from_config(self):
        from evals import serve

        self.config.write_text(json.dumps({"endpoint": {"base_url": "http://cfg:1/v1"}}))
        with self._environ():
            self.assertEqual(serve.parse_serve_args([]).resident_url, "http://cfg:1/v1")
            self.assertEqual(serve.parse_serve_args(["--resident-url", "http://flag:2/v1"]).resident_url, "http://flag:2/v1")

    def test_serve_missing_config_behaves_as_today(self):
        from evals import serve

        with self._environ():
            self.assertEqual(serve.parse_serve_args([]).resident_url, "http://127.0.0.1:8080/v1")


if __name__ == "__main__":
    unittest.main()
