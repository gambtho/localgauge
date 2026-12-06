import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals import run_hybrid
from evals.routes import ROUTES_DIR, RouteRole, load_builtin_route, load_route
from evals.schema2 import adapt_result
from evals.task import FixtureSpec


# The pre-manifest hybrid runner and DelegationRequest defaults.
FRONTIER_MODEL = "github-copilot/gpt-6.1-sol"
LOCAL_MODEL = "caveman-so/caveling-2-mini-GGUF:Q4_K_M"


class RouteLoaderTests(unittest.TestCase):
    def test_builtins_match_the_previous_defaults(self):
        hosted = RouteRole("pi-frontier", FRONTIER_MODEL, "none", 900)
        local = RouteRole("pi-local", LOCAL_MODEL, "sandboxed", 900, 8192)
        for mode, route_id, order, steps in (
            ("A", "plan-implement", ("planner", "executor"), (hosted, local)),
            ("B", "implement-review-fix", ("executor", "reviewer", "executor"), (local, hosted, local)),
        ):
            with self.subTest(mode=mode):
                route = load_builtin_route(mode)
                self.assertEqual(route.mode, mode)
                self.assertEqual(route.id, route_id)
                self.assertEqual(route, load_builtin_route(route_id))
                self.assertEqual(route.order, order)
                self.assertEqual(route.steps, steps)
                self.assertEqual(route.hosted_request_budget, 20)

    def test_setup_id_uses_exact_manifest_bytes_including_model_and_role_order(self):
        filename = "plan-implement.json"
        original = (ROUTES_DIR / filename).read_bytes()
        alternate_model = "example/alternate-planner"
        reversed_order = ("executor", "planner")
        manifests = {
            "original": original,
            "model": original.replace(FRONTIER_MODEL.encode(), alternate_model.encode()),
            "order": original.replace(b'["planner", "executor"]', b'["executor", "planner"]'),
            "line_endings": original.replace(b"\n", b"\r\n"),
        }
        # Only exercise identity here. The real loader still refuses unapproved models and orders.
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.dict("evals.routes._TARGETS") as targets, \
             mock.patch.dict("evals.routes._CONTRACTS") as contracts:
            path = Path(directory) / filename
            setups = {}
            for case, manifest in (*manifests.items(), ("repeat", original)):
                with self.subTest(case=case):
                    model = alternate_model if case == "model" else FRONTIER_MODEL
                    order = reversed_order if case == "order" else ("planner", "executor")
                    targets["planner"] = ("pi-frontier", model, "none")
                    contracts[path.stem] = ("A", order)
                    path.write_bytes(manifest)
                    route = load_route(path)
                    source = {
                        "schema_version": 2, "record_type": "hybrid_comparison", "local_model": LOCAL_MODEL,
                    }
                    record = adapt_result(source, "new.json", route={"id": route.id, "sha256": route.sha256})
                    setups[case] = record["setup"]
                    self.assertEqual(record["setup"]["route"], {
                        "id": "plan-implement", "sha256": hashlib.sha256(manifest).hexdigest(),
                    })
                    self.assertEqual(adapt_result(record, "new.json")["setup"], record["setup"])

        self.assertEqual(setups["repeat"], setups["original"])
        self.assertEqual(len({setups[case]["id"] for case in manifests}), len(manifests))

    def test_published_json_schema_matches_the_bundled_routes(self):
        path = ROUTES_DIR.parent.parent / "schemas/route.schema.json"
        schema = json.loads(path.read_text())
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(schema["properties"]["schema_version"]["const"], 1)
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["properties"]["id"]["enum"]), {path.stem for path in ROUTES_DIR.glob("*.json")})
        for shape in schema["oneOf"]:
            properties = shape["properties"]
            route_id = properties["id"]["const"]
            with self.subTest(route=route_id):
                manifest = json.loads((ROUTES_DIR / f"{route_id}.json").read_text())
                self.assertEqual(set(manifest), set(schema["required"]))
                self.assertEqual(manifest["order"], properties["order"]["const"])
                roles = properties["roles"]
                self.assertEqual(set(manifest["roles"]), set(roles["required"]))
                self.assertFalse(roles["additionalProperties"])
                for name, role in manifest["roles"].items():
                    definition = schema["$defs"][roles["properties"][name]["$ref"].split("/")[-1]]
                    if "oneOf" in definition:
                        definition = next(schema["$defs"][option["$ref"].split("/")[-1]] for option in definition["oneOf"]
                                          if schema["$defs"][option["$ref"].split("/")[-1]]["properties"]["profile"]["const"] == role["profile"])
                    self.assertEqual(set(role), set(definition["required"]))
                    self.assertFalse(definition["additionalProperties"])
                    for key in ("profile", "model", "tool_mode"):
                        rule = definition["properties"][key]
                        if "const" in rule:
                            self.assertEqual(role[key], rule["const"])
                        else:
                            self.assertRegex(role[key], rule["pattern"])

    def test_invalid_documents_name_the_path_and_offending_field(self):
        cases = (
            ("schema_version", True, "schema_version"),
            ("id", "other-route", "id must be one of"),
            ("id", "implement-review-fix", r"filename must be implement-review-fix\.json to match id"),
            ("order", ["executor", "planner"], "order for plan-implement"),
            ("hosted_request_budget", 0, "hosted_request_budget"),
            ("roles.planner.timeout_seconds", 1.5, r"roles\.planner\.timeout_seconds"),
            ("roles.executor.max_tokens", False, r"roles\.executor\.max_tokens"),
            ("roles.executor.profile", "pi-frontier", r"roles\.executor\.profile"),
            ("roles.planner.profile", "pi-local", r"roles\.planner\.profile"),
            ("roles.planner.tool_mode", "sandboxed", r"roles\.planner\.tool_mode"),
            ("roles.planner.model", "github-copilot/mai-code-2", r"roles\.planner\.model"),
            ("roles.executor.model", "unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL", r"roles\.executor\.model"),
            ("endpoint", None, "route has unknown fields: endpoint"),
            ("roles.supervisor", {}, "roles has unknown fields: supervisor"),
            ("roles.executor.extra", 0, r"roles\.executor has unknown fields: extra"),
        )
        filename = "plan-implement.json"
        base = (ROUTES_DIR / filename).read_text()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / filename

            def check(text, message):
                with self.subTest(message=message):
                    path.write_text(text)
                    with self.assertRaisesRegex(ValueError, message) as raised:
                        load_route(path)
                    self.assertIn(str(path), str(raised.exception))

            for field, value, message in cases:
                data = json.loads(base)
                *parents, key = field.split(".")
                target = data
                for parent in parents:
                    target = target[parent]
                target[key] = value
                check(json.dumps(data), message)

            data = json.loads(base)
            del data["roles"]["executor"]["max_tokens"]
            check(json.dumps(data), r"roles\.executor is missing fields: max_tokens")
            check("not json", "Expecting value")
            check("[]", "route must be an object")
            check('{"id": "plan-implement", "id": "implement-review-fix"}', "duplicate field: id")


class HybridRouteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.budget = self.root / "budget.json"
        self.budget.write_text('{"requests": 0}')

    def args(self, mode, *extra):
        return run_hybrid.parser().parse_args([
            "--mode", mode, "--cache-dir", str(self.root), "--scratch-dir", str(self.root),
            "--budget-file", str(self.budget), "--output-dir", str(self.root / "out"), *extra,
        ])

    def run_mocked(self, mode, *extra, findings=True):
        self.budget.write_text('{"requests": 0}')
        spec = FixtureSpec(
            name="sample", task="task prompt", language="python",
            test_command=("python3", "-m", "unittest"), allowed_paths=("main.py",),
            test_paths=(), test_sha256={}, file_snapshot={},
        )
        task = run_hybrid.HybridTask(self.root / "fixture", spec, None, self.root, None)
        calls = []

        def delegate(request):
            calls.append(("local", request))
            return {"scope": {"within_allowed_paths": True}, "diff": ""}

        def popen(command, **kwargs):
            self.budget.write_text('{"requests": 1}')
            process = mock.Mock(returncode=0)
            process.poll.return_value = 0
            process.communicate.return_value = ("", "")
            calls.append(("hosted", command, kwargs["env"], process))
            return process

        final_text = "plan text" if mode == "A" else json.dumps({
            "schema_version": 1,
            "findings": [{"path": "main.py", "line": 1, "why": "Reason", "suggested_fix": "Fix it"}] if findings else [],
        })
        with mock.patch.object(run_hybrid, "load_frontier_subset", return_value=(task.fixture,)), \
             mock.patch.object(run_hybrid, "_prepare_task", return_value=task), \
             mock.patch.object(run_hybrid, "_verify", return_value={"pass": True}), \
             mock.patch.object(run_hybrid, "replay_submission"), \
             mock.patch.object(run_hybrid, "_commit_submission"), \
             mock.patch.object(run_hybrid, "delegate", side_effect=delegate), \
             mock.patch.object(run_hybrid.subprocess, "Popen", side_effect=popen), \
             mock.patch.object(run_hybrid, "extract_pi_metrics", return_value={"final_text": final_text}), \
             mock.patch.object(run_hybrid, "_durable_write_json") as write, \
             mock.patch("builtins.print"):
            self.assertEqual(run_hybrid.run(self.args(mode, *extra)), 0)
        output, record = write.call_args.args
        return calls, output, record

    def test_route_ids_keep_the_legacy_result_mode(self):
        for name, mode in (("plan-implement", "A"), ("implement-review-fix", "B")):
            with self.subTest(route=name):
                _, output, record = self.run_mocked(name, findings=False)
                self.assertEqual(record["mode"], mode)
                self.assertTrue(output.name.endswith(f"-hybrid-{mode.lower()}.json"))

    def test_budget_ledger_is_required_before_preparing_a_task(self):
        self.budget.unlink()
        with mock.patch.object(run_hybrid, "_prepare_task") as prepare:
            with self.assertRaisesRegex(ValueError, "hosted budget state is missing"):
                run_hybrid.run(self.args("A"))
        prepare.assert_not_called()

    def test_timeout_and_budget_overrides_and_empty_review(self):
        calls, _, record = self.run_mocked(
            "B", "--timeout-seconds", "31", "--budget-limit", "4",
            "--frontier-model", FRONTIER_MODEL, "--local-model", LOCAL_MODEL, findings=False,
        )
        self.assertEqual([call[0] for call in calls], ["local", "hosted"])
        self.assertEqual(calls[0][1].timeout_seconds, 31)
        self.assertEqual(calls[1][2]["LOCALGAUGE_FRONTIER_BUDGET_LIMIT"], "4")
        self.assertEqual(calls[1][3].communicate.call_args_list[0], mock.call(timeout=31))
        self.assertIsNone(record["tasks"][0]["fix"])

    def test_frontier_timeout_at_plan_and_cap_at_review_stop_the_route(self):
        spec = FixtureSpec(name="sample", task="task", language="python", test_command=("true",),
                           allowed_paths=("main.py",), test_paths=(), test_sha256={}, file_snapshot={})
        baseline = self.root / "baseline"
        baseline.mkdir()
        task = run_hybrid.HybridTask(self.root / "fixture", spec, None, baseline, None)
        execution = {"scope": {"within_allowed_paths": True}, "tokens": {"requests": 1},
                     "worker_wall_time_seconds": 0.25, "diff": ""}
        for mode, stage, role, kind in (("A", "plan", "planner", "timeout"),
                                        ("B", "review", "reviewer", "request_cap")):
            with self.subTest(mode=mode):
                state = {"requests": int(mode == "B"), "blocked_attempts": 0, "connection_failure": False}
                self.budget.write_text(json.dumps(state))
                process = mock.Mock(returncode=0)
                process.poll.return_value = 0
                process.communicate.side_effect = [
                    run_hybrid.subprocess.TimeoutExpired("fixture", 1), ("", ""), ("", ""),
                ]
                with mock.patch.object(run_hybrid, "load_frontier_subset", return_value=(task.fixture,)), \
                     mock.patch.object(run_hybrid, "_prepare_task", return_value=task), \
                     mock.patch.object(run_hybrid, "_verify", return_value={"pass": True}), \
                     mock.patch.object(run_hybrid, "_local_delegate", return_value=execution) as delegate, \
                     mock.patch.object(run_hybrid.subprocess, "Popen", return_value=process) as popen, \
                     mock.patch.object(run_hybrid, "_durable_write_json") as write, mock.patch("builtins.print"):
                    self.assertEqual(run_hybrid.run(self.args(mode, "--budget-limit", "1")), 2)
                row, = write.call_args.args[1]["tasks"]
                self.assertEqual(row["stop"], {"role": role, "stage": stage, "kind": kind,
                                               "connection_failure_latched": False})
                self.assertIsNone(row["stages"][stage]["tokens"]["input_tokens"])
                self.assertTrue(row["stages"][stage]["tokens"]["usage_partial"])
                if mode == "A":
                    popen.assert_called_once()
                    delegate.assert_not_called()
                    self.assertEqual(set(row["stages"]), {"plan"})
                else:
                    popen.assert_not_called()
                    delegate.assert_called_once()
                    self.assertEqual(row["stages"]["execute"]["wall_seconds"], 0.25)
                    self.assertEqual(row["stages"]["review"]["wall_seconds"], 0.0)
                    self.assertNotIn("fix", row["stages"])

    def test_default_limits_come_from_the_selected_manifest(self):
        filename = "plan-implement.json"
        manifest = json.loads((ROUTES_DIR / filename).read_text())
        manifest["roles"]["planner"]["timeout_seconds"] = 17
        manifest["roles"]["executor"].update(timeout_seconds=53, max_tokens=2000)
        manifest["hosted_request_budget"] = 3
        (self.root / filename).write_text(json.dumps(manifest))

        with mock.patch("evals.routes.ROUTES_DIR", self.root):
            calls, _, _ = self.run_mocked("A")
        _, _, env, process = calls[0]
        self.assertEqual(env["LOCALGAUGE_FRONTIER_BUDGET_LIMIT"], "3")
        self.assertEqual(process.communicate.call_args_list[0], mock.call(timeout=17))
        _, request = calls[1]
        self.assertEqual(request.timeout_seconds, 53)
        self.assertEqual(request.max_tokens, 2000)

    def test_cli_model_flags_do_not_override_route_targets(self):
        for flag, message in (("--frontier-model", "frontier model"), ("--local-model", "local model")):
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, message):
                run_hybrid.run(self.args("A", flag, "other-model"))


if __name__ == "__main__":
    unittest.main()
