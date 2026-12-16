import hashlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from evals import run_hybrid, run_task
from evals.delegate import DelegationRequest, _git_environment, _safe_diff, _worker_prompt, delegate
from evals.escalation import prepare_escalation
from evals.hosted_executor import (
    PRELOAD, HostedExecutor, HostedWorkerStop, _host_environment, budget_environment, prepare_hosted_executor, run_hosted_text,
    run_hosted_worker, strict_budget,
)
from evals.hosted_privacy import PrivacyRefusal, PrivacyStage, scan_document
from evals.real_tasks import RealTaskManifest
from evals.routes import (
    HOSTED_EXECUTOR_MODEL, HOSTED_EXECUTOR_PROFILE, HOSTED_TEXT_PROFILE, MAX_REQUESTS, ROUTES_DIR,
    load_builtin_route, load_route,
)
from evals.sandbox import SandboxPaths
from evals.schema2 import build_setup
from evals.task import load_fixture_spec
from tests.test_eval_sandbox import SANDBOX_INTEGRATION_MISSING

ROOT = ROUTES_DIR.parents[1]
EXTERNAL_MODEL = "imaginary-lab/moon-marmot-v7"
PUBLIC_ALIAS = "public-example/paper-rocket"
TOKENS = ["fixture-bearer-" + letter * 24 for letter in "ab"]
ZERO_BUDGET = {"requests": 0, "blocked_attempts": 0, "connection_failures": 0, "connection_failure": False,
               "roles": {"executor": 0, "planner": 0, "reviewer": 0}}


def external_entry(**overrides):
    return {"role": "executor", "profile": HOSTED_EXECUTOR_PROFILE, "model": EXTERNAL_MODEL,
            "max_requests": 2, **overrides}


def manifest(mode="plan-implement"):
    value = json.loads((ROUTES_DIR / (mode + ".json")).read_text())
    for role in value["roles"].values():
        role["max_requests"] = 4
    value["roles"]["executor"].update(profile=HOSTED_EXECUTOR_PROFILE, model=HOSTED_EXECUTOR_MODEL,
                                     credential_ref="ref:benchmark")
    return value


class PrivacyCodeTests(unittest.TestCase):
    def test_denylist_reports_physical_line_for_each_stage_without_evidence(self):
        canary = "synthetic-privacy-canary-923641"
        with tempfile.TemporaryDirectory() as directory:
            denylist = Path(directory) / "denylist"
            denylist.write_text(f"# comment\n\n{canary}\n")
            for stage in PrivacyStage:
                with self.subTest(stage=stage), self.assertRaises(PrivacyRefusal) as caught:
                    scan_document({"nested": [canary.upper()]}, denylist, stage=stage)
                error = caught.exception
                self.assertEqual(error.codes, {"stage": stage.value, "rule": 3})
                self.assertEqual(error.diagnostic, f"hosted privacy refusal {stage.value} denylist:3")
                self.assertNotIn(canary, str(error))
            guarded = subprocess.run([sys.executable, "-m", "evals.hosted_privacy", str(denylist)], cwd=ROOT,
                                     input=json.dumps({"type": "input_image", "url": canary}),
                                     capture_output=True, text=True, check=False)
            self.assertEqual((guarded.returncode, guarded.stdout, guarded.stderr),
                             (1, "", "hosted privacy refusal request non_text_context\n"))

    def test_scoped_request_check_refuses_private_model_names_outside_the_model_field(self):
        own, other = "moon-marmot-v7", "cloud-quokka"

        def check(*, rules="Be concise.", model="The model is not named in this run.", user="Task", tool="Run bash"):
            system = f"Help users.\n\n<rules>\n{rules}\n</rules>\n\n<model>\n{model}\n</model>\n\n<cwd>\n/workspace\n</cwd>"
            payload = {"model": own, "stream": True, "tools": [{"type": "function", "name": "bash", "description": tool}],
                       "input": [{"role": "system", "content": system},
                                 {"role": "user", "content": [{"type": "input_text", "text": user}]}]}
            result = subprocess.run([sys.executable, "-m", "evals.hosted_privacy", "--scoped"], cwd=ROOT,
                                    input=json.dumps({"payload": payload, "private_model_names": [own, other]}),
                                    capture_output=True, text=True, check=False)
            return result.returncode, result.stdout, result.stderr

        self.assertEqual(check(), (0, "", ""))
        refused = (1, "", "hosted privacy refusal request aliased_id\n")
        for name in (own, other):
            for field in ("rules", "model", "user", "tool"):
                with self.subTest(name=name, field=field):
                    self.assertEqual(check(**{field: f"Powered by {name.upper()}."}), refused)


class HostedRouteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.route = self.root / "plan-implement.json"
        self.route.write_text(json.dumps(manifest()))
        self.budget = self.root / "budget.json"
        self.budget.write_text(json.dumps(ZERO_BUDGET))

    def test_only_the_explicitly_approved_role_profile_model_and_tools_are_admitted(self):
        for name, key, value in [
            ("executor", "profile", "pi-frontier"), ("executor", "model", "example/unapproved"),
            ("executor", "tool_mode", "none"), ("planner", "profile", HOSTED_EXECUTOR_PROFILE),
            ("executor", "max_requests", 0), ("planner", "max_requests", None),
        ]:
            with self.subTest(name=name, key=key):
                document = manifest()
                if value is None:
                    del document["roles"][name][key]
                else:
                    document["roles"][name][key] = value
                self.route.write_text(json.dumps(document))
                with self.assertRaises(ValueError):
                    load_route(self.route)
        request = dict(repo=ROOT, task="task", allowed_paths=("x",), test_command=("true",), timeout_seconds=2)
        with mock.patch("evals.delegate.prepare_repository") as prepare:
            for profile, model in [("pi-frontier", HOSTED_EXECUTOR_MODEL), ("pi-other", HOSTED_EXECUTOR_MODEL),
                                   (HOSTED_EXECUTOR_PROFILE, "example/unapproved"), (HOSTED_EXECUTOR_PROFILE, HOSTED_EXECUTOR_MODEL)]:
                result = delegate(DelegationRequest(**request, profile=profile, model=model))
                self.assertEqual(result["status"], "error")
            prepare.assert_not_called()

    def test_schema_and_loader_share_request_cap_bounds(self):
        schema = json.loads((ROOT / "schemas/route.schema.json").read_text())
        cap_schema = schema["$defs"]["request_cap"]
        self.assertEqual((cap_schema["type"], cap_schema["minimum"], cap_schema["maximum"]), ("integer", 1, MAX_REQUESTS))
        for rule in (schema["properties"]["hosted_request_budget"],
                     schema["$defs"]["frontier_role"]["properties"]["max_requests"],
                     schema["$defs"]["hosted_text_role"]["properties"]["max_requests"],
                     schema["$defs"]["hosted_executor_role"]["properties"]["max_requests"]):
            self.assertEqual(rule["$ref"], "#/$defs/request_cap")
        for literal, accepted in (("1", 1), (str(MAX_REQUESTS), MAX_REQUESTS), ("0", None),
                                  (str(MAX_REQUESTS + 1), None), ("1.0", 1), ("1e1", 10),
                                  ("1.00000000000000001", None), ("true", None)):
            for role in (None, "planner", "executor"):
                with self.subTest(role=role, literal=literal):
                    data = manifest()
                    field = "max_requests" if role else "hosted_request_budget"
                    (data["roles"][role] if role else data)[field] = "request-cap-test-value"
                    self.route.write_text(json.dumps(data).replace('"request-cap-test-value"', literal))
                    if accepted is None:
                        with self.assertRaisesRegex(ValueError, field):
                            load_route(self.route)
                    else:
                        route = load_route(self.route)
                        cap = getattr(route.roles[role] if role else route, field)
                        self.assertIs(type(cap), int)
                        self.assertEqual(cap, accepted)

    def test_schema_and_loader_agree_on_labels_without_echoing_rejected_values(self):
        schema = json.loads((ROOT / "schemas/route.schema.json").read_text())
        pattern = schema["$defs"]["hosted_executor_role"]["properties"]["credential_ref"]["pattern"]
        example = load_route(ROOT / "examples/hosted-executor/plan-implement.json")
        self.assertEqual(example.roles["executor"].model, HOSTED_EXECUTOR_MODEL)
        self.assertEqual(load_route(self.route).roles["executor"].credential_ref, "ref:benchmark")
        self.assertIsNotNone(re.search(pattern, "ref:benchmark"))
        for value in ("https://bad.example/secret", "ref:https://bad.example", "ref:../secret", "ref:foo.bar",
                      "ref:sk-example", "ref:token-dummy", "ref:ghp-example", "ref:password42", "ref:benchmark\n"):
            with self.subTest(value=value):
                data = manifest()
                data["roles"]["executor"]["credential_ref"] = value
                self.route.write_text(json.dumps(data))
                self.assertIsNone(re.search(pattern, value))
                with self.assertRaisesRegex(ValueError, "short ref: label") as raised:
                    load_route(self.route)
                self.assertNotIn(value, str(raised.exception))

    def run_timeout_with_record_check(self, refuses):
        refusal = PrivacyRefusal(PrivacyStage.SAVED_RECORD, 1)
        checked_stream = []

        def check_record(record, *, writer_timestamps):
            for row in record["tasks"]:
                if row.get("hosted"):  # Preflight rows have no hosted phase evidence.
                    checked_stream.append("stream" in row["stop"])
                    if refuses(row):
                        raise refusal

        binding = mock.Mock(record_model=HOSTED_EXECUTOR_MODEL, check_record=check_record)
        stream = {"request_ordinal": 1, "reason": "deadline", "elapsed_ms": 2000, "fetch_elapsed_ms": 20,
                  "body_elapsed_ms": None, "terminal_seen": False, "family": None, "match_source": None}
        phase = run_hybrid.HostedPhase("plan", "", {}, 2.0, 1, "planner timed out", "timeout", stream)
        output = self.root / "records"
        args = run_hybrid.parser().parse_args([
            "--route", str(self.route), "--task", "go-octal", "--cache-dir", str(self.root),
            "--scratch-dir", str(self.root), "--budget-file", str(self.budget), "--output-dir", str(output),
        ])
        with mock.patch.object(run_hybrid, "prepare_route_bindings", return_value={"executor": binding}), \
             mock.patch.object(run_hybrid, "_run_tool_free", return_value=phase), \
             mock.patch.object(run_hybrid, "_local_delegate") as execute, \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(run_hybrid.run(args), 2)
        execute.assert_not_called()
        self.assertEqual(checked_stream[:2], [True, False])
        path, = output.glob("*.json")
        return json.loads(path.read_text()), stderr.getvalue()

    def test_timeout_save_drops_only_refused_stream_diagnostics(self):
        record, stderr = self.run_timeout_with_record_check(lambda row: "stream" in row["stop"])
        row, = record["tasks"]
        self.assertEqual(record["aborted"], "planner timed out")
        self.assertEqual(row["task"], "go-octal")
        self.assertEqual(row["stop"], {"kind": "timeout", "role": "planner", "stage": "plan",
                                       "connection_failure_latched": False})
        self.assertEqual(row["stages"]["plan"]["wall_seconds"], 2.0)
        self.assertEqual(row["hosted"]["requests_used"], 1)
        self.assertNotIn("privacy_refusal", row)
        self.assertEqual(stderr, "")

    def test_timeout_save_still_refuses_other_evidence_after_stream_retry(self):
        record, stderr = self.run_timeout_with_record_check(lambda row: row["hosted"]["wall_seconds"] == 2.0)
        row, = record["tasks"]
        self.assertEqual(record["aborted"], "hosted evidence refused by privacy check")
        self.assertEqual(row["task"], "task-1")
        self.assertEqual(row["privacy_refusal"], {"stage": "saved_record", "rule": 1})
        self.assertNotIn("hosted", row)
        self.assertNotIn("stages", row)
        self.assertIn("hosted privacy refusal saved_record denylist:1", stderr)

    def test_preflight_stops_before_task_preparation_and_scrubs_errors(self):
        args = run_hybrid.parser().parse_args([
            "--route", str(self.route), "--cache-dir", str(self.root), "--scratch-dir", str(self.root),
            "--output-dir", str(self.root / "out"), "--budget-file", str(self.budget),
        ])
        resolver = self.root / "resolver"
        with mock.patch.dict(os.environ), mock.patch.object(run_hybrid, "_prepare_task") as prepare:
            os.environ.pop("LOCALGAUGE_HOSTED_RESOLVER", None)
            with self.assertRaisesRegex(ValueError, "LOCALGAUGE_HOSTED_RESOLVER is required"):
                run_hybrid.run(args)
            self.budget.write_text('{"requests":0}')
            with self.assertRaisesRegex(ValueError, "ledger is missing or invalid"):
                run_hybrid.run(args)
            self.budget.write_text(json.dumps(ZERO_BUDGET))
            future = int(time.time()) + 300
            http = {"endpoint": "http://private.invalid/responses", "token": TOKENS[0], "expires_at": future}
            expired = {**http, "endpoint": "https://private.invalid/responses", "expires_at": 9}
            for output in (json.dumps(http), json.dumps(expired), 'x' * 4200, 'not json'):
                resolver.write_text(f"#!{sys.executable}\nimport sys\nprint({output!r})\nprint('private-stderr', file=sys.stderr)\n")
                resolver.chmod(0o700)
                os.environ["LOCALGAUGE_HOSTED_RESOLVER"] = str(resolver)
                with self.assertRaisesRegex(ValueError, "no valid binding") as error:
                    run_hybrid.run(args)
                for private in (str(resolver), "private.", TOKENS[0], "private-stderr", "ref:benchmark"):
                    self.assertNotIn(private, str(error.exception))
            prepare.assert_not_called()
        self.assertFalse((self.root / "out").exists())

    def test_external_approval_fails_before_preparation_or_resolution_without_echoing_contents(self):
        document = manifest()
        document["roles"]["executor"]["model"] = EXTERNAL_MODEL
        self.route.write_text(json.dumps(document))
        path = self.root / "approved.json"
        no_cap = external_entry()
        del no_cap["max_requests"]
        cases = [
            None, b'{"fictional-private-value":oops}', b'\xff',
            json.dumps([external_entry(), external_entry()]).encode(),
            *[json.dumps([entry]).encode() for entry in (
                no_cap, external_entry(max_requests=0), external_entry(max_requests=True),
                external_entry(max_requests=2**53), external_entry(role="planner"), external_entry(profile="pi-local"),
                external_entry(model=HOSTED_EXECUTOR_MODEL), external_entry(model="https://example.invalid/responses"),
                external_entry(public_alias=EXTERNAL_MODEL), external_entry(hosted_request_budget=500),
            )],
        ]
        with mock.patch.dict(os.environ, {"LOCALGAUGE_APPROVED_TARGETS": str(path)}), \
             mock.patch.object(run_hybrid, "_prepare_task") as prepare, \
             mock.patch.object(run_hybrid, "prepare_hosted_executor") as resolver:
            for case in cases:
                with self.subTest(case=case):
                    if case is not None:
                        path.write_bytes(case)
                    with self.assertRaisesRegex(ValueError, "LOCALGAUGE_APPROVED_TARGETS") as error:
                        run_hybrid.run(self.run_args())
                    for private in (str(path), EXTERNAL_MODEL, "fictional-private-value"):
                        self.assertNotIn(private, str(error.exception))
            def unreadable(file):
                if file == path:
                    raise PermissionError("fictional-private-value")
                with file.open("rb") as stream:
                    return stream.read()

            with mock.patch.object(Path, "read_bytes", autospec=True, side_effect=unreadable):
                with self.assertRaisesRegex(ValueError, "LOCALGAUGE_APPROVED_TARGETS") as error:
                    run_hybrid.run(self.run_args())
                self.assertNotIn("fictional-private-value", str(error.exception))
            path.unlink()
            path.symlink_to(ROUTES_DIR / "implement.json")
            with self.assertRaisesRegex(ValueError, "outside the checkout"):
                run_hybrid.run(self.run_args())
            del os.environ["LOCALGAUGE_APPROVED_TARGETS"]
            with self.assertRaisesRegex(ValueError, r"roles\.executor\.model"):
                run_hybrid.run(self.run_args())
        prepare.assert_not_called()
        resolver.assert_not_called()

    def test_list_applies_only_to_the_hosted_executor_and_cannot_skip_manifest_caps(self):
        path = self.root / "approvals.json"
        with mock.patch.dict(os.environ, {"LOCALGAUGE_APPROVED_TARGETS": str(path)}):
            local = load_route(ROUTES_DIR / "plan-implement.json")
            self.assertIsNone(local.external_approval)
            self.assertEqual(local.roles["executor"].profile, "pi-local")
            self.assertEqual(local.roles["planner"].profile, "pi-frontier")
            with self.assertRaisesRegex(ValueError, "LOCALGAUGE_APPROVED_TARGETS"):
                load_route(ROUTES_DIR / "implement.json")
            path.write_text(json.dumps([external_entry()]))
            builtin = load_route(ROUTES_DIR / "implement.json")
            self.assertEqual(builtin.roles["executor"].model, HOSTED_EXECUTOR_MODEL)
            self.assertIsNone(builtin.external_approval)
            document = manifest()
            document["roles"]["executor"]["model"] = "imaginary-lab/unlisted-model"
            self.route.write_text(json.dumps(document))
            with self.assertRaisesRegex(ValueError, r"roles\.executor\.model"):
                load_route(self.route)
            document["roles"]["executor"]["model"] = EXTERNAL_MODEL
            for name in ("executor", "planner"):
                missing = json.loads(json.dumps(document))
                del missing["roles"][name]["max_requests"]
                self.route.write_text(json.dumps(missing))
                with self.assertRaisesRegex(ValueError, "max_requests"):
                    load_route(self.route)

    def test_host_environment_passes_only_the_pi_release_override(self):
        release = str(self.root / "custom-pi-release")
        with mock.patch.dict(os.environ, {
            "HOME": str(self.root), "PI_EVAL_PI_RELEASE": release, "PI_CODING_AGENT_DIR": "ambient-agent",
            "PI_FRONTIER_STATE_DIR": "ambient-state", "PI_BENCH_TOKEN_FD": "99", "OPENAI_API_KEY": "fixture-only",
            "NODE_OPTIONS": "--trace-warnings", "HTTPS_PROXY": "https://proxy.invalid",
        }, clear=True):
            self.assertEqual(_host_environment(), {"HOME": str(self.root), "PI_EVAL_PI_RELEASE": release})

    def test_endpoint_class_independently_changes_setup_identity(self):
        kwargs = dict(model="example/model", quant=None, context=None, profile="example", sampling={}, launch={},
                      route={"id": "plan-implement", "sha256": "0" * 64})
        local = build_setup(**kwargs, roles={"executor": {"model": "example/model", "endpoint_class": "local"}})
        hosted = build_setup(**kwargs, roles={"executor": {"model": "example/model", "endpoint_class": "hosted"}})
        self.assertNotEqual(local["id"], hosted["id"])
        self.assertEqual(local["route"], hosted["route"])

    @unittest.skipUnless(shutil.which("bash"), "Bash is required")
    def test_both_wrappers_resolve_the_same_sandbox_tools_module(self):
        launcher = self.root / "pi"
        launcher.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        launcher.chmod(0o700)
        env = {**os.environ, **budget_environment(self.budget, 10, "executor", 4),
               "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
               "PI_FRONTIER_STATE_DIR": str(self.root / "sandbox"), "PI_HOSTED_AGENT_DIR": str(self.root / "agent"),
               "PI_BENCH_TOKEN_FD": "3"}
        paths = []
        for profile in ("pi-frontier", HOSTED_EXECUTOR_PROFILE):
            argv = subprocess.check_output([ROOT / "profiles" / profile / profile, "task"], env=env, text=True).splitlines()
            paths.append(Path(argv[argv.index("--extension") + 1]))
        self.assertTrue(paths[0].samefile(paths[1]))
        self.assertTrue(paths[0].samefile(ROOT / "profiles/pi-frontier/sandbox-tools.ts"))

    @unittest.skipUnless(shutil.which("node"), "Node is required")
    def test_frontier_reserves_requests_even_with_inherited_hosted_flag(self):
        launcher = self.root / "pi"
        launcher.write_text('''#!/bin/sh
exec node -e '
let sent = 0;
globalThis.fetch = async () => { sent++; return new Response(); };
const request = () => fetch("https://provider.invalid/responses", { method: "POST" });
(async () => {
  await request();
  await request().then(() => { throw new Error("budget bypassed"); }, (error) => {
    if (!error.message.includes("budget exhausted")) throw error;
  });
  if (sent !== 1) throw new Error("unexpected egress count");
})();'
''')
        launcher.chmod(0o700)
        for flag in ("0", "1"):
            with self.subTest(flag=flag):
                self.budget.write_text(json.dumps(ZERO_BUDGET))
                subprocess.run([ROOT / "profiles/pi-frontier/pi-frontier", "task"], check=True, timeout=10, env={
                    **os.environ, **budget_environment(self.budget, 1, "planner", 4),
                    "LOCALGAUGE_HOSTED_TRANSPORT": flag, "NODE_OPTIONS": "",
                    "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
                    "PI_FRONTIER_STATE_DIR": str(self.root / "sandbox"),
                })
                state = strict_budget(self.budget, "planner")
                self.assertEqual((state["requests"], state["blocked_attempts"]), (1, 1))

    def hosted_fixture(self, denylist=None):
        return HostedExecutor(self.budget, 10, 4, denylist, {
            "binding": {"token": TOKENS[0], "endpoint": "https://fixture.invalid/responses"},
            "credential_ref": "ref:benchmark", "resolver": str(self.root / "resolver"), "model": HOSTED_EXECUTOR_MODEL,
        }, {})

    def test_binding_handoff_has_its_own_limit_before_launch(self):
        hosted = self.hosted_fixture()
        hosted.config["binding"]["token"] = "x" * 4000
        self.assertLess(len(json.dumps(hosted.config["binding"])), 4096)
        attempt = self.root / "attempt"
        attempt.mkdir()
        with mock.patch("evals.hosted_executor._popen_with_proxy_token") as spawn, \
             self.assertRaisesRegex(ValueError, "hosted binding handoff exceeds size limit"):
            run_hosted_worker(attempt, "Task", hosted=hosted, timeout_seconds=10, max_tokens=256)
        spawn.assert_not_called()
        self.assertEqual(strict_budget(self.budget, "executor"), ZERO_BUDGET)

    def test_worker_rejects_settled_run_after_reservation_failure(self):
        self.assert_settled_worker_cleanup("hosted budget reservation failed", error="hosted budget reservation failed")

    def test_worker_kills_group_even_after_pi_exits(self):
        self.assert_settled_worker_cleanup("hosted Responses request completed")

    def test_worker_rejects_a_reservation_without_terminal_ack(self):
        self.assert_settled_worker_cleanup("", error="did not complete a Responses request")

    def test_worker_deadline_keeps_completed_usage_and_active_reservation(self):
        attempt = self.root / "attempt"
        attempt.mkdir()
        process = mock.Mock(pid=123456)
        self.budget.write_text(json.dumps(ZERO_BUDGET))

        def start(*args, **kwargs):
            self.budget.write_text(json.dumps({
                **ZERO_BUDGET, "requests": 2, "roles": {**ZERO_BUDGET["roles"], "executor": 2},
            }))
            return process

        process.communicate.side_effect = [subprocess.TimeoutExpired("fixture", 1),
                                           ("", "hosted Responses usage [0,null,null,0]\n")]
        with mock.patch("evals.hosted_executor._popen_with_proxy_token", side_effect=start), \
             mock.patch("evals.hosted_executor.os.killpg"), \
             mock.patch("evals.hosted_executor.time.monotonic", side_effect=[0.0, 0.0, 1.0]), \
             self.assertRaisesRegex(RuntimeError, "deadline elapsed") as failure:
            run_hosted_worker(attempt, "Task", hosted=self.hosted_fixture(), timeout_seconds=1, max_tokens=256)
        error = failure.exception
        self.assertEqual((error.kind, error.wall_seconds), ("timeout", 1.0))
        self.assertEqual((error.tokens["requests"], error.tokens["input_tokens"], error.tokens["output_tokens"]),
                         (2, 0, None))
        self.assertTrue(error.tokens["usage_partial"])

    def assert_settled_worker_cleanup(self, diagnostic, *, error=None):
        attempt = self.root / "attempt"
        attempt.mkdir()
        process = mock.Mock(pid=123456, returncode=0)
        process.poll.return_value = 0

        def communicate(*, input, timeout):
            self.assertEqual(input, "Task:\nPrivate fixture prompt")
            self.budget.write_text(json.dumps({
                **ZERO_BUDGET, "requests": 1, "roles": {**ZERO_BUDGET["roles"], "executor": 1},
            }))
            return '{"type":"agent_settled","aborted":false}\n', diagnostic + "\n"

        process.communicate.side_effect = communicate
        with mock.patch("evals.hosted_executor._popen_with_proxy_token", return_value=process) as spawn, \
             mock.patch("evals.hosted_executor.os.killpg") as kill:
            def run_worker():
                return run_hosted_worker(attempt, "Private fixture prompt", hosted=self.hosted_fixture(),
                                         timeout_seconds=10, max_tokens=256)

            if error:
                with self.assertRaisesRegex(RuntimeError, error):
                    run_worker()
            else:
                self.assertTrue(run_worker()["agent_settled"])
                kill.assert_called_once_with(process.pid, signal.SIGKILL)
            self.assertNotIn("Private fixture prompt", " ".join(spawn.call_args.args[1](3)))
            self.assertNotIn("Private fixture prompt", spawn.call_args.args[0])
            self.assertEqual(spawn.call_args.kwargs["stdin"], subprocess.PIPE)
        process.communicate.assert_called_once()

    def run_args(self, *, denylist=None):
        args = run_hybrid.parser().parse_args([
            "--route", str(self.route), "--task", "go-octal", "--cache-dir", str(self.root),
            "--scratch-dir", str(self.root), "--budget-file", str(self.budget),
            "--output-dir", str(self.root / "out"),
        ])
        args.denylist = denylist
        return args

    def read_record(self):
        path, = (self.root / "out").glob("*.json")
        return json.loads(path.read_text())

    def test_markers_match_decoded_keys_and_values(self):
        hosted = self.hosted_fixture()
        marker = 'resolver"with\\escape\tand\ncontrols'
        hosted.config["resolver"] = marker
        for document in ({"key": [marker]}, {marker: "value"}):
            with self.subTest(document=document):
                decoded = json.loads(json.dumps(document))
                with self.assertRaisesRegex(PrivacyRefusal, "private binding data refused"):
                    hosted.check_output(decoded)

    def test_delegate_refuses_both_binary_patch_encodings_before_verifying(self):
        repo = self.root / "repo"
        repo.mkdir()
        # A caller's Git config must not affect how the fixture is created.
        ambient = self.root / "git-config"
        ambient.write_text("[core]\n\tbare = true\n")
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(ambient), "GIT_WORK_TREE": str(self.root / "wrong")}):
            env = _git_environment()
            subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
            (repo / "README").write_text("fixture\n")
            subprocess.run(["git", "add", "README"], cwd=repo, env=env, check=True)
            subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                            "commit", "--no-gpg-sign", "-qm", "baseline"], cwd=repo, env=env, check=True)
        request = DelegationRequest(repo=repo, task="task", allowed_paths=("sample",), test_command=("true",),
                                    profile=HOSTED_EXECUTOR_PROFILE, model=HOSTED_EXECUTOR_MODEL,
                                    timeout_seconds=2, scratch_dir=self.root)
        for content, expected in ((b"\x00binary\n", "GIT binary patch"),
                                  (b"\xfftext\n", "localgauge-diff-base64-v1:")):
            with self.subTest(encoding=expected):
                def worker(attempt, *args, **kwargs):
                    (attempt / "sample").write_bytes(content)
                    return {}

                def render(*args):
                    patch = _safe_diff(*args)
                    self.assertIn(expected, patch)
                    return patch

                with mock.patch("evals.delegate.run_hosted_worker", side_effect=worker), \
                     mock.patch("evals.delegate._safe_diff", side_effect=render), \
                     mock.patch("evals.delegate._independent_tests") as verify:
                    with self.assertRaisesRegex(PrivacyRefusal, "binary diff refused"):
                        delegate(request, hosted_executor=self.hosted_fixture())
                verify.assert_not_called()

    def test_delegate_scans_error_records_and_propagates_privacy_refusals(self):
        from dataclasses import replace

        request = DelegationRequest(repo=self.root, task="task", allowed_paths=("sample",), test_command=("true",),
                                    profile=HOSTED_EXECUTOR_PROFILE, model=HOSTED_EXECUTOR_MODEL,
                                    timeout_seconds=2, scratch_dir=self.root)
        hosted = self.hosted_fixture()
        for stage in ("_validate_request", "prepare_repository"):
            with self.subTest(stage=stage), mock.patch(f"evals.delegate.{stage}", side_effect=ValueError(TOKENS[0])):
                with self.assertRaisesRegex(PrivacyRefusal, "private binding data refused"):
                    delegate(request, hosted_executor=hosted)
        with mock.patch.object(HostedExecutor, "check_record", autospec=True) as scan:
            delegate(replace(request, task=""), hosted_executor=hosted)
            delegate(replace(request, profile="unsupported"), hosted_executor=hosted)
            self.assertEqual(scan.call_count, 2)

    def test_correction_privacy_refusal_in_baseline_context_keeps_request_accounting(self):
        self.route = self.root / "implement-review-fix.json"
        self.route.write_text(json.dumps(manifest("implement-review-fix")))
        denylist = self.root / "denylist"
        phrase = "func ParseOctal"
        denylist.write_text(phrase + "\n")
        original_delegate = run_hybrid._local_delegate

        def local(task, **kwargs):
            if kwargs["source_root"] != task.root:
                return original_delegate(task, **kwargs)
            return {"scope": {"within_allowed_paths": True}, "diff": "fixture deletion"}

        def replay(baseline, _patch, destination):
            shutil.copytree(baseline, destination)
            (destination / "octal.go").unlink()

        def review(**kwargs):
            self.budget.write_text(json.dumps({
                **ZERO_BUDGET, "requests": 2, "roles": {**ZERO_BUDGET["roles"], "executor": 1, "reviewer": 1},
            }))
            findings = {"schema_version": 1, "findings": [{
                "path": "octal.go", "line": 1, "why": "missing", "suggested_fix": "restore the source",
            }]}
            return run_hybrid.HostedPhase("review", json.dumps(findings), {}, 0.0, 1, None)

        with mock.patch.object(run_hybrid, "prepare_hosted_executor", return_value=self.hosted_fixture(denylist)), \
             mock.patch.object(run_hybrid, "_local_delegate", side_effect=local) as phases, \
             mock.patch.object(run_hybrid, "replay_submission", side_effect=replay), \
             mock.patch.object(run_hybrid, "_verify", return_value={"pass": False}), \
             mock.patch.object(run_hybrid, "_commit_submission"), \
             mock.patch.object(run_hybrid, "_run_hosted_phase", side_effect=review), \
             mock.patch.object(run_hybrid, "delegate") as delegate_mock, mock.patch("builtins.print"):
            self.assertEqual(run_hybrid.run(self.run_args(denylist=denylist)), 2)
        self.assertEqual(phases.call_count, 2)
        delegate_mock.assert_not_called()
        record = self.read_record()
        self.assertNotIn(phrase, json.dumps(record))
        self.assertEqual(record["tasks"], [{"mode": "B", "task": "task-1", "pass": False, "aborted": record["aborted"],
                                            "privacy_refusal": {"stage": "request", "rule": 1}}])
        self.assertEqual(record["aborted"], "hosted evidence refused by privacy check")
        self.assertEqual(record["hosted_requests_used"], 2)
        self.assertFalse(record["connection_failure_latched"])

    def test_reviewer_evidence_and_output_are_scanned_before_json_escapes_hide_markers(self):
        self.route = self.root / "implement-review-fix.json"
        self.route.write_text(json.dumps(manifest("implement-review-fix")))
        hosted = self.hosted_fixture()
        marker = 'private"resolver\\example'
        hosted.config["resolver"] = marker
        for stage in ("evidence", "findings"):
            with self.subTest(stage=stage):
                findings = json.dumps({"schema_version": 1, "findings": [{
                    "path": "octal.go", "why": marker, "line": 1, "suggested_fix": "fixture change",
                }]})
                verification = {"pass": False, "test": {"stdout": marker if stage == "evidence" else "clean"}}
                initial = {"scope": {"within_allowed_paths": True}, "diff": ""}
                with mock.patch.object(run_hybrid, "prepare_hosted_executor", return_value=hosted), \
                     mock.patch.object(run_hybrid, "_local_delegate", return_value=initial) as local, \
                     mock.patch.object(run_hybrid, "replay_submission"), \
                     mock.patch.object(run_hybrid, "_verify", return_value=verification), \
                     mock.patch.object(run_hybrid, "_run_hosted_phase", return_value=run_hybrid.HostedPhase(
                         "review", findings, {}, 0.0, 1, None,
                     )) as review, mock.patch("builtins.print"):
                    self.assertEqual(run_hybrid.run(self.run_args()), 2)
                local.assert_called_once()
                self.assertEqual(review.call_count, int(stage == "findings"))
                record = self.read_record()
                self.assertEqual(record["aborted"], "hosted evidence refused by privacy check")
                self.assertNotIn("verification", record["tasks"][0])
                (path,) = (self.root / "out").glob("*.json")
                path.unlink()

    def test_opaque_verification_diff_is_not_saved(self):
        row = {"mode": "A", "pass": True, "verification": {"portable_diff": "localgauge-diff-base64-v1:YWJj"}}
        with mock.patch.object(run_hybrid, "prepare_hosted_executor", return_value=self.hosted_fixture()), \
             mock.patch.object(run_hybrid, "_run_mode_a", return_value=row), mock.patch("builtins.print"):
            self.assertEqual(run_hybrid.run(self.run_args()), 2)
        record = self.read_record()
        self.assertFalse(record["tasks"][0]["pass"])
        self.assertNotIn("verification", record["tasks"][0])

    def test_denied_task_name_saves_sanitized_failure_and_final_request_count(self):
        denylist = self.root / "denylist"
        denylist.write_text("go-octal\n")

        def mode(*args, **kwargs):
            self.budget.write_text(json.dumps({
                **ZERO_BUDGET, "requests": 1, "roles": {**ZERO_BUDGET["roles"], "planner": 1},
            }))
            return {"mode": "A", "pass": True}

        with mock.patch.object(run_hybrid, "prepare_hosted_executor", return_value=self.hosted_fixture(denylist)), \
             mock.patch.object(run_hybrid, "_run_mode_a", side_effect=mode), mock.patch("builtins.print"):
            self.assertEqual(run_hybrid.run(self.run_args(denylist=denylist)), 2)
        record = self.read_record()
        self.assertNotIn("go-octal", json.dumps(record))
        self.assertEqual(record["aborted"], "hosted evidence refused by privacy check")
        self.assertEqual(record["tasks"], [{"task": "task-1", "mode": "A", "pass": False, "aborted": record["aborted"],
                                            "privacy_refusal": {"stage": "saved_record", "rule": 1}}])
        self.assertIsNotNone(record["finished_at"])
        self.assertEqual((record["hosted_requests_before"], record["hosted_requests_after"], record["hosted_requests_used"]),
                         (0, 1, 1))

    def test_adapted_record_refusal_replaces_unsaved_row(self):
        original_adapt = run_hybrid.adapt_result

        def adapt(*args, **kwargs):
            record = original_adapt(*args, **kwargs)
            if record["tasks"][-1]["pass"]:
                record["derived_evidence"] = TOKENS[0]
            return record

        with mock.patch.object(run_hybrid, "prepare_hosted_executor", return_value=self.hosted_fixture()), \
             mock.patch.object(run_hybrid, "_run_mode_a", return_value={"mode": "A", "pass": True}), \
             mock.patch.object(run_hybrid, "adapt_result", side_effect=adapt), mock.patch("builtins.print"):
            self.assertEqual(run_hybrid.run(self.run_args()), 2)
        record = self.read_record()
        self.assertNotIn(TOKENS[0], json.dumps(record))
        row, = record["tasks"]
        self.assertFalse(row["pass"])
        self.assertEqual(record["aborted"], "hosted evidence refused by privacy check")
        self.assertEqual(record["hosted_requests_used"], 0)

    def test_capped_final_accounting_does_not_publish_missing_or_reset_ledger(self):
        for kind, reason in (("missing", "ledger is missing or invalid"), ("reset", "count went backwards")):
            with self.subTest(kind=kind):
                self.budget.write_text(json.dumps({**ZERO_BUDGET, "requests": 1}))

                def mode(*args, **kwargs):
                    if kind == "missing":
                        self.budget.unlink()
                    else:
                        self.budget.write_text(json.dumps(ZERO_BUDGET))
                    return {"mode": "A", "pass": True}

                with mock.patch.object(run_hybrid, "prepare_hosted_executor", return_value=self.hosted_fixture()), \
                     mock.patch.object(run_hybrid, "_run_mode_a", side_effect=mode):
                    with self.assertRaisesRegex(ValueError, reason):
                        run_hybrid.run(self.run_args())
                record = self.read_record()
                self.assertNotIn("hosted_requests_after", record)
                self.assertNotIn("hosted_requests_used", record)
                (path,) = (self.root / "out").glob("*.json")
                path.unlink()

    def test_privacy_rejection_saves_failure_and_accounts_for_planner_request(self):
        denylist = self.root / "denylist"
        phrase = "blocked fixture evidence"
        denylist.write_text(phrase + "\n")
        args = run_hybrid.parser().parse_args([
            "--route", str(self.route), "--task", "go-octal", "--cache-dir", str(self.root),
            "--scratch-dir", str(self.root), "--budget-file", str(self.budget),
            "--output-dir", str(self.root / "out"), "--denylist", str(denylist),
        ])

        def plan(**kwargs):
            self.budget.write_text(json.dumps({
                **ZERO_BUDGET, "requests": 1, "roles": {**ZERO_BUDGET["roles"], "planner": 1},
            }))
            return run_hybrid.HostedPhase("plan", phrase, {}, 0.0, 1, None)

        with mock.patch.object(run_hybrid, "prepare_hosted_executor", return_value=self.hosted_fixture(denylist)), \
             mock.patch.object(run_hybrid, "_run_hosted_phase", side_effect=plan), \
             mock.patch("evals.hosted_executor._popen_with_proxy_token") as spawn, mock.patch("builtins.print"):
            self.assertEqual(run_hybrid.run(args), 2)
        spawn.assert_not_called()
        record_path, = (self.root / "out").glob("*.json")
        text = record_path.read_text()
        self.assertNotIn(phrase, text)
        record = json.loads(text)
        row, = record["tasks"]
        self.assertEqual(row["task"], "task-1")
        self.assertFalse(row["pass"])
        self.assertEqual(row["aborted"], "hosted evidence refused by privacy check")
        self.assertEqual(record["aborted"], row["aborted"])
        self.assertIsNotNone(record["finished_at"])
        self.assertEqual(record["hosted_requests_used"], 1)


def response_events(item):
    return [
        {"type": "response.created", "response": {"id": "resp_fixture"}},
        {"type": "response.output_item.added", "output_index": 0, "item": {**item, "arguments": "", "content": []}},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {"type": "response.completed", "response": {"id": "resp_fixture", "status": "completed", "output": [item],
         "usage": {"input_tokens": 8, "output_tokens": 4, "total_tokens": 12}}},
    ]


def event_stream(events):
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()


def sse(item=None, *, usage=...):
    item = item or {"id": "msg_fixture", "type": "message", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": "Done.", "annotations": []}]}
    events = response_events(item)
    if usage is None:
        del events[-1]["response"]["usage"]
    elif usage is not ...:
        events[-1]["response"]["usage"] = usage
    return event_stream(events)


@unittest.skipUnless(shutil.which("node") and shutil.which("openssl"), "Node and OpenSSL are required")
class ResponsesTransportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.budget = self.root / "budget.json"
        self.budget.write_text(json.dumps(ZERO_BUDGET))
        self.cert = self.root / "cert.pem"
        key = self.root / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", key, "-out", self.cert], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.resolver = self.root / "resolver"
        self.calls = self.root / "resolver-count"
        self.received = []
        self.replies = [(200, sse())]
        self.stall = threading.Event()
        self.stall_response = False
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["content-length"]))
                fixture.received.append((self.path, body, self.headers["authorization"]))
                if fixture.stall_response:
                    fixture.stall.wait(timeout=10)
                status, response, *headers = fixture.replies[min(len(fixture.received), len(fixture.replies)) - 1]
                if status is None:
                    self.close_connection = True
                    return
                self.send_response(status)
                if headers:
                    for name, value in headers[0].items():
                        self.send_header(name, value)
                if 300 <= status < 400:
                    self.send_header("Location", fixture.endpoint.replace("/responses", "/redirected/responses"))
                self.send_header("Content-Type", "text/event-stream")
                if not headers or "Content-Length" not in headers[0]:
                    self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

        class FixtureServer(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                # Clients may close an unconsumed error response or abort a stalled request.
                # TLS can report the disconnect on a read as well as a write.
                if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError, ssl.SSLEOFError)):
                    return
                super().handle_error(request, client_address)

        server = FixtureServer(("127.0.0.1", 0), Handler)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(self.cert, key)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        self.endpoint = f"https://127.0.0.1:{server.server_port}/responses"
        thread = threading.Thread(target=server.serve_forever)
        thread.start()

        def stop():
            self.stall.set()
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()

        self.addCleanup(stop)

    def write_resolver(self, *, initial_expiry, refresh_expiry, refresh="ok", model=HOSTED_EXECUTOR_MODEL):
        # Construct fake tokens in process; the executable itself contains neither token.
        self.resolver.write_text(f"""#!{sys.executable}
import json, pathlib, sys
assert json.load(sys.stdin) == {{'credential_ref': 'ref:benchmark', 'model': {model!r}}}
count_path = pathlib.Path({str(self.calls)!r})
count = int(count_path.read_text()) + 1 if count_path.exists() else 1
count_path.write_text(str(count))
a = 'fixture-bearer-' + 'a' * 24
b = 'fixture-bearer-' + 'b' * 24
for name in ('environ', 'cmdline'):
    raw = pathlib.Path('/proc/self/' + name).read_bytes()
    assert a.encode() not in raw and b.encode() not in raw
if count > 1 and {refresh!r} == 'error':
    print(b, file=sys.stderr)
    sys.exit(1)
endpoint = {self.endpoint!r}
if count > 1 and {refresh!r} == 'changed':
    endpoint = endpoint.replace('/responses', '/other/responses')
print(json.dumps({{'endpoint': endpoint, 'token': a if count == 1 else b,
    'expires_at': {initial_expiry} if count == 1 else {refresh_expiry}}}))
""")
        self.resolver.chmod(0o700)

    def transport(self, steps, *, role_cap=5, total_cap=10, refresh="ok", deadline_ms=9000, denylist=None,
                  fail_latch_write=False, reserve_delay=None, chunk_size=None, tool_free=False):
        self.write_resolver(initial_expiry=1500, refresh_expiry=1900, refresh=refresh)
        script = """
const fs = require('node:fs');
// Use the same ledger as the hosted hook, without installing the frontier fetch wrapper.
process.env.LOCALGAUGE_HOSTED_TRANSPORT = '1';
const budget = require(process.argv[2]);
delete process.env.LOCALGAUGE_HOSTED_TRANSPORT;
const { createTransport, resolveBinding, DUMMY_BASE } = require(process.argv[1]);
const config = JSON.parse(fs.readFileSync(0, 'utf8'));
if (config.fail_latch_write) {
  // Reservation succeeds, the next ledger replacement fails, then storage recovers.
  const rename = fs.renameSync;
  let replacements = 0;
  fs.renameSync = (source, target) => {
    if (target === process.env.LOCALGAUGE_FRONTIER_BUDGET_FILE && ++replacements === 2) {
      throw new Error('injected ledger write failure');
    }
    return rename(source, target);
  };
}
let clock = 1000;
const now = () => clock;
config.binding = resolveBinding(config, now);
config.deadline_ms = Date.now() + config.deadline_ms;
const reserve = budget.reserveRequest;
budget.reserveRequest = () => {
  reserve();
  if (config.reserve_delay === 'deadline') config.deadline_ms = Date.now();
  if (config.reserve_delay === 'expiry') clock = 1900;
};
const transport = createTransport(config, { now, budget, toolFree: config.tool_free,
  reportDiagnostic: row => process.stderr.write('hosted Responses stop ' + JSON.stringify(row) + '\\n'),
  fetch: async (...args) => {
  if (config.reserve_delay) console.log('fetch invoked');
  const response = await fetch(...args);
  if (config.chunk_size === null) return response;
  // Make read boundaries deterministic independently of TLS packetization.
  const bytes = new Uint8Array(await response.arrayBuffer());
  const size = config.chunk_size || bytes.length;
  const body = new ReadableStream({start(controller) {
    for (let i = 0; i < bytes.length; i += size) controller.enqueue(bytes.subarray(i, i + size));
    controller.close();
  }});
  return new Response(body, {status: response.status, headers: response.headers});
} });
(async () => {
  for (const step of config.steps) {
    clock = step.clock;
    try {
      const request = () => transport(DUMMY_BASE + '/responses', {method: step.method || 'POST', body: JSON.stringify({
        model: step.model || 'example-model', stream: true, input: step.input || 'safe input',
      })});
      const response = await request();
      if (step.overlap) {
        try { await request(); } catch (error) { console.log(error.message); }
      }
      const reader = response.body.getReader();
      for (;;) {
        const {done, value} = await reader.read();
        if (done) break;
        if (step.observe) console.log(Buffer.from(value).toString('utf8').replaceAll('\\n', ' '));
      }
      console.log('ok');
    } catch (error) { console.log(error.message); }
  }
})().catch(() => { process.exitCode = 1; });
"""
        env = {**os.environ, **budget_environment(self.budget, total_cap, "executor", role_cap),
               "NODE_EXTRA_CA_CERTS": str(self.cert)}
        result = subprocess.run(["node", "-e", script, PRELOAD, PRELOAD.with_name("pi_frontier_budget.cjs")],
                                text=True, capture_output=True, timeout=20, env=env, check=True, input=json.dumps({
            "resolver": str(self.resolver), "model": HOSTED_EXECUTOR_MODEL, "credential_ref": "ref:benchmark",
            "max_tokens": 256, "steps": steps, "python": sys.executable, "denylist": str(denylist) if denylist else None,
            "fail_latch_write": fail_latch_write, "privacy_script": str(ROOT / "evals/hosted_privacy.py"), "deadline_ms": deadline_ms,
            "reserve_delay": reserve_delay, "chunk_size": chunk_size, "tool_free": tool_free,
        }))
        for value in [*TOKENS, self.endpoint, "ref:benchmark"]:
            self.assertNotIn(value, result.stdout + result.stderr)
            self.assertTrue(all(value.encode() not in body for _, body, _ in self.received))
        self.transport_diagnostics = result.stderr.splitlines()
        return result.stdout.splitlines()

    def run_implement(self, *, route_cap=4, list_cap=4, total=4, alias=None, turns=1, change="good",
                      model=EXTERNAL_MODEL, tool_name="", denylist=None, artifacts=None):
        self.received.clear()
        self.budget.write_text(json.dumps(ZERO_BUDGET))
        self.write_resolver(initial_expiry=int(time.time()) + 500, refresh_expiry=int(time.time()) + 1000,
                            model=model)
        route = self.root / "implement.json"
        document = manifest("implement")
        document["roles"]["executor"].update(model=model, max_requests=route_cap)
        document["hosted_request_budget"] = total
        route.write_text(json.dumps(document))
        approvals = self.root / "approvals.json"
        entry = external_entry(model=EXTERNAL_MODEL if model == HOSTED_EXECUTOR_MODEL else model, max_requests=list_cap)
        if alias is not None:
            entry["public_alias"] = alias
        approvals.write_text(json.dumps([entry]) + "\n")
        fixture = self.root / "fixture"
        fixture.mkdir(exist_ok=True)
        (fixture / "TASK.md").write_text("Change the fixture to say good.\n")
        (fixture / "answer").write_text("bad\n")
        (fixture / "test.py").write_text("from pathlib import Path\nassert Path('answer').read_text().strip() == 'good'\n")
        (fixture / "acceptance.json").write_text(json.dumps({
            "name": "sample", "language": "python", "allowed_paths": ["answer"], "test_paths": ["test.py"],
            "test_command": ["python3", "test.py"],
        }))
        launcher = self.root / "pi"
        launcher.write_text('''#!/usr/bin/env node
const { readFileSync, writeFileSync } = require('node:fs');
const arg = (flag) => process.argv[process.argv.indexOf(flag) + 1];
const model = arg('--model');
const registered = JSON.parse(readFileSync(arg('--agent-dir') + '/models.json')).providers[arg('--provider')].models;
if (registered[0].id !== model) process.exit(1);
(async () => {
  for (let i = 0; i < TURNS; i++) {
    const response = await fetch('https://localgauge.invalid/v1/responses', {
      method: 'POST', body: JSON.stringify({model, stream: true, input: 'fake Pi input'}),
    });
    await response.text();
  }
  writeFileSync('answer', CHANGE);
  if (TOOL_NAME) console.log(JSON.stringify({type: 'tool_execution_start', toolName: TOOL_NAME}));
  console.log(JSON.stringify({type: 'agent_settled', aborted: false}));
})().catch(() => console.log(JSON.stringify({type: 'agent_settled', aborted: false})));
'''.replace("TURNS", str(turns)).replace("CHANGE", json.dumps(change + "\n")).replace("TOOL_NAME", json.dumps(tool_name)))
        launcher.chmod(0o700)
        output = artifacts / "records" if artifacts else Path(tempfile.mkdtemp(dir=self.root))
        scratch = artifacts / "host-scratch-sentinel" if artifacts else self.root
        args = run_hybrid.parser().parse_args([
            "--route", str(route), "--cache-dir", str(self.root), "--scratch-dir", str(scratch),
            "--budget-file", str(self.budget), "--output-dir", str(output),
        ])
        args.denylist = denylist
        with mock.patch.dict(os.environ, {
            "LOCALGAUGE_HOSTED_RESOLVER": str(self.resolver), "LOCALGAUGE_APPROVED_TARGETS": str(approvals),
            "NODE_EXTRA_CA_CERTS": str(self.cert), "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
        }), mock.patch.object(run_hybrid, "load_frontier_subset", return_value=[fixture]), \
             mock.patch.object(run_hybrid, "_run_hosted_phase") as hosted_phase, \
             mock.patch("evals.delegate._independent_tests", return_value={"passed": False}), \
             mock.patch.object(run_task, "SandboxPaths"), \
             mock.patch.object(run_task, "build_bwrap_command", side_effect=lambda *a, **kw: kw["inner_command"]), \
             redirect_stdout(io.StringIO()) as summary:
            status = run_hybrid.run(args)
        hosted_phase.assert_not_called()
        path, = output.glob("*.json")
        self.assertEqual(summary.getvalue(), f"{path}\n")
        record = json.loads(path.read_text())
        self.assertEqual(record["setup"]["route"], {"id": "implement", "sha256": hashlib.sha256(route.read_bytes()).hexdigest()})
        if model == HOSTED_EXECUTOR_MODEL:
            self.assertNotIn("external_approved_targets", record)
            self.assertNotIn("external_approved_targets", record["tasks"][0]["executor"])
        else:
            self.assertEqual(record["external_approved_targets"], {
                "sha256": hashlib.sha256(approvals.read_bytes()).hexdigest(), "public_alias": alias,
            })
        self.assertTrue(all(json.loads(body)["model"] == model.split("/")[1] for _, body, _ in self.received))
        return status, record, fixture

    def test_implement_artifacts_have_no_checkout_paths(self):
        for strict in (False, True):
            with self.subTest(strict=strict):
                artifacts, denylist = self.sentinel_artifact_root(f"implement-{strict}")
                status, record, _ = self.run_implement(artifacts=artifacts, denylist=denylist if strict else None)
                self.assert_portable_artifacts(artifacts, denylist)
                self.assertEqual(status, 0, record.get("aborted"))
                row, = record["tasks"]
                self.assertTrue(row["pass"])
                self.assertEqual(row["executor"]["repo"], f"git:{row['executor']['ref']}")

    def test_implement_and_run_task_have_the_same_acceptance_and_distinct_setups(self):
        for change, passed in (("good", True), ("wrong", False)):
            with self.subTest(change=change):
                status, record, fixture = self.run_implement(change=change)
                self.assertEqual(status, 0)
                row, = record["tasks"]
                self.assertFalse(row["executor"]["independent_tests"]["passed"])
                self.assertIsNone(row["hosted"])
                normalized, = record["attempts"]
                self.assertEqual((normalized["attempt"], normalized["pass"], normalized["comparison"]), (1, passed, row))
                self.assertNotIn("frontier_model", record)
                self.assertEqual(len(self.received), 1)
                args = run_task.parser().parse_args([
                    "--fixture", str(fixture), "--scratch-dir", str(self.root), "--output-dir", str(self.root / change),
                    "--base-url", "http://127.0.0.1:8080/v1",
                    "--model", EXTERNAL_MODEL, "--attempts", "1", "--context-window", "4096", "--max-tokens", "256",
                ])
                args._skip_slot_check = True

                def local_pi(_token, build_command, **_kwargs):
                    attempt = Path(build_command(3))
                    (attempt / "answer").write_text(change + "\n")
                    return mock.Mock(returncode=0, communicate=mock.Mock(return_value=("", "")))

                def sandbox(_paths, *, task_dir, inner_command, task_read_only=False, **_kwargs):
                    return inner_command if task_read_only else str(task_dir)

                with mock.patch.object(run_task, "SandboxPaths") as sandbox_paths, \
                     mock.patch.object(run_task, "server_metadata", return_value={"n_ctx": 4096}), \
                     mock.patch.object(run_task, "_popen_with_proxy_token", side_effect=local_pi), \
                     mock.patch.object(run_task, "build_bwrap_command", side_effect=sandbox), \
                     mock.patch.object(run_task, "_stop_process"), mock.patch("builtins.print"):
                    sandbox_paths.from_repo.return_value.pi_release = self.root / "no-pi-release"
                    self.assertEqual(run_task.evaluate(args), 0)
                path, = (self.root / change).glob("*.json")
                local = json.loads(path.read_text())
                attempt, = local["attempts"]
                self.assertEqual((row["pass"], attempt["pass"]), (passed, passed))
                self.assertEqual(row["verification"]["failing_criteria"], attempt["failing_criteria"])
                self.assertEqual(record["setup"]["model"], local["setup"]["model"])
                self.assertNotIn("route", local["setup"])
                self.assertNotEqual(record["setup"]["id"], local["setup"]["id"])

    def test_external_cap_tightens_but_never_raises_role_or_total_limit(self):
        for route_cap, list_cap, total in ((3, 1, 4), (1, 8, 4), (3, 8, 1)):
            with self.subTest(route_cap=route_cap, list_cap=list_cap, total=total):
                status, record, _ = self.run_implement(route_cap=route_cap, list_cap=list_cap, total=total, turns=2)
                self.assertEqual(status, 2)
                self.assertEqual(len(self.received), 1)
                self.assertEqual(record["hosted_requests_used"], 1)
                self.assertIn("budget reservation failed", record["aborted"])
                row, = record["tasks"]
                self.assertEqual(row["stop"], {"role": "executor", "stage": "execute", "kind": "request_cap",
                                               "connection_failure_latched": False})
                self.assertGreater(row["stages"]["execute"]["wall_seconds"], 0)
                self.assertEqual(row["stages"]["execute"]["tokens"]["input_tokens"], 8)
                state = strict_budget(self.budget, "executor")
                self.assertEqual((state["requests"], state["roles"]["executor"], state["blocked_attempts"]), (1, 1, 1))

    def test_reference_publication_requires_an_applied_alias_even_without_a_matching_denylist_term(self):
        status, private, _ = self.run_implement()
        self.assertEqual(status, 0)
        self.assertEqual(private["model"], EXTERNAL_MODEL)
        status, public, _ = self.run_implement(alias=PUBLIC_ALIAS)
        self.assertEqual(status, 0)
        self.assertEqual(public["model"], PUBLIC_ALIAS)
        for name in (EXTERNAL_MODEL, EXTERNAL_MODEL.split("/")[1], self.endpoint, *TOKENS):
            self.assertNotIn(name, json.dumps(public))
        self.assertNotEqual(public["setup"]["id"], private["setup"]["id"])

        repo = self.root / "checkout"
        ref = repo / "results" / "reference" / "example.json"
        ref.parent.mkdir(parents=True)
        denylist = self.root / "publish-denylist"
        denylist.write_text("unrelated-denied-value\n")
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        mismatched = json.loads(json.dumps(public))
        mismatched["tasks"][0]["executor"]["setup"]["roles"]["executor"]["model"] = EXTERNAL_MODEL
        builtin_status, builtin, _ = self.run_implement(model=HOSTED_EXECUTOR_MODEL)
        self.assertEqual(builtin_status, 0)
        for record, code in ((private, 1), (mismatched, 1), (public, 0), (builtin, 0)):
            ref.write_text(json.dumps(record))
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                            "commit", "--no-gpg-sign", "-qm", "fixture"], cwd=repo, check=True)
            checked = subprocess.run([sys.executable, ROOT / "scripts/check_private_terms.py", denylist, "HEAD"],
                                     cwd=repo, capture_output=True, text=True, check=False)
            self.assertEqual(checked.returncode, code, checked.stderr)
            self.assertNotIn(EXTERNAL_MODEL, checked.stderr)
            if code:
                self.assertIn("lacks a recorded public model alias", checked.stderr)

    def test_private_id_can_equal_a_schema_key_but_not_an_evidence_key(self):
        model = "imaginary-lab/model"
        status, record, _ = self.run_implement(model=model, alias=PUBLIC_ALIAS)
        self.assertEqual(status, 0)
        self.assertTrue(record["tasks"][0]["pass"])
        self.assertEqual(record["model"], PUBLIC_ALIAS)
        self.assertEqual(record["hosted_requests_used"], 1)

        for source in ("worker", "verification"):
            with self.subTest(source=source):
                verification = mock.Mock(wraps=run_hybrid._verify)
                if source == "verification":
                    verification.return_value = {"pass": True, "category": {"commands_on_mutants": {"MoDeL": []}}}
                with mock.patch.object(run_hybrid, "_verify", verification):
                    status, record, _ = self.run_implement(model=model, alias=PUBLIC_ALIAS,
                                                           tool_name="MoDeL" if source == "worker" else "")
                self.assertEqual(status, 2)
                self.assertEqual(record["hosted_requests_used"], 1)
                self.assertNotIn("MoDeL", json.dumps(record))
                self.assertIn("privacy check", record["aborted"])

    def test_result_privacy_preflight_refuses_unrecordable_run_before_requests(self):
        with mock.patch.object(run_hybrid, "_prepare_task") as prepare:
            with self.assertRaisesRegex(PrivacyRefusal, "result metadata failed privacy preflight"):
                self.run_implement(model="imaginary-lab/privacy", alias=PUBLIC_ALIAS)
        prepare.assert_not_called()
        self.assertEqual(self.received, [])
        self.assertEqual(strict_budget(self.budget, "executor"), ZERO_BUDGET)

    def test_denylist_matching_fixed_refusal_stops_before_requests(self):
        denylist = self.root / "denylist"
        denylist.write_text("hosted evidence refused by privacy check\n")
        with mock.patch.object(run_hybrid, "_prepare_task") as prepare:
            with self.assertRaisesRegex(PrivacyRefusal, "result metadata failed privacy preflight"):
                self.run_implement(denylist=denylist)
        prepare.assert_not_called()
        self.assertEqual(self.received, [])
        self.assertEqual(strict_budget(self.budget, "executor"), ZERO_BUDGET)

    def test_completion_timestamp_can_match_aliased_model_but_evidence_cannot(self):
        from datetime import datetime, timezone

        start = datetime(2031, 1, 2, tzinfo=timezone.utc)
        end = datetime(2032, 3, 4, tzinfo=timezone.utc)
        with mock.patch.object(run_hybrid, "datetime") as clock:
            clock.now.side_effect = [start, start, end]
            status, record, _ = self.run_implement(model="imaginary-lab/2032-03-04", alias=PUBLIC_ALIAS)
        self.assertEqual(status, 0)
        self.assertEqual(record["finished_at"], end.isoformat())
        self.assertEqual(record["hosted_requests_used"], 1)
        with mock.patch.object(run_hybrid, "datetime") as clock:
            clock.now.side_effect = [start, start, end]
            status, record, _ = self.run_implement(model="imaginary-lab/2032-03-04", alias=PUBLIC_ALIAS,
                                                   change=end.isoformat())
        self.assertEqual(status, 2)
        self.assertIn("privacy check", record["aborted"])
        self.assertEqual(record["hosted_requests_used"], 1)

    def test_private_name_in_aliased_evidence_is_refused_not_rewritten(self):
        status, record, _ = self.run_implement(alias=PUBLIC_ALIAS, change=EXTERNAL_MODEL.upper())
        self.assertEqual(status, 2)
        self.assertEqual(record["hosted_requests_used"], 1)
        self.assertEqual(record["aborted"], "hosted evidence refused by privacy check")
        self.assertNotIn(EXTERNAL_MODEL.split("/")[1], json.dumps(record).casefold())

    def escalate(self, *, task="Make answer say good.", local="worse\n", extra=None, notes="none\n"):
        """One real escalation up to the provider: a fake Pi sends its prompt, then a file it read."""
        self.received.clear()
        self.budget.write_text(json.dumps(ZERO_BUDGET))
        self.write_resolver(initial_expiry=int(time.time()) + 500, refresh_expiry=int(time.time()) + 1000,
                            model=EXTERNAL_MODEL)
        root = Path(tempfile.mkdtemp(dir=self.root))
        route = root / "implement.json"
        document = manifest("implement")
        document["roles"]["executor"]["model"] = EXTERNAL_MODEL
        route.write_text(json.dumps(document))
        approvals = root / "approvals.json"
        approvals.write_text(json.dumps([external_entry(public_alias=PUBLIC_ALIAS)]))
        repo = root / "repo"
        repo.mkdir()
        (repo / "answer").write_text("bad\n")
        (repo / "notes").write_text(notes)
        for command in (["init", "-q", "--template="], ["add", "."],
                        ["-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "--no-gpg-sign", "-qm", "base"]):
            subprocess.run(["git", *command], cwd=repo, env=_git_environment(), check=True)
        hosted_ok = root / "hosted-ok"
        hosted_ok.write_text(f"{repo}\n")
        launcher = root / "pi"
        launcher.write_text('''#!/usr/bin/env node
const { readFileSync, writeFileSync } = require('node:fs');
const model = process.argv[process.argv.indexOf('--model') + 1];
const send = async (input) => (await fetch('https://localgauge.invalid/v1/responses', {
  method: 'POST', body: JSON.stringify({model, stream: true, input}),
})).text();
(async () => {
  await send(readFileSync(0, 'utf8'));
  await send(readFileSync('notes', 'utf8'));
  writeFileSync('answer', 'good\\n');
})().catch(() => {}).finally(() => console.log(JSON.stringify({type: 'agent_settled', aborted: false})));
''')
        launcher.chmod(0o700)

        def local_worker(attempt, prompt, request):
            for name, text in {"answer": local, **(extra or {})}.items():
                (attempt / name).write_text(text)
            return {"elapsed_wall_seconds": 1.0, "timed_out": False, "tool_errors": 0, "tool_executions": [],
                    "tokens": {}, "agent_settled": True, "intervention_reasons": []}

        with mock.patch.dict(os.environ, {
            "LOCALGAUGE_HOSTED_RESOLVER": str(self.resolver), "LOCALGAUGE_APPROVED_TARGETS": str(approvals),
            "LOCALGAUGE_HOSTED_OK_REPOS": str(hosted_ok), "NODE_EXTRA_CA_CERTS": str(self.cert),
            "PATH": str(root) + os.pathsep + os.environ["PATH"],
        }), mock.patch("evals.delegate._independent_tests", side_effect=lambda attempt, state, request: {
            "passed": (attempt / "answer").read_text() == "good\n"}):
            escalation = prepare_escalation(route, self.budget, repo=repo)
            result = delegate(DelegationRequest(
                repo=repo, task=task, allowed_paths=("answer",), test_command=("true",), timeout_seconds=30,
                scratch_dir=root / "scratch"), worker_runner=local_worker, escalation=escalation)
        return result

    def test_escalation_refuses_a_private_model_name_before_the_request_leaves(self):
        name = EXTERNAL_MODEL.split("/")[1]
        result = self.escalate()
        self.assertEqual((result["status"], result["route"]), ("passed", "local_then_hosted"), result["escalation"])
        self.assertEqual(len(self.received), 2)
        # The repository file is read only in the second request; the first one is clean.
        for source, sent, case in (
            ("task", 0, {"task": f"Make answer say good, as {name.upper()} would."}),
            ("handed-over change", 0, {"local": f"written by {name}\n"}),
            ("handoff note", 0, {"extra": {f"{name}.log": "scratch\n"}}),
            ("repository file", 1, {"notes": f"Deployed on {name}.\n"}),
        ):
            with self.subTest(source=source):
                result = self.escalate(**case)
                self.assertEqual(len(self.received), sent)
                self.assertFalse(any(name in json.dumps({**json.loads(body), "model": None}).casefold()
                                     for _, body, _ in self.received))
                block = result["escalation"]
                self.assertEqual((block["status"], block["reason"], block["requests"]),
                                 ("unavailable", "privacy_refusal", sent))
                self.assertEqual(block["privacy_refusal"], {"stage": "request", "rule": "aliased_id"})
                self.assertEqual(strict_budget(self.budget)["requests"], sent)

    def test_response_completed_followed_by_eof_needs_no_done_sentinel(self):
        stream = sse()
        self.assertIn(b"event: response.completed\n", stream)
        self.assertNotIn(b"[DONE]", stream)
        self.replies = [(200, stream)]
        self.assertEqual(self.transport([{"clock": 1100}, {"clock": 1150}]), ["ok", "ok"])
        state = strict_budget(self.budget, "executor")
        self.assertEqual(state["requests"], 2)
        self.assertFalse(state["connection_failure"])

    def test_refresh_at_two_minutes_and_shared_role_budget(self):
        log = self.transport([{"clock": t} for t in (1379, 1380, 1400)], role_cap=2)
        self.assertEqual(log[:2], ["ok", "ok"])
        self.assertEqual(log[2], "hosted budget reservation failed")
        self.assertEqual([auth for _, _, auth in self.received], [f"Bearer {token}" for token in TOKENS])
        self.assertEqual(self.calls.read_text(), "2")
        state = strict_budget(self.budget, "executor")
        self.assertEqual((state["requests"], state["roles"]["executor"], state["blocked_attempts"]), (2, 2, 1))

    def test_total_cap_reserves_before_egress_even_when_role_has_capacity(self):
        self.budget.write_text(json.dumps({**ZERO_BUDGET, "requests": 1}))
        log = self.transport([{"clock": t} for t in (1100, 1150)], total_cap=2)
        self.assertEqual(len(self.received), 1)
        self.assertEqual(log[-1], "hosted budget reservation failed")
        state = strict_budget(self.budget, "executor")
        self.assertEqual((state["requests"], state["roles"]["executor"]), (2, 1))

    def test_401_and_redirect_latch_without_reading_error_body_or_following_location(self):
        for status in (401, 307):
            with self.subTest(status=status):
                self.received.clear()
                self.calls.unlink(missing_ok=True)
                self.budget.write_text(json.dumps(ZERO_BUDGET))
                self.replies = [(status, TOKENS[0].encode())]
                log = self.transport([{"clock": t} for t in (1100, 1150)])
                self.assertEqual(len(self.received), 1)
                reason = "hosted provider rejected authentication" if status == 401 else "hosted Responses transport stopped"
                self.assertEqual(log, [reason] * 2)
                state = strict_budget(self.budget, "executor")
                self.assertTrue(state["connection_failure"])
                self.assertEqual(state["connection_failures"], 1)

    def test_latch_write_failure_stops_transport_even_if_storage_recovers(self):
        for reply in ((401, b""), (200, b": cut short\n\n", {"Content-Length": "100"})):
            with self.subTest(status=reply[0]):
                self.received.clear()
                self.calls.unlink(missing_ok=True)
                self.budget.write_text(json.dumps(ZERO_BUDGET))
                self.replies = [reply, (200, sse())]
                log = self.transport([{"clock": 1100}, {"clock": 1150}], fail_latch_write=True)
                reason = "hosted provider rejected authentication" if reply[0] == 401 else "hosted Responses transport stopped"
                self.assertEqual(log, ["injected ledger write failure", reason])
                self.assertEqual(len(self.received), 1)
                self.assertEqual(strict_budget(self.budget, "executor"), {
                    **ZERO_BUDGET, "requests": 1, "roles": {**ZERO_BUDGET["roles"], "executor": 1},
                })

    def test_failed_second_reservation_stops_even_if_storage_recovers(self):
        log = self.transport([{"clock": 1100}] * 3, fail_latch_write=True)
        self.assertEqual(log, ["ok", "hosted budget reservation failed", "hosted budget reservation failed"])
        self.assertEqual(len(self.received), 1)
        self.assertEqual(strict_budget(self.budget, "executor"), {
            **ZERO_BUDGET, "requests": 1, "roles": {**ZERO_BUDGET["roles"], "executor": 1},
        })

    def test_deadline_elapsed_during_reservation_never_sends(self):
        self.assert_stops_after_reservation("deadline", clock=1100, resolver_calls=1)

    def test_refreshed_token_expired_during_reservation_never_sends(self):
        self.assert_stops_after_reservation("expiry", clock=1380, resolver_calls=2)

    def assert_stops_after_reservation(self, delay, *, clock, resolver_calls):
        self.assertEqual(self.transport([{"clock": clock}], reserve_delay=delay), ["hosted Responses transport stopped"])
        self.assertFalse(self.received)
        self.assertEqual(int(self.calls.read_text()), resolver_calls)
        state = strict_budget(self.budget, "executor")
        self.assertEqual((state["requests"], state["roles"]["executor"]), (1, 1))
        self.assertTrue(state["connection_failure"])

    def test_refresh_failure_or_endpoint_change_stops_without_another_request(self):
        for refresh in ("changed", "error"):
            with self.subTest(refresh=refresh):
                self.received.clear()
                self.calls.unlink(missing_ok=True)
                self.budget.write_text(json.dumps(ZERO_BUDGET))
                log = self.transport([{"clock": t} for t in (1379, 1380, 1400)], refresh=refresh)
                self.assertEqual(len(self.received), 1)
                self.assertEqual(self.calls.read_text(), "2")
                self.assertEqual(log, ["ok", "hosted Responses transport stopped", "hosted Responses transport stopped"])
                self.assertTrue(strict_budget(self.budget, "executor")["connection_failure"])

    def test_deadline_aborts_stalled_request_without_retrying(self):
        self.stall_response = True
        log = self.transport([{"clock": 1100}, {"clock": 1101}], deadline_ms=1200)
        self.assertEqual(len(self.received), 1)
        self.assertEqual(log, ["hosted Responses transport stopped"] * 2)
        self.assertTrue(strict_budget(self.budget, "executor")["connection_failure"])

    def test_text_transport_deadline_reports_a_reserved_stop(self):
        self.stall_response = True
        self.transport([{"clock": 1100}], deadline_ms=600, tool_free=True)
        from evals.hosted_executor import _stream_stop

        stream = _stream_stop(self.transport_diagnostics, 1, "timeout", None)
        self.assertEqual(stream["reason"], "deadline")
        self.assertIsNone(stream["body_elapsed_ms"])
        self.assertFalse(strict_budget(self.budget, "executor")["connection_failure"])

    def test_invalid_requests_do_not_latch_other_roles(self):
        for step, arrivals in (({"method": "PUT"}, 0), ({"model": "wrong"}, 0), ({"overlap": True}, 1)):
            with self.subTest(step=step):
                self.received.clear()
                self.calls.unlink(missing_ok=True)
                self.budget.write_text(json.dumps(ZERO_BUDGET))
                log = self.transport([{"clock": 1100, **step}, {"clock": 1101}])
                self.assertEqual(log.count("hosted executor rejected an invalid request"), 2)
                self.assertEqual(len(self.received), arrivals)
                state = strict_budget(self.budget, "executor")
                self.assertEqual((state["requests"], state["connection_failure"], state["connection_failures"]),
                                 (arrivals, False, 0))
                self.assertEqual(self.transport([{"clock": 1100}]), ["ok"])

    def test_complete_sse_frames_support_multiline_data_and_line_endings(self):
        for eol in (b"\n", b"\r", b"\r\n"):
            with self.subTest(eol=eol):
                body = ('event: response.completed\ndata: {"type":\n'
                        'data: "response.completed", "response": {"metadata": "café"}}\n\n').encode()
                self.replies = [(200, body.replace(b"\n", eol))]
                self.assertEqual(self.transport([{"clock": 1100}], chunk_size=1), ["ok"])

    def test_refuses_private_assembled_text_and_encoded_partial_arguments(self):
        token = TOKENS[0]
        for item, deltas, parts in (
            ({"type": "message"}, "output_text", [token[:15], token[15:]]),
            ({"type": "function_call", "arguments": '{"command":"' + token[:7]}, "function_call_arguments",
             [r"\u00", "2d" + token[8:]]),
        ):
            with self.subTest(deltas=deltas):
                self.received.clear()
                self.calls.unlink(missing_ok=True)
                self.budget.write_text(json.dumps(ZERO_BUDGET))
                self.replies = [(200, event_stream([
                    {"type": "response.output_item.added", "output_index": 0, "item": item},
                    *({"type": f"response.{deltas}.delta", "output_index": 0, "delta": part} for part in parts),
                    {"type": "response.completed"},
                ]))]
                log = self.transport([{"clock": 1100, "observe": True}])
                self.assertEqual(log[-1], "hosted executor response refused by privacy check")
                self.assertFalse(any(parts[-1] in line for line in log))
                self.assertFalse(strict_budget(self.budget, "executor")["connection_failure"])

    def test_reservation_failure_retains_usage_of_completed_requests(self):
        self.replies = [(200, sse())]
        status, record, _ = self.run_implement(route_cap=1, turns=2)
        self.assertEqual(status, 2)
        self.assertEqual(len(self.received), 1)
        self.assertEqual(record["hosted_requests_used"], 1)
        self.assertFalse(record["connection_failure_latched"])
        row, = record["tasks"]
        self.assertIn("hosted budget reservation failed", row["aborted"])
        self.assertNotIn("verification", row)
        tokens = row["executor"]["tokens"]
        self.assertEqual((tokens["requests"], tokens["input_tokens"], tokens["output_tokens"]), (1, 8, 4))
        self.assertTrue(tokens["usage_partial"])
        attempt, = record["attempts"]
        self.assertTrue(attempt["metrics"]["usage_partial"])
        self.assertEqual(attempt["metrics"]["input_tokens"], 8)

    def test_unterminated_terminal_event_is_not_acknowledged(self):
        self.replies = [(200, sse().rstrip(b"\n") + b"\n")]
        self.assertEqual(self.transport([{"clock": 1100}]), ["hosted executor rejected an invalid Responses stream"])
        self.assertFalse(strict_budget(self.budget, "executor")["connection_failure"])

    def test_malformed_provider_output_saves_a_typed_local_stop(self):
        private = "fixture-untrusted-provider-text"
        added = {"type": "response.output_item.added", "output_index": 0}
        opened = {**added, "item": {"type": "function_call", "arguments": ""}}
        delta = {"type": "response.function_call_arguments.delta", "output_index": 0}
        done = {"type": "response.function_call_arguments.done", "output_index": 0}
        examples = (
            [added],
            [{**added, "item": {"arguments": private}}],
            [opened, delta],
            [opened, {**delta, "delta": {"data": private}}],
            [opened, {**delta, "delta": '{"command":'}, {**done, "arguments": '{"command":' + private}],
            # The contents are JSON, but the guard's message-content iteration throws.
            [{"type": "response.output_item.done", "item": {"type": "message", "content": {"text": private}}}],
        )
        for index, events in enumerate(examples):
            with self.subTest(index=index):
                self.replies = [(200, event_stream(events) + sse()), (200, sse())]
                status, record, _ = self.run_implement(turns=2)
                self.assertEqual(status, 2)
                self.assertEqual(len(self.received), 1)
                self.assertEqual(record["hosted_requests_used"], 1)
                self.assertFalse(record["connection_failure_latched"])
                row, = record["tasks"]
                attempt, = record["attempts"]
                for item in (record, row):
                    self.assertEqual(item["transport_failure"], "protocol_error")
                    self.assertFalse(item["retryable_later"])
                    self.assertNotIn("http_status", item)
                self.assertIsNone(attempt["pass"])
                self.assertIsNone(attempt["failure_category"])
                self.assertTrue(attempt["metrics"]["usage_partial"])
                self.assertNotIn(private, json.dumps(record))
                self.assertNotIn("verification", row)
                # A fresh transport can still use the same ledger.
                self.assertEqual(self.transport([{"clock": 1100}]), ["ok"])
                self.assertEqual(len(self.received), 2)

    def test_http_body_read_failure_before_bytes_is_distinct(self):
        self.replies = [(200, b"", {"Content-Length": "100"})]
        status, record, _ = self.run_implement()
        self.assertEqual(status, 2)
        stream = record["tasks"][0]["stop"]["stream"]
        self.assertEqual(stream["reason"], "read_before_bytes")
        self.assertIsNone(stream["body_elapsed_ms"])
        self.assertTrue(record["connection_failure_latched"])

    def test_http_body_read_failure_still_latches_and_is_typed(self):
        self.replies = [(200, b": cut short\n\n", {"Content-Length": "100"}), (200, sse())]
        status, record, _ = self.run_implement(turns=2)
        self.assertEqual(status, 2)
        self.assertEqual(len(self.received), 1)
        self.assertEqual(record["transport_failure"], "connection_failure")
        self.assertEqual(record["tasks"][0]["stop"]["stream"]["reason"], "read_after_bytes")
        self.assertTrue(record["connection_failure_latched"])
        self.assertNotIn("http_status", record)
        self.assertIsNone(record["attempts"][0]["pass"])

    def test_closed_stream_protocol_reasons_are_saved_without_stream_text(self):
        canary = b"synthetic-stream-canary-28471"
        terminal = event_stream([{"type": "response.completed", "response": {}}])
        opened = {"type": "response.output_item.added", "output_index": 0,
                  "item": {"type": "function_call", "arguments": ""}}
        item = lambda value: event_stream([{"type": "response.output_item.done", "item": value}])
        cases = {
            "utf8": b"data: " + canary + b"\xff\n\n",
            "frame_limit": b"data: " + canary * 2**20 + b"\n\n",
            "event_json": b"data: " + canary + b"\n\n",
            "missing_terminal": b": " + canary + b"\n\n",
            "undispatched_tail": b"data: " + canary,
            "duplicate_terminal": terminal * 2,
            "terminal_shape": event_stream([{"type": "response.completed", "response": []}]),
            "item_shape": item(None),
            "delta_shape": event_stream([opened, {"type": "response.function_call_arguments.delta", "output_index": 0}]),
            "arguments_json": item({"type": "function_call", "arguments": canary.decode()}),
            "guard_other": item({"type": "message", "content": {"text": canary.decode()}}),
        }
        for reason, body in cases.items():
            with self.subTest(reason=reason):
                self.replies = [(200, body)]
                status, record, _ = self.run_implement()
                self.assertEqual(status, 2)
                stream = record["tasks"][0]["stop"]["stream"]
                self.assertEqual(stream["reason"], reason)
                self.assertIs(stream["terminal_seen"], reason == "duplicate_terminal")
                self.assertNotIn(canary.decode(), json.dumps(record))

    def test_invalid_terminal_frames_stop_locally(self):
        terminal = event_stream([{"type": "response.completed", "response": {}}])
        malformed = (event_stream([{"type": "response.completed"}]),
                     event_stream([{"type": "response.incomplete", "response": []}]), terminal * 2)
        for body in malformed:
            with self.subTest(body=body):
                self.received.clear()
                self.budget.write_text(json.dumps(ZERO_BUDGET))
                self.replies = [(200, body), (200, terminal)]
                reason = "hosted executor rejected an invalid Responses stream"
                self.assertEqual(self.transport([{"clock": 1100}] * 2), [reason, reason])
                self.assertEqual(len(self.received), 1)
                self.assertFalse(strict_budget(self.budget, "executor")["connection_failure"])
                self.assertEqual(self.transport([{"clock": 1100}]), ["ok"])

    def test_inconsistent_usage_keeps_totals_without_inventing_subsets(self):
        self.replies = [(200, sse(usage={"input_tokens": 4, "output_tokens": 2,
                                         "input_tokens_details": {"cached_tokens": 5},
                                         "output_tokens_details": {"reasoning_tokens": 3}}))]
        status, record, _ = self.run_implement()
        self.assertEqual(status, 0)
        row, = record["tasks"]
        tokens = row["executor"]["tokens"]
        self.assertEqual((tokens["total_prompt"], tokens["output_tokens"]), (4, 2))
        self.assertTrue(tokens["usage_partial"])
        for field in ("input_tokens", "new_prompt", "cache_read_tokens", "reasoning_tokens"):
            self.assertIsNone(tokens[field])

    def test_hosted_usage_sums_requests_and_keeps_cache_and_reasoning_breakdowns(self):
        self.replies = [(200, sse(usage={"input_tokens": 21, "output_tokens": 10,
                                         "input_tokens_details": {"cached_tokens": 8},
                                         "output_tokens_details": {"reasoning_tokens": 4}})),
                        (200, sse(usage={"input_tokens": 9, "output_tokens": 0,
                                         "input_tokens_details": {"cached_tokens": 2},
                                         "output_tokens_details": {"reasoning_tokens": 0}}))]
        status, record, _ = self.run_implement(turns=2)
        self.assertEqual(status, 0)
        row, = record["tasks"]
        attempt, = record["attempts"]
        tokens = row["executor"]["tokens"]
        self.assertEqual(tokens["requests"], 2)
        self.assertEqual((tokens["total_prompt"], tokens["cached_prompt"], tokens["new_prompt"], tokens["generated"]),
                         (30, 10, 20, 10))
        first, second = tokens["usage_by_request"]
        self.assertEqual((first["input_tokens"], first["output_tokens"], first["reasoning_tokens"],
                          first["cache_read_tokens"]), (13, 10, 4, 8))
        self.assertEqual((second["input_tokens"], second["output_tokens"], second["reasoning_tokens"],
                          second["cache_read_tokens"]), (7, 0, 0, 2))
        metrics = attempt["metrics"]
        self.assertEqual(metrics, row["metrics"])
        self.assertEqual((metrics["input_tokens"], metrics["output_tokens"], metrics["reasoning_tokens"],
                          metrics["cache_read_tokens"]), (20, 10, 4, 10))
        self.assertEqual(metrics["tokens_by_role"]["executor"]["usage_by_request"], tokens["usage_by_request"])
        self.assertFalse(metrics["usage_partial"])
        self.assertNotIn("token_unknown_reason", attempt)

    def test_hosted_usage_missing_or_invalid_counters_stay_null(self):
        self.replies = [(200, sse(usage=None)), (200, sse(usage={"input_tokens": "not a counter",
                                                                 "output_tokens": False,
                                                                 "input_tokens_details": {"cached_tokens": -1}}))]
        status, record, _ = self.run_implement(turns=2)
        self.assertEqual(status, 0)
        attempt, = record["attempts"]
        self.assertIn("token_unknown_reason", attempt)
        metrics = attempt["metrics"]
        self.assertTrue(metrics["usage_partial"])
        tokens = metrics["tokens_by_role"]["executor"]
        self.assertEqual(tokens["requests"], 2)
        self.assertEqual(len(tokens["usage_by_request"]), 2)
        for request in tokens["usage_by_request"]:
            self.assertTrue(all(value is None for value in request.values()))
        self.assertIsNone(metrics["input_tokens"])
        self.assertIsNone(metrics["output_tokens"])
        self.assertNotIn("not a counter", json.dumps(record))

    def test_in_stream_error_keeps_prior_and_reported_usage_as_partial(self):
        for failed_usage in (None, {"input_tokens": 5, "output_tokens_details": {"reasoning_tokens": 2}}):
            with self.subTest(failed_usage=failed_usage):
                self.received.clear()
                self.replies = [(200, sse()), (200, event_stream([{"type": "response.failed", "response": {
                    "error": {"code": "rate_limit_exceeded", "message": TOKENS[0]}, "usage": failed_usage,
                }}]))]
                status, record, _ = self.run_implement(turns=3)
                self.assertEqual(status, 2)
                self.assertEqual(len(self.received), 2)
                self.assertEqual(record["hosted_requests_used"], 2)
                self.assertFalse(record["connection_failure_latched"])
                self.assertNotIn(TOKENS[0], json.dumps(record))
                attempt, = record["attempts"]
                self.assertIsNone(attempt["pass"])
                metrics = attempt["metrics"]
                tokens = metrics["tokens_by_role"]["executor"]
                self.assertTrue(metrics["usage_partial"])
                self.assertEqual(tokens["requests"], 2)
                first, stopped = tokens["usage_by_request"]
                self.assertEqual(first["input_tokens"], 8)
                self.assertIsNone(stopped["output_tokens"])
                self.assertEqual(metrics["input_tokens"], 8 if failed_usage is None else 13)
                self.assertEqual(metrics["output_tokens"], 4)
                self.assertEqual(metrics["reasoning_tokens"], None if failed_usage is None else 2)

    def test_http_status_failures_save_only_fixed_reason_and_status(self):
        examples = (
            (401, None, "auth_rejected", True),
            (403, None, "auth_rejected", True),
            (429, None, "rate_limited", False),
            (429, "13729", "rate_limited", False),
            (503, "13729", "rate_limited", False),
            (503, None, "provider_error", False),
            (400, None, "provider_error", False),
            (500, "13729", "provider_error", False),
            (None, None, "connection_failure", True),
        )
        for code, retry_after, kind, latched in examples:
            with self.subTest(code=code, retry_after=retry_after):
                headers = {"X-Fixture-Private": "fixture-private-header"}
                if retry_after is not None:
                    headers["Retry-After"] = retry_after
                self.replies = [(code, b"fixture-private-body", headers), (200, sse())]
                status, record, _ = self.run_implement()
                self.assertEqual(status, 2)
                self.assertEqual(record["hosted_requests_used"], 1)
                self.assertEqual(record["connection_failure_latched"], latched)
                row, = record["tasks"]
                attempt, = record["attempts"]
                self.assertEqual(row["stop"]["stream"]["reason"], "fetch_rejected" if code is None else "http_status")
                for item in (record, row, attempt["comparison"]):
                    self.assertEqual(item["transport_failure"], kind)
                    self.assertIs(item["retryable_later"], kind == "rate_limited")
                    if code is None:
                        self.assertNotIn("http_status", item)
                    else:
                        self.assertIs(type(item["http_status"]), int)
                        self.assertEqual(item["http_status"], code)
                self.assertIsNone(row["pass"])
                self.assertIsNone(attempt["pass"])
                self.assertIsNone(attempt["failure_category"])
                self.assertNotIn("verification", row)
                for private in ("fixture-private-body", "fixture-private-header", "retry-after", "13729"):
                    self.assertNotIn(private, json.dumps(record).lower())
                self.assertEqual(len(self.received), 1)
                self.received.clear()
                self.budget.write_text(json.dumps(ZERO_BUDGET))
                self.assertEqual(self.transport([{"clock": 1100}, {"clock": 1101}]), [record["aborted"]] * 2)
                self.assertEqual(len(self.received), 1)
                state = strict_budget(self.budget, "executor")
                self.assertEqual(state["connection_failures"], int(latched))

    def test_complete_provider_error_wins_over_invalid_utf8_in_the_same_read(self):
        self.replies = [(200, event_stream([{"type": "error", "code": "rate_limit_exceeded"}]) + b"\xff\n\n")]
        for chunk_size in (0, 1):  # coalesced and split, respectively
            with self.subTest(chunk_size=chunk_size):
                self.received.clear()
                self.budget.write_text(json.dumps(ZERO_BUDGET))
                self.assertEqual(self.transport([{"clock": 1100}] * 2, chunk_size=chunk_size),
                                 ["hosted provider rate limited; retry later"] * 2)
                self.assertEqual(len(self.received), 1)
                self.assertFalse(strict_budget(self.budget, "executor")["connection_failure"])

    def test_in_stream_provider_failure_stops_fetches_and_saves_no_task_verdict(self):
        examples = (
            (b'event: error\ndata: {"message":"token rate limit exceeded"}\n\n', "rate_limited"),
            (event_stream([{"type": "response.failed", "response": {"error": {"code": "InsufficientQuota"}}}]),
             "rate_limited"),
            (event_stream([{"type": "error", "error": {"code": 429}}]), "rate_limited"),
            (event_stream([{"type": "error", "code": "rate_limit_exceeded"}]) + b"\xff\n\n", "rate_limited"),
            (f'data: {json.dumps({"error": {"code": "server_error", "message": TOKENS[0]}})}\n\n'.encode(),
             "provider_error"),
            (event_stream([{"type": "error", "code": "invalid_input", "message": "rate limit exceeded"}]), "provider_error"),
            (event_stream([{"type": "error", "message": "This is not a quota error"}]), "provider_error"),
            (event_stream([{"type": "response.failed", "response": {"error": {
                "code": "DeploymentNotFound", "message": TOKENS[0]}}}]), "provider_error"),
            (b'event: error\ndata: {"message":\ndata: "internal server error"}\n\n', "provider_error"),
        )
        for index, (body, kind) in enumerate(examples):
            with self.subTest(kind=kind, fixture=index):
                self.replies = [(200, body), (200, sse())]
                status, record, _ = self.run_implement()
                self.assertEqual(status, 2)
                self.assertEqual(len(self.received), 1)
                row, = record["tasks"]
                attempt, = record["attempts"]
                self.assertEqual(record["transport_failure"], kind)
                self.assertEqual(row["transport_failure"], kind)
                stream = row["stop"]["stream"]
                self.assertEqual(stream["reason"], "stream_rate_limit" if kind == "rate_limited" else "provider_event")
                self.assertEqual(stream["request_ordinal"], 1)
                self.assertLessEqual(0, stream["body_elapsed_ms"])
                self.assertLessEqual(stream["body_elapsed_ms"], stream["fetch_elapsed_ms"])
                self.assertLessEqual(stream["fetch_elapsed_ms"], stream["elapsed_ms"])
                self.assertNotIn("http_status", record)
                self.assertNotIn("http_status", row)
                self.assertEqual(record["retryable_later"], kind == "rate_limited")
                self.assertIsNone(row["pass"])
                self.assertIsNone(attempt["pass"])
                self.assertIsNone(attempt["failure_category"])
                self.assertNotIn("verification", row)
                self.assertIsNotNone(record["finished_at"])
                self.assertEqual(record["hosted_requests_used"], 1)
                self.assertFalse(record["connection_failure_latched"])
                self.assertNotIn("DeploymentNotFound", json.dumps(record))
                self.assertNotIn(TOKENS[0], json.dumps(record))
                self.received.clear()
                self.calls.unlink()
                self.budget.write_text(json.dumps(ZERO_BUDGET))
                log = self.transport([{"clock": 1100}, {"clock": 1101}])
                self.assertEqual(log, [record["aborted"]] * 2)
                self.assertEqual(len(self.received), 1)
                self.assertEqual(strict_budget(self.budget, "executor")["connection_failures"], 0)

    def test_stream_privacy_refusal_persists_only_stage_and_rule(self):
        self.replies = [(200, sse().replace(b"Done.", TOKENS[0].encode()))]
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            status, record, _ = self.run_implement()
        self.assertEqual(status, 2)
        row, = record["tasks"]
        self.assertEqual(row["privacy_refusal"], {"stage": "stream_event", "rule": "private_binding"})
        self.assertNotIn("stop", row)
        self.assertIn("hosted privacy refusal stream_event private_binding", stderr.getvalue())
        self.assertNotIn(TOKENS[0], stderr.getvalue() + json.dumps(record))

    def test_provider_reflection_is_refused_before_it_reaches_pi(self):
        reflected = sse().replace(b"Done.", TOKENS[0].replace("-", r"\u002d").encode())
        self.replies = [(200, reflected)]
        log = self.transport([{"clock": 1100}, {"clock": 1101}])
        self.assertEqual(len(self.received), 1)
        self.assertEqual(log, ["hosted executor response refused by privacy check"] * 2)
        state = strict_budget(self.budget, "executor")
        self.assertEqual((state["requests"], state["roles"]["executor"]), (1, 1))
        self.assertFalse(state["connection_failure"])
        self.replies = [(200, sse())]
        self.assertEqual(self.transport([{"clock": 1100}]), ["ok"])
        self.assertEqual(strict_budget(self.budget, "executor")["requests"], 2)

    def test_privacy_refusal_stops_executor_without_latching_shared_budget(self):
        denylist = self.root / "denylist"
        denylist.write_text("blocked-value\n")
        for kind, value in (
            ("denylisted tool output", [{"type": "function_call_output", "output": "ＢＬＯＣＫＥＤ-value"}]),
            ("non-text input", [{"type": "input_image"}]),
            ("binding data", TOKENS[0]),
            ("resolver path", str(self.resolver)),
        ):
            with self.subTest(kind=kind):
                self.calls.unlink(missing_ok=True)
                self.budget.write_text(json.dumps(ZERO_BUDGET))
                log = self.transport([{"clock": 1100, "input": value}, {"clock": 1150}], denylist=denylist)
                self.assertEqual(log, ["hosted executor request refused by privacy check"] * 2)
                self.assertFalse(self.received)
                self.assertEqual(strict_budget(self.budget, "executor"), ZERO_BUDGET)
                subprocess.run(["node", "-e", "require(process.argv[1]).reserveRequest()",
                                PRELOAD.with_name("pi_frontier_budget.cjs")], check=True, timeout=5,
                               env={**os.environ, **budget_environment(self.budget, 10, "reviewer", 4)})
                self.assertEqual(strict_budget(self.budget, "reviewer")["roles"]["reviewer"], 1)

    @unittest.skipIf(SANDBOX_INTEGRATION_MISSING or not shutil.which("pi"), "Pi and sandbox dependencies are required")
    def test_pi_worker_stops_after_an_in_stream_rate_limit(self):
        self.write_resolver(initial_expiry=int(time.time()) + 500, refresh_expiry=int(time.time()) + 1000)
        attempt = self.root / "attempt"
        attempt.mkdir()
        self.replies = [(200, event_stream([{"type": "error", "code": "rate_limit_exceeded"}])), (200, sse())]
        with mock.patch.dict(os.environ, {"LOCALGAUGE_HOSTED_RESOLVER": str(self.resolver), "NODE_EXTRA_CA_CERTS": str(self.cert)}):
            hosted = prepare_hosted_executor(model=HOSTED_EXECUTOR_MODEL, credential_ref="ref:benchmark", max_requests=4,
                                             budget_file=self.budget, budget_limit=5, denylist=None)
        with self.assertRaises(run_hybrid.HostedProviderFailure) as stopped:
            run_hosted_worker(attempt, "Fixture task", hosted=hosted, timeout_seconds=20, max_tokens=256)
        self.assertEqual(stopped.exception.kind, "rate_limited")
        self.assertEqual(len(self.received), 1)
        self.assertEqual(strict_budget(self.budget, "executor"), {
            **ZERO_BUDGET, "requests": 1, "roles": {**ZERO_BUDGET["roles"], "executor": 1},
        })

    @unittest.skipIf(SANDBOX_INTEGRATION_MISSING or not shutil.which("pi"), "Pi and sandbox dependencies are required")
    def test_hosted_worker_reports_privacy_refusal_after_a_successful_request(self):
        self.write_resolver(initial_expiry=int(time.time()) + 500, refresh_expiry=int(time.time()) + 1000)
        attempt = self.root / "attempt"
        attempt.mkdir()
        denylist = self.root / "denylist"
        denylist.write_text("blocked-value\n")
        self.replies = [(200, sse({"id": "fc_fixture", "type": "function_call", "name": "bash", "call_id": "call_fixture",
                                  "arguments": json.dumps({"command": "printf 'blocked-''value'"}), "status": "completed"}))]
        with mock.patch.dict(os.environ, {"LOCALGAUGE_HOSTED_RESOLVER": str(self.resolver), "NODE_EXTRA_CA_CERTS": str(self.cert)}):
            hosted = prepare_hosted_executor(model=HOSTED_EXECUTOR_MODEL, credential_ref="ref:benchmark", max_requests=4,
                                             budget_file=self.budget, budget_limit=5, denylist=denylist)
        with self.assertRaises(PrivacyRefusal) as caught:
            run_hosted_worker(attempt, "Run a harmless command.", hosted=hosted, timeout_seconds=20, max_tokens=256)
        self.assertEqual(caught.exception.codes, {"stage": "request", "rule": 1})
        self.assertEqual(len(self.received), 1)
        self.assertEqual(strict_budget(self.budget, "executor"), {
            **ZERO_BUDGET, "requests": 1, "roles": {**ZERO_BUDGET["roles"], "executor": 1},
        })

    @unittest.skipIf(SANDBOX_INTEGRATION_MISSING or not shutil.which("pi"), "Pi and sandbox dependencies are required")
    def test_hybrid_review_fix_replays_and_verifies_hosted_edits(self):
        self.assert_hybrid_review_fix(initial_deletion=False)

    @unittest.skipIf(SANDBOX_INTEGRATION_MISSING or not shutil.which("pi"), "Pi and sandbox dependencies are required")
    def test_hybrid_review_fix_restores_deleted_allowed_file_from_baseline_context(self):
        self.assert_hybrid_review_fix(initial_deletion=True)

    @unittest.skipIf(SANDBOX_INTEGRATION_MISSING or not shutil.which("pi"), "Pi and sandbox dependencies are required")
    def test_stopped_fix_retains_usage_from_initial_executor_and_reviewer(self):
        self.assert_hybrid_review_fix(initial_deletion=False, stop_fix=True)

    def sentinel_pi_environment(self):
        # Copy the installed release, not a symlink to its entry point: Node
        # resolves that symlink before Pi derives the package directory.
        release = SandboxPaths.from_repo(ROOT).pi_release
        install = self.root / "host-install-sentinel"
        shutil.copytree(release / "node_modules", install / "node_modules", symlinks=True)
        denylist = self.root / "home-denylist"
        denylist.write_text(f"{Path.home()}\n{install}\n")
        return {"PATH": f"{install / 'node_modules' / '.bin'}{os.pathsep}{os.environ['PATH']}"}, denylist

    def assert_neutral_requests(self, denylist):
        self.assertTrue(self.received, "no request reached the fixture transport")
        for _, raw, _ in self.received:
            self.assertTrue(b"host-install-sentinel" not in raw, "outbound request exposes the Pi install path")
            self.assertTrue(b"host-scratch-sentinel" not in raw, "outbound request exposes a checkout path")
            scan_document(json.loads(raw), denylist, text_only=True)

    def sentinel_artifact_root(self, name, install_denylist=None):
        artifacts = self.root / name
        artifacts.mkdir()
        self.budget = artifacts / "budget.json"
        self.budget.write_text(json.dumps(ZERO_BUDGET))
        denylist = self.root / f"{name}-denylist"
        install_terms = install_denylist.read_text() if install_denylist else f"{Path.home()}\n"
        denylist.write_text(install_terms + "host-scratch-sentinel\n")
        return artifacts, denylist

    def assert_portable_artifacts(self, root, denylist):
        self.assert_neutral_requests(denylist)
        records = list((root / "records").glob("*.json"))
        self.assertEqual(len(records), 1)
        self.assertEqual(strict_budget(self.budget, "executor", "planner", "reviewer")["requests"], len(self.received))
        for artifact in (path for path in root.rglob("*") if path.is_file()):
            raw = artifact.read_bytes()
            self.assertTrue(b"host-scratch-sentinel" not in raw, f"{artifact.name} exposes a checkout path")
            self.assertTrue(b"host-install-sentinel" not in raw, f"{artifact.name} exposes the Pi install path")
            scan_document(json.loads(raw) if artifact.suffix == ".json" else raw.decode(), denylist)
        # Stages are in the record; worker transcripts and verification state must not survive in scratch.
        self.assertFalse(list((root / "host-scratch-sentinel").iterdir()), "run left scratch artifacts")

    @unittest.skipIf(SANDBOX_INTEGRATION_MISSING or not shutil.which("pi"), "Pi and sandbox dependencies are required")
    def test_first_executor_request_has_no_install_paths(self):
        environment, denylist = self.sentinel_pi_environment()
        self.write_resolver(initial_expiry=int(time.time()) + 500, refresh_expiry=int(time.time()) + 1000)
        for task in ("bugfix-intelligence-json", "click-runner-context"):
            with self.subTest(task=task):
                self.received.clear()
                spec = RealTaskManifest.load(ROOT / "evals" / "tasks" / "real" / task / "task.json")
                attempt = Path(tempfile.mkdtemp(dir=self.root)) / "attempt"
                attempt.mkdir()
                commands = spec.runtime.solver_commands
                prompt = _worker_prompt(DelegationRequest(
                    repo=attempt, task=spec.prompt, allowed_paths=spec.paths.allowed,
                    test_command=commands[0] if commands else spec.runtime.commands[0], solver_commands=commands,
                    timeout_seconds=20,
                ))
                with mock.patch.dict(os.environ, {**environment, "LOCALGAUGE_HOSTED_RESOLVER": str(self.resolver),
                                                  "NODE_EXTRA_CA_CERTS": str(self.cert)}):
                    hosted = prepare_hosted_executor(model=HOSTED_EXECUTOR_MODEL, credential_ref="ref:benchmark",
                                                     max_requests=4, budget_file=self.budget, budget_limit=5, denylist=None)
                run_hosted_worker(attempt, prompt, hosted=hosted, timeout_seconds=20, max_tokens=256)
                self.assertEqual(len(self.received), 1)
                self.assert_neutral_requests(denylist)

    @unittest.skipIf(SANDBOX_INTEGRATION_MISSING or not shutil.which("pi"), "Pi and sandbox dependencies are required")
    def test_tool_free_frontier_phases_have_no_install_paths(self):
        environment, denylist = self.sentinel_pi_environment()
        agent = self.root / "frontier-agent"
        agent.mkdir()
        targets = [("plan", load_builtin_route("A").roles["planner"]),
                   ("review", load_builtin_route("B").roles["reviewer"])]
        (agent / "models.json").write_text(json.dumps({"providers": {"fixture": {
            "baseUrl": self.endpoint.removesuffix("/responses"), "api": "openai-responses", "apiKey": "fixture-key",
            "models": [{"id": name} for name in sorted({target.model.split("/")[-1] for _, target in targets})],
        }}}))
        # Run the real frontier launcher and extension, but use the loopback
        # provider with a disposable agent directory and no startup network.
        pi = shutil.which("pi", path=environment["PATH"])
        shim = self.root / "pi"
        shim.write_text(f'#!/bin/sh\nexec {shlex.quote(pi)} "$@" --provider fixture\n')
        shim.chmod(0o700)
        workspace = self.root / "workspace"
        workspace.mkdir()
        environment.update(PATH=f"{self.root}{os.pathsep}{environment['PATH']}", PI_CODING_AGENT_DIR=str(agent),
                           PI_OFFLINE="1", NODE_EXTRA_CA_CERTS=str(self.cert))
        for phase, target in targets:
            with self.subTest(phase=phase), mock.patch.dict(os.environ, environment):
                self.received.clear()
                result = run_hybrid._run_hosted_phase(
                    role=phase, prompt="Offline fixture.", workspace=workspace, state_parent=self.root,
                    budget_file=self.budget, budget_limit=5, timeout_seconds=20, target=target, denylist_path=denylist,
                )
                self.assert_neutral_requests(denylist)
                self.assertEqual(len(self.received), 1)
                self.assertFalse(json.loads(self.received[0][1]).get("tools"))
                self.assertIsNone(result.aborted)
                self.assertEqual(result.final_text, "Done.")

    def all_hosted_route(self, mode, *, refresh_token=None):
        stage = "planner" if mode == "plan-implement" else "reviewer"
        models = {stage: "imaginary-lab/cloud-quokka", "executor": EXTERNAL_MODEL}
        aliases = {stage: "public-example/blue-kite", "executor": PUBLIC_ALIAS}
        labels = {stage: "ref:editorial", "executor": "ref:benchmark"}
        tokens = {stage: "fixture-bearer-" + "c" * 24, "executor": TOKENS[0]}
        document = manifest(mode)
        document["roles"][stage].update(profile=HOSTED_TEXT_PROFILE, model=models[stage], credential_ref=labels[stage],
                                        max_tokens=512, max_requests=2)
        document["roles"]["executor"]["model"] = models["executor"]
        approvals = self.root / "approvals.json"
        entries = [external_entry(role=role, profile=document["roles"][role]["profile"], model=model,
                                  public_alias=aliases[role], max_requests=4 if role == "executor" else 1)
                   for role, model in models.items()]
        approvals.write_text(json.dumps(entries))
        bindings = {(labels[role], model): tokens[role] for role, model in models.items()}
        self.resolver.write_text(f'''#!{sys.executable}
import json, sys, time
from pathlib import Path
value = json.load(sys.stdin)
key = value['credential_ref'], value['model']
assert set(value) == {{'credential_ref', 'model'}}
token = {bindings!r}[key]
lifetime = 500
if {refresh_token!r} and key[1] == {models[stage]!r}:
    seen = Path({str(self.calls)!r})
    if seen.exists():
        token = {refresh_token!r}
    else:
        seen.touch()
        lifetime = 90
print(json.dumps(dict(endpoint={self.endpoint!r}, token=token, expires_at=int(time.time()) + lifetime)))
''')
        self.resolver.chmod(0o700)
        environment = {"LOCALGAUGE_HOSTED_RESOLVER": str(self.resolver), "LOCALGAUGE_APPROVED_TARGETS": str(approvals),
                       "NODE_EXTRA_CA_CERTS": str(self.cert)}
        return document, entries, approvals, environment, models, aliases, tokens

    def test_hosted_text_validation_precedes_task_and_egress(self):
        try:
            from jsonschema import Draft202012Validator
        except ImportError:
            validator = None  # CI uses only the standard library.
        else:
            validator = Draft202012Validator(json.loads((ROOT / "schemas/route.schema.json").read_text()))
        for mode, stage in (("plan-implement", "planner"), ("implement-review-fix", "reviewer")):
            route = self.root / (mode + ".json")
            for role, key, value, structural in (
                (stage, "tool_mode", "sandboxed", True), (stage, "tools", ["bash"], True),
                (stage, "timeout_seconds", 86401, True), (stage, "max_tokens", 65537, True),
                (stage, "model", "imaginary-lab/other", False), ("executor", "model", "imaginary-lab/other", False),
                (stage, "credential_ref", "ref:unbound", False), ("executor", "credential_ref", "ref:unbound", False),
            ):
                with self.subTest(mode=mode, role=role, key=key):
                    document, _, _, environment, _, _, _ = self.all_hosted_route(mode)
                    document["roles"][role][key] = value
                    if validator is not None:
                        self.assertEqual(validator.is_valid(document), not structural)
                    route.write_text(json.dumps(document))
                    args = run_hybrid.parser().parse_args([
                        "--route", str(route), "--cache-dir", str(self.root), "--scratch-dir", str(self.root),
                        "--budget-file", str(self.budget),
                    ])
                    with mock.patch.dict(os.environ, environment), mock.patch.object(run_hybrid, "_prepare_task") as prepare:
                        with self.assertRaises(ValueError):
                            run_hybrid.run(args)
                    prepare.assert_not_called()
                    self.assertEqual(self.received, [])
                    self.assertEqual(strict_budget(self.budget), ZERO_BUDGET)

    def test_hosted_planner_retains_typed_stops_and_refuses_tool_calls(self):
        cases = [(429, b"fixture detail", "rate_limited", False),
                 (200, sse({"id": "fc_fixture", "type": "function_call", "name": "bash", "arguments": "{}"}),
                  "protocol_error", False),
                 (200, sse({"type": "message", "role": "assistant", "content": [{"type": "refusal", "refusal": "no"}]}),
                  None, False),
                 (200, sse({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": TOKENS[0]}]}),
                  None, False),
                 (401, b"fixture detail", "auth_rejected", True), (200, sse(), "timeout", False)]
        for status, reply, kind, latched in cases:
            with self.subTest(status=status, kind=kind):
                self.received.clear()
                self.budget.write_text(json.dumps(ZERO_BUDGET))
                self.replies = [(status, reply)]
                self.stall_response = kind == "timeout"
                document, _, _, environment, models, _, tokens = self.all_hosted_route("plan-implement")
                if self.stall_response:
                    document["roles"]["planner"]["timeout_seconds"] = 2
                route = self.root / "plan-implement.json"
                route.write_text(json.dumps(document))
                output = Path(tempfile.mkdtemp(dir=self.root))
                args = run_hybrid.parser().parse_args([
                    "--route", str(route), "--task", "go-octal", "--cache-dir", str(self.root), "--scratch-dir", str(self.root),
                    "--budget-file", str(self.budget), "--output-dir", str(output),
                ])
                with mock.patch.dict(os.environ, environment), mock.patch.object(run_hybrid, "_local_delegate") as execute, \
                     mock.patch("builtins.print"):
                    self.assertEqual(run_hybrid.run(args), 2)
                execute.assert_not_called()
                path, = output.glob("*.json")
                record = json.loads(path.read_text())
                row, = record["tasks"]
                self.assertEqual(record["hosted_requests_used"], 1)
                self.assertEqual(record["connection_failure_latched"], latched)
                if kind:
                    self.assertEqual(row["stop"]["kind"], kind)
                    self.assertEqual((row["stop"]["role"], row["stop"]["stage"]), ("planner", "plan"))
                    self.assertGreater(row["stages"]["plan"]["wall_seconds"], 0)
                else:
                    self.assertEqual(row["aborted"], "hosted evidence refused by privacy check")
                _, raw, authorization = self.received[0]
                body = json.loads(raw)
                self.assertEqual(body["tools"], [])
                self.assertEqual(body["max_output_tokens"], 512)
                self.assertEqual(body["model"], models["planner"].split("/")[1])
                self.assertEqual(authorization, "Bearer " + tokens["planner"])
                self.assertNotIn(tokens["executor"], path.read_text())
                self.assertNotIn("fixture detail", path.read_text())

    def test_text_refresh_shares_private_marker_with_later_roles(self):
        refreshed = "fixture-bearer-" + "r" * 24
        document, _, _, environment, models, _, tokens = self.all_hosted_route("plan-implement", refresh_token=refreshed)
        route = self.root / "plan-implement.json"
        route.write_text(json.dumps(document))
        markers = set()
        bindings = {}
        with mock.patch.dict(os.environ, environment):
            approvals = load_route(route).external_approvals
            for role, model in models.items():
                bindings[role] = prepare_hosted_executor(
                    model=model, role=role, credential_ref=document["roles"][role]["credential_ref"],
                    max_requests=3, budget_limit=4, budget_file=self.budget, denylist=None,
                    approval=approvals[role], shared_markers=markers,
                )
        self.assertNotIn(refreshed, markers)
        self.assertEqual(run_hosted_text("Please plan.", hosted=bindings["planner"], timeout_seconds=10,
                                         max_tokens=512)["final_text"], "Done.")
        self.assertEqual(self.received[0][2], "Bearer " + refreshed)
        for marker in (refreshed, tokens["planner"]):
            with self.assertRaises(PrivacyRefusal):
                bindings["executor"].check_output({"plan": marker})
        # The approval tightens the route's cap, without touching the executor's counter.
        with self.assertRaises(HostedWorkerStop) as stop:
            run_hosted_text("Please plan again.", hosted=bindings["planner"], timeout_seconds=10, max_tokens=512)
        self.assertEqual((stop.exception.kind, stop.exception.tokens["requests"]), ("request_cap", 0))
        self.assertEqual(len(self.received), 1)
        self.assertEqual(strict_budget(self.budget)["roles"], {**ZERO_BUDGET["roles"], "planner": 1})

    def write_task_set(self, fixtures, *, set_id="fixture-calibration"):
        path = self.root / "task-set.json"
        path.write_text(json.dumps({"schema_version": 1, "id": set_id, "selection_reason": "HTTPS fixture",
                                    "tasks": fixtures}))
        return path

    def test_custom_task_set_rejections_leave_https_and_budget_untouched(self):
        member = "evals/tasks/go-bugfix-01"
        for mode in ("implement", "plan-implement"):
            for contents, task, diagnostic in (
                (None, "go-octal", "not in the selected task set"),
                ("[]", "go-bugfix-01", "task set requires"),
                ('{"schema_version":', "go-bugfix-01", "Expecting value"),
                ([member, member], "go-bugfix-01", "duplicate task name"),
                ([member, "evals/tasks/no-such-fixture"], "go-bugfix-01", "unknown task"),
                ([member, "evals/tasks/../private-fixture"], "go-bugfix-01", "canonical repository-relative"),
            ):
                with self.subTest(mode=mode, contents=contents):
                    path = self.write_task_set(contents if isinstance(contents, list) else [member])
                    if isinstance(contents, str):
                        path.write_text(contents)
                    args = run_hybrid.parser().parse_args([
                        "--mode", mode, "--task-set", str(path), "--task", task,
                        "--cache-dir", str(self.root), "--scratch-dir", str(self.root), "--budget-file", str(self.budget),
                    ])
                    with mock.patch.object(run_hybrid, "prepare_hosted_executor") as resolver, \
                         mock.patch.object(run_hybrid, "_prepare_task") as prepare, \
                         self.assertRaisesRegex(ValueError, diagnostic):
                        run_hybrid.run(args)
                    resolver.assert_not_called()
                    prepare.assert_not_called()
                    self.assertEqual(self.received, [])
                    self.assertEqual(strict_budget(self.budget), ZERO_BUDGET)

    @unittest.skipIf(SANDBOX_INTEGRATION_MISSING or not shutil.which("pi"), "Pi and sandbox dependencies required")
    def test_implement_verifies_nondefault_task_and_keeps_setup_across_sets(self):
        entry = "evals/tasks/go-bugfix-01"
        implementation = (ROOT / entry / "intervals/merge.go").read_text().replace(
            "current.Start >= merged[len(merged)-1].End+1",
            "(current.Start > merged[len(merged)-1].End && current.Start-1 > merged[len(merged)-1].End)",
        )
        self.write_resolver(initial_expiry=int(time.time()) + 500, refresh_expiry=int(time.time()) + 1000)
        records = []
        for set_id in ("fixture-calibration", "another-calibration"):
            self.budget.write_text(json.dumps(ZERO_BUDGET))
            self.received.clear()
            self.replies = [(200, sse({"id": "fc_write", "type": "function_call", "name": "write", "call_id": "call_write",
                                      "arguments": json.dumps({"path": "intervals/merge.go", "content": implementation}),
                                      "status": "completed"})), (200, sse())]
            path = self.write_task_set([entry], set_id=set_id)
            output = self.root / set_id
            args = run_hybrid.parser().parse_args([
                "--mode", "implement", "--task-set", str(path), "--task", "go-bugfix-01", "--cache-dir", str(self.root),
                "--scratch-dir", str(self.root), "--budget-file", str(self.budget), "--output-dir", str(output),
            ])
            with mock.patch.dict(os.environ, {"LOCALGAUGE_HOSTED_RESOLVER": str(self.resolver),
                                               "NODE_EXTRA_CA_CERTS": str(self.cert)}), mock.patch("builtins.print"):
                self.assertEqual(run_hybrid.run(args), 0)
            record_path, = output.glob("*.json")
            record = json.loads(record_path.read_text())
            row, = record["tasks"]
            self.assertEqual(row["task"], "go-bugfix-01")
            self.assertTrue(row["pass"], row)
            self.assertEqual(record["task_set"], {"id": set_id, "version": hashlib.sha256(path.read_bytes()).hexdigest()})
            self.assertEqual(len(self.received), 2)
            self.assertEqual(strict_budget(self.budget)["roles"]["executor"], 2)
            records.append(record)
        self.assertNotEqual(records[0]["task_set"], records[1]["task_set"])
        self.assertEqual(records[0]["setup"]["id"], records[1]["setup"]["id"])

    @unittest.skipIf(SANDBOX_INTEGRATION_MISSING or not shutil.which("pi"), "Pi and sandbox dependencies required")
    def test_all_hosted_plan_and_review_fix(self):
        environment, install_denylist = self.sentinel_pi_environment()
        for mode in ("plan-implement", "implement-review-fix", "review-stop"):
            with self.subTest(mode=mode):
                artifacts, denylist = self.sentinel_artifact_root(mode, install_denylist)
                with mock.patch.dict(os.environ, environment):
                    self.assert_hybrid_review_fix(initial_deletion=False, all_hosted=mode, artifacts=artifacts, denylist=denylist)

    def assert_hybrid_review_fix(self, *, initial_deletion, stop_fix=False, all_hosted=None, artifacts=None, denylist=None):
        def write_tool(content, suffix):
            return sse({"id": f"fc_{suffix}", "type": "function_call", "name": "write", "call_id": f"call_{suffix}",
                        "arguments": json.dumps({"path": "octal.go", "content": content}), "status": "completed"})

        proposal = 'package octal\nfunc ParseOctal(input string) (int64, error) { return 0, nil }\n'
        correction = '''package octal
import "errors"
func ParseOctal(input string) (int64, error) {
    var n int64
    for _, c := range input {
        if c < '0' || c > '7' { return 0, errors.New("invalid octal") }
        n = n * 8 + int64(c - '0')
    }
    return n, nil
}
'''
        first = sse({"id": "fc_delete", "type": "function_call", "name": "bash", "call_id": "call_delete",
                     "arguments": json.dumps({"command": "rm -- octal.go"}), "status": "completed"}) \
            if initial_deletion else write_tool(proposal, "initial")
        fix_reply = event_stream([{"type": "error", "message": "fixture provider error", "usage": {"input_tokens": 3}}]) \
            if stop_fix else write_tool(correction, "fix")
        self.replies = [(200, first), (200, sse()), (200, fix_reply), (200, sse())]
        self.write_resolver(initial_expiry=int(time.time()) + 500, refresh_expiry=int(time.time()) + 1000)
        mode = "plan-implement" if all_hosted == "plan-implement" else "implement-review-fix"
        route = self.root / (mode + ".json")
        environment = {"LOCALGAUGE_HOSTED_RESOLVER": str(self.resolver), "NODE_EXTRA_CA_CERTS": str(self.cert)}
        document = manifest(mode)
        if all_hosted:
            self.budget.write_text(json.dumps(ZERO_BUDGET))
            self.received.clear()
            document, _, _, environment, models, aliases, tokens = self.all_hosted_route(mode)
            def text_reply(text):
                return (200, sse({"id": "msg_text", "type": "message", "role": "assistant", "status": "completed",
                                 "content": [{"type": "output_text", "text": text}]}))
            if mode == "plan-implement":
                self.replies = [text_reply("Implement the octal conversion."), (200, write_tool(correction, "plan")), (200, sse())]
            elif all_hosted == "review-stop":
                self.replies.insert(2, (503, b"fixture detail"))
            else:
                self.replies.insert(2, text_reply(json.dumps({"schema_version": 1, "findings": [{
                    "path": "octal.go", "line": 2, "why": "Always returns zero", "suggested_fix": "Implement octal conversion",
                }]})))
        route.write_text(json.dumps(document))
        output = artifacts / "records" if artifacts else Path(tempfile.mkdtemp(dir=self.root))
        scratch = artifacts / "host-scratch-sentinel" if artifacts else self.root
        task_set = self.write_task_set(["evals/tasks/polyglot/go-octal"]) if all_hosted else None
        args = run_hybrid.parser().parse_args([
            "--route", str(route), "--task", "go-octal", "--cache-dir", str(self.root), "--scratch-dir", str(scratch),
            "--budget-file", str(self.budget), "--output-dir", str(output),
            *(["--task-set", str(task_set)] if task_set else []), *(["--denylist", str(denylist)] if denylist else []),
        ])

        def review(**kwargs):
            self.assertEqual(kwargs["target"].tool_mode, "none")
            self.assertIn("Review the following hosted executor submission", kwargs["prompt"])
            workspace_file = kwargs["workspace"] / "octal.go"
            if initial_deletion:
                self.assertIn("deleted file mode", kwargs["prompt"])
                self.assertFalse(workspace_file.exists())
            else:
                self.assertIn("return 0, nil", kwargs["prompt"])
                self.assertEqual(workspace_file.read_text(), proposal)
            state = strict_budget(self.budget, "executor", "reviewer")
            state["requests"] += 1
            state["roles"]["reviewer"] += 1
            self.budget.write_text(json.dumps(state))
            text = json.dumps({"schema_version": 1, "findings": [{
                "path": "octal.go", "line": 2, "why": "Always returns zero", "suggested_fix": "Implement octal conversion",
            }]})
            return run_hybrid.HostedPhase("review", text, {"input_tokens": 10, "output_tokens": 2}, 0.0, 1, None)

        with mock.patch.dict(os.environ, environment), \
             mock.patch.object(run_hybrid, "_run_hosted_phase", side_effect=review) as reviewer, \
             redirect_stdout(io.StringIO()) as summary:
            status = run_hybrid.run(args)
        if artifacts:
            self.assert_portable_artifacts(artifacts, denylist)
        record_path, = output.glob("*.json")
        self.assertEqual(summary.getvalue(), f"{record_path}\n")
        record = json.loads(record_path.read_text())
        row, = record["tasks"]
        self.assertEqual(status, 2 if stop_fix or all_hosted == "review-stop" else 0, record.get("aborted"))
        if all_hosted:
            reviewer.assert_not_called()
            if status == 0:
                stages = ("executor", "fix") if all_hosted == "implement-review-fix" else ("executor",)
                for stage in stages:
                    execution = row[stage]
                    self.assertEqual(execution["repo"], f"git:{execution['ref']}")
                spec = load_fixture_spec(ROOT / "evals/tasks/polyglot/go-octal")
                self.assertEqual(row["verification"]["test"]["command"], list(spec.test_command))
            self.assertEqual(record["task_set"], {"id": "fixture-calibration",
                                                  "version": hashlib.sha256(task_set.read_bytes()).hexdigest()})
            stage, role, index = ("plan", "planner", 0) if mode == "plan-implement" else ("review", "reviewer", 2)
            expected = [role, "executor", "executor"] if stage == "plan" else ["executor", "executor", role]
            if all_hosted == "implement-review-fix":
                expected += ["executor", "executor"]
            self.assertEqual(record["hosted_requests_used"], len(expected))
            self.assertEqual(len(self.received), len(expected))
            for (_, raw, authorization), owner in zip(self.received, expected, strict=True):
                self.assertEqual(json.loads(raw)["model"], models[owner].split("/")[1])
                self.assertEqual(authorization, "Bearer " + tokens[owner])
            self.assertEqual(json.loads(self.received[index][1])["tools"], [])
            self.assertEqual(record["external_approved_targets"]["roles"], aliases)
            for owner, alias in aliases.items():
                self.assertEqual(record["setup"]["roles"][owner], {"endpoint_class": "hosted", "model": alias})
            for phase in row["stages"].values():
                self.assertGreater(phase["wall_seconds"], 0)
            metrics = record["attempts"][0]["metrics"]["tokens_by_role"]
            self.assertEqual(metrics["executor"]["input_tokens"], 8 * expected.count("executor"))
            if all_hosted == "review-stop":
                self.assertEqual(set(row["stages"]), {"execute", "review"})
                self.assertEqual((row["stop"]["role"], row["stop"]["stage"], row["stop"]["http_status"]),
                                 ("reviewer", "review", 503))
                self.assertIsNone(metrics[role]["input_tokens"])
            else:
                self.assertEqual(set(row["stages"]), {"plan", "execute"} if stage == "plan" else {"execute", "review", "fix"})
                self.assertTrue(row["pass"], row)
                self.assertEqual(metrics[role]["input_tokens"], 8)
                self.assertEqual(metrics[role]["output_tokens"], 4)
            for private in [*tokens.values(), *models.values(), self.endpoint, "ref:editorial", "ref:benchmark"]:
                self.assertNotIn(private, record_path.read_text())
            return
        reviewer.assert_called_once()
        self.assertEqual(set(row["stages"]), {"execute", "review", "fix"})
        self.assertGreater(row["stages"]["execute"]["wall_seconds"], 0)
        self.assertEqual(row["stages"]["review"]["wall_seconds"], 0.0)
        self.assertGreater(row["stages"]["fix"]["wall_seconds"], 0)
        if stop_fix:
            stop = row["stop"]
            self.assertEqual({key: value for key, value in stop.items() if key != "stream"},
                             {"role": "executor", "stage": "fix", "kind": "provider_error",
                              "connection_failure_latched": False})
            self.assertEqual(stop["stream"]["reason"], "provider_event")
            self.assertEqual(stop["stream"]["request_ordinal"], 1)
            self.assertEqual(len(self.received), 3)
            self.assertEqual(record["hosted_requests_used"], 4)
            self.assertIsNone(row["pass"])
            self.assertEqual(row["executor"]["tokens"]["input_tokens"], 16)
            self.assertEqual(row["fix"]["tokens"]["input_tokens"], 3)
            metrics = record["attempts"][0]["metrics"]
            self.assertEqual(metrics["tokens_by_role"]["executor"]["input_tokens"], 19)
            self.assertEqual(metrics["tokens_by_role"]["reviewer"]["input_tokens"], 10)
            self.assertEqual(metrics["input_tokens"], 29)
            self.assertTrue(metrics["usage_partial"])
            self.assertNotIn("fixture provider error", record_path.read_text())
            return
        self.assertTrue(row["pass"], row)
        self.assertEqual(row["executor"]["files_changed"], ["octal.go"])
        self.assertEqual(row["fix"]["files_changed"], ["octal.go"])
        self.assertEqual(record["setup"]["roles"]["executor"], {"endpoint_class": "hosted", "model": HOSTED_EXECUTOR_MODEL})
        self.assertEqual(record["setup"]["roles"]["reviewer"]["endpoint_class"], "hosted")
        self.assertEqual(record["setup"]["route"]["sha256"], load_route(route).sha256)
        self.assertNotIn("local_model", record)
        self.assertEqual(record["hosted_requests_used"], 5)
        metrics = record["attempts"][0]["metrics"]
        executor_tokens = metrics["tokens_by_role"]["executor"]
        self.assertEqual((executor_tokens["requests"], executor_tokens["input_tokens"], executor_tokens["output_tokens"]),
                         (4, 32, 16))
        self.assertEqual(len(executor_tokens["usage_by_request"]), 4)
        self.assertEqual(strict_budget(self.budget, "executor")["roles"]["executor"], 4)
        self.assertEqual(len(self.received), 4)
        if initial_deletion:
            fix_body = self.received[2][1]
            self.assertIn(b"octal.go (baseline; missing from current submission)", fix_body)
            self.assertIn(b"Please implement the ParseOctal function", fix_body)
        for private in [*TOKENS, self.endpoint, "ref:benchmark"]:
            self.assertNotIn(private, record_path.read_text())

    @unittest.skipIf(SANDBOX_INTEGRATION_MISSING or not shutil.which("pi") or not Path("/proc/self/environ").exists(),
                     "Pi, Linux procfs and sandbox integration dependencies are required")
    def test_live_pi_uses_fd_refresh_and_sandbox_without_saving_requests(self):
        now = int(time.time())
        self.write_resolver(initial_expiry=now + 90, refresh_expiry=now + 500)
        attempt = self.root / "attempt"
        attempt.mkdir()
        # Check inherited anonymous pipes independently of the environment; stdio is allowed.
        port = self.endpoint.split(':')[-1].split('/')[0]
        probe = f"""
import errno, os, socket, stat
assert 'PI_BENCH_TOKEN_FD' not in os.environ
for fd in range(3, os.sysconf('SC_OPEN_MAX')):
    try:
        mode = os.fstat(fd).st_mode
    except OSError as error:
        assert error.errno == errno.EBADF
    else:
        assert not stat.S_ISFIFO(mode)
assert socket.socket().connect_ex(('127.0.0.1', {port})) != 0
assert not os.path.exists('../hosted-agent')
print('sandbox-ok')
"""
        command = "python3 -c " + shlex.quote(probe)
        self.replies = [(200, sse({"id": "fc_fixture", "type": "function_call", "name": "bash", "call_id": "call_fixture",
                             "arguments": json.dumps({"command": command}), "status": "completed"})), (200, sse())]
        with mock.patch.dict(os.environ, {"LOCALGAUGE_HOSTED_RESOLVER": str(self.resolver), "NODE_EXTRA_CA_CERTS": str(self.cert)}):
            hosted = prepare_hosted_executor(model=HOSTED_EXECUTOR_MODEL, credential_ref="ref:benchmark", max_requests=4,
                                             budget_file=self.budget, budget_limit=5, denylist=None)
        seen = set()
        leaks = []
        finish = threading.Event()

        def inspect_processes():
            while not finish.wait(0.005):
                for process in Path("/proc").iterdir():
                    if not process.name.isdigit():
                        continue
                    try:
                        for name in ("cmdline", "environ"):
                            data = (process / name).read_bytes()
                            if any(token.encode() in data for token in TOKENS):
                                leaks.append((process.name, name))
                            if b"Run a harmless command." in data:
                                leaks.append((process.name, name))
                            if b"PI_HOSTED_AGENT_DIR=" in data and os.fsencode(self.root) in data:
                                seen.add("pi")
                            if b"sandbox-ok" in data:
                                seen.add("tool")
                    except OSError:
                        continue

        sampler = threading.Thread(target=inspect_processes)
        sampler.start()
        try:
            result = run_hosted_worker(attempt, "Run a harmless command.", hosted=hosted, timeout_seconds=20, max_tokens=256)
        finally:
            finish.set()
            sampler.join()
        self.assertEqual(leaks, [])
        self.assertIn("pi", seen)
        self.assertEqual(self.calls.read_text(), "2")
        self.assertEqual(result["tokens"]["requests"], 2)
        self.assertEqual(result["tool_errors"], 0)
        self.assertTrue(result["agent_settled"])
        self.assertEqual(len(self.received), 2)
        self.assertIn(b"sandbox-ok", self.received[1][1])
        self.assertIn(b"Run a harmless command.", self.received[0][1])
        self.assertTrue(all(auth == "Bearer " + TOKENS[1] for _, _, auth in self.received))
        self.assertEqual(json.loads((self.root / "hosted-agent/settings.json").read_text())["httpIdleTimeoutMs"], 0)
        self.assertFalse(any(path.suffix in {".jsonl", ".log"} for path in self.root.rglob("*")))
        for private in [*TOKENS, self.endpoint, "ref:benchmark"]:
            self.assertNotIn(private, json.dumps(result))
            for artifact in self.root.rglob("*"):
                if artifact.is_file() and artifact != self.resolver:
                    self.assertNotIn(private.encode(), artifact.read_bytes())


if __name__ == "__main__":
    unittest.main()
