import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from evals.schema2 import (
    adapt_reference_directory,
    adapt_result,
    attempt_id,
    build_setup,
    delegation_pass_kind,
    failure_category,
    parse_server_launch,
    run_id_from_path,
    task_version,
)


class Schema2PublicationTests(unittest.TestCase):
    def test_one_json_schema_is_published_for_every_record_type(self):
        root = Path("schemas")
        record_types = {
            "task_run",
            "suite_summary",
            "speed_probe",
            "fit_probe",
            "hybrid_comparison",
            "delegation_result",
        }
        found = set()
        for record_type in record_types:
            path = root / f"{record_type}.schema.json"
            schema = json.loads(path.read_text())
            self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
            self.assertEqual(schema["properties"]["record_type"]["const"], record_type)
            self.assertIn("schema_version", schema["required"])
            found.add(record_type)
        self.assertEqual(found, record_types)


class Schema2IdentityTests(unittest.TestCase):
    def test_build_setup_hashes_canonical_facts_with_readable_slug(self):
        facts: dict[str, Any] = {
            "model": "unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M",
            "quant": "Q4_K_M",
            "context": 65536,
            "profile": "pi-local",
            "sampling": {"temperature": 0},
            "launch": {"n_ctx": 65536, "build": "b12652-212c547fe"},
        }

        setup = build_setup(**facts)

        self.assertEqual(setup["id"], "bb606786dd79fd1ff2d8b0c18976ef6f04dc73f45404744eb05a9c1b6ba98310")
        self.assertEqual(setup["slug"], "inkling-2-mini-ud-q4-k-m-65536-pi-local")
        self.assertEqual(build_setup(**dict(reversed(list(facts.items())))), setup)

    def test_opt_in_concurrency_changes_setup_identity_only_when_requested(self):
        source = {
            "record_type": "task_run",
            "task": "one",
            "model": "owner/model:Q4",
            "settings": {
                "max_tokens": 64,
                "temperature": 0,
                "concurrency": 2,
            },
            "server": {
                "n_ctx": 32768,
                "total_slots": 2,
            },
            "attempts": [],
        }

        serial = adapt_result({**source, "settings": {"max_tokens": 64, "temperature": 0}}, "serial.json")
        concurrent = adapt_result(source, "concurrent.json")

        self.assertNotEqual(serial["setup"]["id"], concurrent["setup"]["id"])
        self.assertNotIn("concurrency", serial["server"]["launch"])
        self.assertEqual(concurrent["server"]["launch"]["concurrency"], 2)
        self.assertEqual(concurrent["server"]["launch"]["slots"], 2)

    def test_route_id_changes_setup_id_even_with_the_same_digest(self):
        facts = {"model": "example/model", "quant": None, "context": None,
                 "profile": "pi-local", "sampling": {}, "launch": {}}
        route = {"id": "setup-a", "sha256": "a" * 64}
        first = build_setup(**facts, route=route)
        second = build_setup(**facts, route={**route, "id": "setup-b"})
        self.assertNotEqual(first["id"], second["id"])

    def test_concurrent_route_identity_changes_for_each_independent_fact(self):
        route = {"id": "plan-implement", "sha256": "a" * 64}
        roles = {
            "planner": {"model": "example/planner", "endpoint_class": "hosted"},
            "executor": {"model": "example/executor", "endpoint_class": "local"},
        }

        def adapt(concurrency=2, slots=4, route=route, roles=roles):
            return adapt_result({
                "record_type": "hybrid_comparison", "model": "example/executor",
                "settings": {"concurrency": concurrency},
                "server": {"n_ctx": 8192, "total_slots": slots}, "tasks": [],
            }, "hybrid.json", route=route, roles=roles, use_reference_launch=False)

        baseline = adapt()
        self.assertEqual(baseline["server"]["launch"]["concurrency"], 2)
        self.assertEqual(baseline["server"]["launch"]["slots"], 4)
        self.assertEqual(baseline["setup"]["route"], route)
        self.assertEqual(baseline["setup"]["roles"], roles)
        for fact, variant in (
            ("concurrency", adapt(concurrency=3)),
            ("slots", adapt(slots=3)),
            ("route id", adapt(route={**route, "id": "implement-review-fix"})),
            ("manifest hash", adapt(route={**route, "sha256": "b" * 64})),
            ("planner endpoint class", adapt(roles={**roles, "planner": {**roles["planner"], "endpoint_class": "local"}})),
            ("executor endpoint class", adapt(roles={**roles, "executor": {**roles["executor"], "endpoint_class": "hosted"}})),
        ):
            with self.subTest(fact=fact):
                self.assertNotEqual(baseline["setup"]["id"], variant["setup"]["id"])

    def test_record_ids_come_from_stable_reference_filename(self):
        self.assertEqual(
            run_id_from_path("results/reference/20261201T110432Z-98b7abbc-go-poker.json"),
            "20261201T110432Z-98b7abbc-go-poker",
        )
        self.assertEqual(
            attempt_id("20261201T110432Z-98b7abbc-go-poker", 1),
            "20261201T110432Z-98b7abbc-go-poker/1",
        )


class Schema2TokenSourceTests(unittest.TestCase):
    def test_mixed_token_sources_take_precedence_over_setup_profile(self):
        source = {"schema_version": 2, "record_type": "hybrid_comparison", "model": "example/hosted",
                  "profile": "pi-frontier", "tasks": [{"pass": True}]}
        hosted = adapt_result(source, "mixed.json", use_reference_launch=False)
        mixed = {key: value for key, value in hosted.items() if key != "profile"}
        mixed.update(frontier_model="example/hosted", local_model="example/local")
        record = adapt_result(mixed, "mixed.json", use_reference_launch=False)
        self.assertEqual(hosted["token_source"], "provider")
        self.assertIsNone(record["token_source"])
        self.assertIsNone(record["attempts"][0]["token_source"])
        self.assertEqual(record["setup"], hosted["setup"])


class Schema2ServerLaunchTests(unittest.TestCase):
    def test_launch_command_and_props_become_documented_launch_facts(self):
        launch = parse_server_launch(
            {
                "build_info": "b12652-212c547fe",
                "model_alias": "Inkling-2-Mini-UD-Q4_K_M",
                "total_slots": 1,
                "default_generation_settings": {"n_ctx": 65536},
            },
            "llama serve -hf unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M "
            "--gpu-layers 999 --n-cpu-moe 6 --ctx-size 65536 "
            "--cache-type-k q8_0 --cache-type-v q8_0 --batch-size 2048 "
            "--ubatch-size 128 --flash-attn on --parallel 1 --jinja "
            "--draft-max 8 --reasoning-budget 4096",
        )

        self.assertEqual(launch["build"], "b12652-212c547fe")
        self.assertEqual(launch["alias"], "Inkling-2-Mini-UD-Q4_K_M")
        self.assertEqual(launch["n_ctx"], 65536)
        self.assertEqual(launch["slots"], 1)
        self.assertEqual(launch["gpu_layers"], 999)
        self.assertEqual(launch["cpu_moe"], 6)
        self.assertEqual(launch["kv_type_k"], "q8_0")
        self.assertEqual(launch["kv_type_v"], "q8_0")
        self.assertEqual(launch["batch"], 2048)
        self.assertEqual(launch["ubatch"], 128)
        self.assertTrue(launch["flash_attention"])
        self.assertEqual(launch["draft"], 8)
        self.assertEqual(launch["mtp"], None)
        self.assertEqual(launch["reasoning_budget"], 4096)

    def test_chat_template_kwargs_change_the_setup_only_when_set(self):
        base = "llama-server --ctx-size 32768 --parallel 1 --jinja"
        plain = parse_server_launch({}, base)
        thinking_off = parse_server_launch({}, base + " --chat-template-kwargs '{\"enable_thinking\":false}'")

        self.assertNotIn("chat_template_kwargs", plain)
        self.assertEqual(thinking_off["chat_template_kwargs"], '{"enable_thinking":false}')
        common = dict(model="m", quant=None, context=32768, profile="pi-local", sampling={})
        self.assertNotEqual(build_setup(**common, launch=plain)["id"], build_setup(**common, launch=thinking_off)["id"])
        spaced = parse_server_launch({}, base + " --chat-template-kwargs '{ \"enable_thinking\": false }'")
        self.assertEqual(spaced["chat_template_kwargs"], thinking_off["chat_template_kwargs"])

    def test_hybrid_switches_change_the_setup_only_when_set(self):
        base = "llama-server --model /models/trunk-00001-of-00002.gguf --ctx-size 32768 --parallel 1"
        plain = parse_server_launch({}, base)
        hybrid = parse_server_launch(
            {},
            base + " --ple /private/drive/engram-00002-of-00002.gguf --lazy-mode on"
            " --spec-type draft-mtp --spec-draft-n-max 1",
        )

        for key in ("ple", "lazy_mode", "spec_type", "spec_draft_n_max"):
            self.assertNotIn(key, plain)
        self.assertEqual(hybrid["ple"], "engram-00002-of-00002.gguf")
        self.assertEqual(hybrid["lazy_mode"], "on")
        self.assertEqual(hybrid["spec_type"], "draft-mtp")
        self.assertEqual(hybrid["spec_draft_n_max"], 1)
        self.assertEqual(hybrid["n_ctx"], 32768)
        common = dict(model="m", quant=None, context=32768, profile="pi-local", sampling={})
        self.assertNotEqual(build_setup(**common, launch=plain)["id"], build_setup(**common, launch=hybrid)["id"])
        no_mtp = parse_server_launch({}, base + " --ple /a/engram-00002-of-00002.gguf --lazy-mode on")
        self.assertNotEqual(build_setup(**common, launch=no_mtp)["id"], build_setup(**common, launch=hybrid)["id"])

    def test_zero_cpu_moe_is_a_value_not_a_missing_flag(self):
        launch = parse_server_launch({}, "llama serve --ctx-size 65536 --n-cpu-moe 0")
        self.assertEqual(launch["cpu_moe"], 0)

    def test_missing_launch_values_are_null(self):
        launch = parse_server_launch({}, None)
        self.assertTrue(all(value is None for value in launch.values()))


LEGACY_DELEGATION = Path(__file__).with_name("fixtures") / "delegation-legacy.json"


class DelegationPassKindTests(unittest.TestCase):
    def legacy(self) -> dict[str, Any]:
        return json.loads(LEGACY_DELEGATION.read_text())

    def test_record_written_before_pass_kind_loads_as_verified(self):
        source = self.legacy()
        self.assertNotIn("pass_kind", source)

        record = adapt_result(source, "delegate-legacy.json")

        self.assertEqual(record["pass_kind"], "verified")
        self.assertEqual(record["status"], "passed")
        self.assertIs(record["attempts"][0]["pass"], True)
        self.assertEqual(record["task_set"], source["task_set"])
        self.assertEqual(record["setup"]["id"], source["setup"]["id"])

    def test_legacy_pass_with_a_skipped_rerun_loads_as_unverified(self):
        source = self.legacy()
        source["independent_tests"] = {"passed": None, "skipped": True}

        self.assertEqual(adapt_result(source, "delegate-legacy.json")["pass_kind"], "unverified")

    def test_pass_kind_defaults(self):
        cases = [
            ({"status": "passed", "independent_tests": {"passed": True}}, "verified"),
            ({"status": "unverified", "independent_tests": {"passed": None, "skipped": True}}, "unverified"),
            ({"status": "failed", "independent_tests": {"passed": False}}, None),
            ({"status": "error", "independent_tests": {"passed": False}}, None),
            ({"status": "passed", "pass_kind": "unverified"}, "unverified"),
            ({"status": "failed", "pass_kind": None}, None),
        ]
        for record, expected in cases:
            with self.subTest(record=record):
                self.assertEqual(delegation_pass_kind(record), expected)

    def test_unverified_status_without_record_type_is_a_delegation_result(self):
        record = adapt_result({
            "status": "unverified", "independent_tests": {"passed": None, "skipped": True},
            "model": "example/model", "profile": "pi-local",
        }, "delegate-x.json")

        self.assertEqual(record["record_type"], "delegation_result")
        self.assertEqual(record["pass_kind"], "unverified")


class Schema2AdapterTests(unittest.TestCase):
    def test_hosted_profile_in_setup_alone_classifies_record_and_attempt_tokens(self):
        for profile in ("pi-frontier", "pi-hosted-executor"):
            with self.subTest(profile=profile):
                record = adapt_result({
                    "record_type": "delegation_result", "model": "example/executor", "profile": profile,
                    "attempts": [{"attempt": 1, "pass": True, "metrics": {"input_tokens": 4}}],
                }, "hosted.json")
                record.pop("profile")
                self.assertNotIn("provider", record)
                canonical = adapt_result(record, "hosted.json")
                self.assertEqual(canonical["setup"]["id"], record["setup"]["id"])
                self.assertEqual(canonical["token_source"], "provider")
                self.assertEqual(canonical["attempts"][0]["token_source"], "provider")

    def test_frontier_single_attempt_becomes_one_attempts_array(self):
        source = {
            "schema_version": 1,
            "profile": "pi-frontier",
            "provider": "github-copilot",
            "model": "gpt-test",
            "task": "go-octal",
            "fixture": "evals/tasks/polyglot/go-octal",
            "started_at": "2026-12-02T09:00:00+00:00",
            "attempt": {"attempt": 1, "pass": True, "metrics": {}},
            "aborted": None,
        }

        record = adapt_result(
            source,
            "20261202T090000Z-example-go-octal.json",
            repo_root=".",
        )

        self.assertEqual(record["record_type"], "task_run")
        self.assertEqual(record["run_id"], "20261202T090000Z-example-go-octal")
        self.assertEqual(len(record["attempts"]), 1)
        self.assertEqual(record["attempts"][0]["attempt_id"], record["run_id"] + "/1")
        self.assertEqual(record["token_source"], "provider")
        self.assertEqual(record["evidence"], "derived")

    def test_adapter_does_not_borrow_launch_flags_from_a_different_model(self):
        path = Path("results/reference/20261202T233000Z-hybrid-workflows.json")
        record = adapt_result(json.loads(path.read_text()), path, repo_root=".")

        self.assertEqual(record["setup"]["model"], "caveman-so/caveling-2-mini-GGUF:Q4_K_M")
        self.assertIsNone(record["server"]["launch"]["batch"])
        self.assertIn("server.launch.batch", record["unknown_reasons"])

    def test_recorded_pre_timeout_5xx_has_server_error_category(self):
        category = failure_category(
            {"pass": False, "failing_criteria": []},
            {},
            {"server_requests": [{"response_status": 502, "payload": {}}]},
        )
        self.assertEqual(category, "server_error")

    def test_speed_probe_recognizes_bench_metric_token_names(self):
        record = adapt_result({
            "record_type": "speed_probe",
            "model": "example/model",
            "question": "question",
            "server": {"n_ctx": 4096},
            "runs": [{
                "attempt": 1,
                "name": "direct_http",
                "metrics": {"input_tokens": 10, "generated_tokens": 2},
            }],
            "medians": {},
            "settings": {"temperature": 0},
        }, "20261203T000000Z-example.json")

        self.assertNotIn("token_unknown_reason", record["attempts"][0])

    def test_setup_sampling_includes_generation_cap(self):
        record = adapt_result({
            "record_type": "task_run",
            "model": "example/model",
            "task": "one",
            "fixture": "evals/tasks/polyglot/go-octal",
            "server": {"n_ctx": 4096},
            "settings": {"temperature": 0, "max_tokens": 8192},
            "attempts": [],
        }, "20261203T000000Z-example.json")

        self.assertEqual(record["setup"]["sampling"], {"temperature": 0, "max_tokens": 8192})

    def test_normalized_schema2_record_is_an_idempotent_read(self):
        once = adapt_result({
            "schema_version": 1,
            "record_type": "task_run",
            "model": "example/model",
            "task": "one",
            "fixture": "evals/tasks/polyglot/go-octal",
            "server": {"n_ctx": 4096},
            "settings": {"temperature": 0, "max_tokens": 8192},
            "attempts": [],
        }, "20261203T000000Z-example.json")

        twice = adapt_result(once, "20261203T000000Z-example.json")

        self.assertEqual(twice, once)

    def test_re_adapting_schema2_preserves_explicit_unknown_machine(self):
        source = {
            "schema_version": 2,
            "record_type": "task_run",
            "model": "example/model",
            "profile": "pi-local",
            "task": "one",
            "fixture": "evals/tasks/polyglot/go-octal",
            "machine_id": None,
            "task_set": {"id": "custom", "version": "v1"},
            "server": {"launch": {}},
            "settings": {"temperature": 0},
            "attempts": [],
        }

        record = adapt_result(source, "20261203T000000Z-example.json")

        self.assertIsNone(record["machine_id"])
        self.assertIn("machine_id", record["unknown_reasons"])
        self.assertEqual(record["task_set"], {"id": "custom", "version": "v1"})

    def test_complete_props_do_not_require_a_launch_command_string(self):
        launch = {
            "build": "b1", "alias": "model", "n_ctx": 4096, "slots": 1,
            "kv_type_k": "q8_0", "kv_type_v": "q8_0", "cpu_moe": 0,
            "gpu_layers": 99, "batch": 512, "ubatch": 64,
            "flash_attention": True, "draft": None, "mtp": None,
            "reasoning_budget": None,
        }
        record = adapt_result({
            "record_type": "task_run",
            "model": "example/model",
            "task": "one",
            "fixture": "evals/tasks/polyglot/go-octal",
            "server": launch,
            "settings": {"temperature": 0},
            "attempts": [],
        }, "20261203T000000Z-example.json", evidence="measured")

        self.assertFalse(any(
            key.startswith("server.launch") for key in record["unknown_reasons"]
        ))

    def test_failure_precedence_matches_data_needs(self):
        verification = {
            "pass": False,
            "failing_criteria": [
                "diff_out_of_scope",
                "protected_test_hash_mismatch",
                "test_timed_out",
            ],
        }
        self.assertEqual(failure_category(verification, {"tool_errors": 1}), "edited_tests")
        verification["failing_criteria"].remove("protected_test_hash_mismatch")
        self.assertEqual(failure_category(verification, {"tool_errors": 1}), "out_of_scope")
        verification["failing_criteria"].remove("diff_out_of_scope")
        self.assertEqual(failure_category(verification, {"tool_errors": 1}), "timeout")

    def test_adapter_preserves_existing_schema2_identity_and_evidence(self):
        source = {
            "schema_version": 2,
            "record_type": "task_run",
            "run_id": "canonical",
            "task": "example",
            "setup": {
                "id": "canonical-setup",
                "slug": "canonical-setup",
                "model": "canonical/model",
                "quant": "Q8",
                "context": 12345,
                "profile": "canonical-profile",
                "sampling": {"temperature": 0.2},
            },
            "server": {
                "launch": {
                    "build": "custom-build",
                    "alias": "custom-alias",
                    "n_ctx": 12345,
                    "slots": 2,
                    "kv_type_k": "q8_1",
                },
                "evidence": "measured",
            },
            "task_set": {"id": "real-tasks", "version": "version-1"},
            "machine_id": "canonical-machine",
            "evidence": "measured",
            "token_source": "llama.cpp",
            "unknown_reasons": {"setup.quant": "kept on purpose"},
            "attempts": [{"attempt": 1, "pass": True, "metrics": {
                "total_prompt_tokens": 2, "generated_tokens": 3,
            }}],
        }

        record = adapt_result(source, "canonical.json", evidence="derived")

        self.assertEqual(record["setup"], source["setup"])
        self.assertEqual(record["server"]["launch"], source["server"]["launch"])
        self.assertEqual(record["evidence"], "measured")
        self.assertEqual(record["unknown_reasons"], source["unknown_reasons"])
        self.assertEqual(record["attempts"][0]["token_source"], "llama.cpp")

    def test_omlx_server_records_keep_omlx_token_source(self):
        record = adapt_result({
            "record_type": "task_run",
            "task": "sample",
            "model": "Qwen3-8B-4bit",
            "server": {
                "engine": "omlx",
                "adapter": "omlx-v1",
                "build_info": "omlx-0.8.5",
                "model_alias": "Qwen3-8B-4bit",
                "n_ctx": 40960,
                "total_slots": 1,
            },
            "attempts": [{
                "attempt": 1,
                "pass": False,
                "metrics": {"input_tokens": 120, "generated_tokens": 30},
            }],
        }, "omlx.json", evidence="measured")

        self.assertEqual(record["token_source"], "omlx")
        self.assertEqual(record["attempts"][0]["token_source"], "omlx")
        self.assertNotIn("token_unknown_reason", record["attempts"][0])

    def test_request_sampling_params_are_part_of_setup_identity(self):
        base = {
            "schema_version": 2,
            "record_type": "task_run",
            "model": "Qwen3-8B-4bit",
            "server": {"engine": "omlx", "adapter": "omlx-v1", "n_ctx": 32768},
            "settings": {"max_tokens": 8192, "temperature": 0.0},
            "attempts": [],
        }
        baseline = adapt_result(base, "baseline.json", evidence="measured")
        controlled = adapt_result({
            **base,
            "settings": {**base["settings"], "request_sampling": {"enable_thinking": False}},
        }, "controlled.json", evidence="measured")

        self.assertEqual(controlled["setup"]["sampling"]["enable_thinking"], False)
        self.assertNotEqual(controlled["setup"]["id"], baseline["setup"]["id"])

    def test_published_schemas_accept_omlx_token_source_and_records(self):
        root = Path(__file__).resolve().parents[1]
        records = (
            "20261209T014802Z-apple-m6-qwen3-8b-omlx-c1-speed.json",
            "20261209T032710Z-apple-m6-qwen3-8b-omlx-c1-residency.json",
            "20261209T193157Z-qwen3-8b-omlx-c1-8-task-smoke-suite.json",
            "20261209T193157Z-c1d15ba4-go-alphametics.json",
        )
        for name in records:
            with self.subTest(name=name):
                record = json.loads((root / "results" / "reference" / name).read_text())
                schema_name = {
                    "speed_probe": "speed_probe.schema.json",
                    "fit_probe": "fit_probe.schema.json",
                    "suite_summary": "suite_summary.schema.json",
                    "task_run": "task_run.schema.json",
                }[record["record_type"]]
                schema = json.loads((root / "schemas" / schema_name).read_text())
                self.assertIn(record["token_source"], schema["properties"]["token_source"]["enum"])
                for required in schema["required"]:
                    self.assertIn(required, record)
                if record["record_type"] == "task_run":
                    attempt_schema = schema["$defs"]["attempt"]["properties"]["token_source"]["enum"]
                    self.assertIn(record["attempts"][0]["token_source"], attempt_schema)

    def test_suite_with_real_task_fixtures_is_not_classified_as_polyglot(self):
        record = adapt_result({
            "benchmark_commit": "example-commit",
            "tasks": [{
                "task": "bugfix-example",
                "fixture": "evals/tasks/real/bugfix-example/task.json",
                "attempts": 3,
                "passes": 1,
            }],
        }, "real-suite.json")

        self.assertEqual(record["task_set"]["id"], "real-tasks")

    def test_real_task_version_changes_when_a_patch_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = "evals/tasks/real/example-task"
            task = root / fixture
            task.mkdir(parents=True)
            (task / "TASK.md").write_text("Fix the bug.\n")
            (task / "setup.patch").write_text("visible test v1\n")
            (task / "wrong.patch").write_text("wrong fix\n")
            (task / "task.json").write_text(json.dumps({
                "schema_version": 1,
                "name": "example-task",
                "prompt_file": "TASK.md",
                "patches": {"setup": "setup.patch", "wrong": "wrong.patch"},
            }))

            first = task_version(fixture, root)
            (task / "setup.patch").write_text("visible test v2\n")
            after_setup = task_version(fixture, root)
            (task / "wrong.patch").write_text("another wrong fix\n")
            after_variant = task_version(fixture, root)
            (task / "TASK.md").write_text("Fix the bug quickly.\n")
            after_prompt = task_version(fixture, root)
            unchanged = task_version(f"{fixture}/task.json", root)

        self.assertEqual(len({first, after_setup, after_variant, after_prompt}), 4)
        self.assertEqual(unchanged, after_prompt)

    def test_real_task_version_is_null_when_a_named_file_is_missing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task = root / "evals/tasks/real/example-task"
            task.mkdir(parents=True)
            (task / "task.json").write_text(json.dumps({"patches": {"setup": "setup.patch"}}))

            self.assertIsNone(task_version("evals/tasks/real/example-task", root))

    def test_reference_launch_opt_out_uses_stored_server_command(self):
        record = adapt_result({
            "schema_version": 1,
            "record_type": "speed_probe",
            "model": "example/model:Q4_K_M",
            "question": "probe",
            "server": {
                "n_ctx": 65536,
                "command": "llama-server --model model-Q4_K_M.gguf --ctx-size 65536 --ubatch-size 48",
            },
            "runs": [],
            "medians": {},
        }, "stored-command.json", machine_id=None, use_reference_launch=False)

        self.assertEqual(record["server"]["launch"]["ubatch"], 48)

    def test_suite_reconciliation_preserves_unresolved_member_reasons(self):
        member = adapt_result({
            "record_type": "task_run",
            "model": "partial/model",
            "task": "one",
            "server": {},
            "attempts": [{"attempt": 1, "pass": True}],
        }, "member.json")
        suite = adapt_result({
            "record_type": "suite_summary",
            "model": "unknown-placeholder",
            "tasks": [{
                "task": "one",
                "result": "member.json",
                "passes": 1,
                "attempts": 1,
            }],
        }, "suite.json")
        suite["unknown_reasons"]["setup.context"] = "suite did not report context"

        from evals.schema2 import reconcile_suite_setups

        reconcile_suite_setups([suite, member])

        self.assertEqual(suite["setup"]["id"], member["setup"]["id"])
        self.assertIn("server.launch.batch", suite["unknown_reasons"])
        self.assertIn("server.launch.slots", suite["unknown_reasons"])
        self.assertEqual(
            suite["server"]["unknown_reasons"], member["server"]["unknown_reasons"]
        )

    def test_reference_suite_setup_is_reconciled_from_all_member_task_runs(self):
        report, records = adapt_reference_directory("results/reference", repo_root=".")
        by_run_id = {record["run_id"]: record for record in records}

        suites = [record for record in records if record["record_type"] == "suite_summary"]
        for suite in suites:
            member_setups = {
                by_run_id[Path(str(task["result"])).stem]["setup"]["id"]
                for task in suite["tasks"]
            }
            with self.subTest(run_id=suite["run_id"]):
                self.assertEqual(member_setups, {suite["setup"]["id"]})
                self.assertIn(suite["evidence"], {"measured", "derived"})
                self.assertIn(suite["server"]["evidence"], {"measured", "derived"})
        for record in records:
            setup = record["setup"]
            expected = build_setup(
                model=setup["model"],
                quant=setup.get("quant"),
                context=setup.get("context"),
                profile=setup.get("profile"),
                sampling=setup.get("sampling") or {},
                launch=record.get("server", {}).get("launch") or {},
            )
            with self.subTest(run_id=record["run_id"], check="canonical setup id"):
                self.assertEqual(setup["id"], expected["id"])
                self.assertNotIn("route", setup)
        self.assertEqual(report["clean"], 460)
        self.assertEqual(report["partial"], 74)
        self.assertEqual(report["failed"], 0)

    def test_adapter_reads_every_committed_reference_json_without_writes(self):
        report, records = adapt_reference_directory("results/reference", repo_root=".")

        self.assertEqual(report["failed"], 0)
        self.assertEqual(report["total"], len(list(__import__("pathlib").Path("results/reference").glob("*.json"))))
        self.assertEqual(report["clean"] + report["partial"], report["total"])
        self.assertEqual(len(records), report["total"])
        self.assertTrue(all(record["schema_version"] == 2 for record in records))
        self.assertTrue(all(record["record_type"] for record in records))
        self.assertTrue(all("_source_filename" not in record for record in records))


if __name__ == "__main__":
    unittest.main()
