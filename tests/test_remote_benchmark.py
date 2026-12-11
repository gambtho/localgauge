import hashlib
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bench.remote import (
    RemotePlanError,
    RemoteRun,
    build_ssh_argv,
    confirm_teardown,
    load_remote_plan,
    portable_host_ref,
    prepare_run,
    start_remote_server,
)

FIXTURES = [
    "evals/tasks/polyglot/go-alphametics",
    "evals/tasks/polyglot/go-octal",
    "evals/tasks/polyglot/go-paasio",
    "evals/tasks/polyglot/go-poker",
    "evals/tasks/polyglot/python-list-ops",
    "evals/tasks/polyglot/python-pig-latin",
    "evals/tasks/polyglot/python-two-bucket",
    "evals/tasks/polyglot/python-zipper",
]


def plan_document():
    return {
        "schema_version": 1,
        "id": "remote-qwen4",
        "machine": {
            "id": "remote-r9700",
            "class": "AMD GPU 32 GiB",
            "backend": "rocm",
        },
        "runtime": {
            "engine": "llama.cpp",
            "build": "b13034",
            "revision": "7fbcf0ab" * 5,
            "sha256": "1" * 64,
            "executable_sha256": "e" * 64,
            "source": "prebuilt",
        },
        "model": {
            "repository": "public/Qwen4",
            "revision": "2" * 40,
            "files": [{
                "path": "Qwen4-Q4_K_M.gguf",
                "sha256": "3" * 64,
                "size_bytes": 12345678,
            }],
        },
        "server": {
            "port": 8080,
            "model_alias": "public-qwen4-q4",
            "args": {
                "parallel": 2,
                "ctx_size": 65536,
                "batch_size": 2048,
                "ubatch_size": 512,
                "cache_type_k": "q8_0",
                "cache_type_v": "q8_0",
                "gpu_layers": 999,
                "cpu_moe": 0,
                "flash_attention": True,
                "mtp": 0,
            },
        },
        "fit": [
            {"id": "1x64k", "slots": 1, "context_tokens": 65536},
            {"id": "2x64k", "slots": 2, "context_tokens": 65536},
            {"id": "4x32k", "slots": 4, "context_tokens": 32768},
            {"id": "4x64k", "slots": 4, "context_tokens": 65536},
        ],
        "speed": {
            "prompt_token_targets": [5000, 20000, 32000],
            "repetitions": 3,
            "max_tokens": 256,
            "batch_streams": [1, 2, 4],
            "interference_prompt_tokens": 20000,
            "interference_repetitions": 3,
        },
        "coding": {
            "fixtures": list(FIXTURES),
            "attempts": 3,
            "concurrency": [1, 2, 4],
            "max_tokens": 8192,
            "timeout_seconds": 900,
        },
        "teardown": {"required": ["instance", "volumes", "keys"]},
    }


class RemotePlanTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(__file__).resolve().parents[1]

    def write_plan(self, root, document):
        path = Path(root) / "plan.json"
        path.write_text(json.dumps(document))
        return path

    def test_loads_exact_schema_and_canonical_hash(self):
        with tempfile.TemporaryDirectory() as root:
            document = plan_document()
            path = self.write_plan(root, document)

            plan = load_remote_plan(path, repo_root=self.repo)

        canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        self.assertEqual(plan.plan_sha256, hashlib.sha256(canonical).hexdigest())
        self.assertEqual(plan.document, document)
        self.assertEqual(plan.run_id, "remote-qwen4")

    def test_rejects_unknown_provider_credential_and_private_path_fields(self):
        forbidden = (
            ("provider", {"name": "example"}),
            ("api_key_env", "REMOTE_KEY"),
            ("ssh_host", "private-alias"),
            ("output_dir", "/private/run"),
        )
        for field, value in forbidden:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as root:
                document = plan_document()
                document[field] = value
                with self.assertRaisesRegex(RemotePlanError, field):
                    load_remote_plan(self.write_plan(root, document), repo_root=self.repo)

    def test_accepts_flat_chat_template_kwargs(self):
        with tempfile.TemporaryDirectory() as root:
            document = plan_document()
            document["server"]["args"]["chat_template_kwargs"] = {"enable_thinking": False}
            plan = load_remote_plan(self.write_plan(root, document), repo_root=self.repo)

        self.assertEqual(plan.document["server"]["args"]["chat_template_kwargs"], {"enable_thinking": False})

    def test_rejects_nested_chat_template_kwargs(self):
        with tempfile.TemporaryDirectory() as root:
            document = plan_document()
            document["server"]["args"]["chat_template_kwargs"] = {"nested": {"deep": 1}}
            with self.assertRaisesRegex(RemotePlanError, "chat_template_kwargs"):
                load_remote_plan(self.write_plan(root, document), repo_root=self.repo)
            document["server"]["args"]["chat_template_kwargs"] = {"enable_thinking": "false"}
            with self.assertRaisesRegex(RemotePlanError, "enable_thinking"):
                load_remote_plan(self.write_plan(root, document), repo_root=self.repo)

    def test_rejects_chat_template_kwargs_for_launchers_that_ignore_them(self):
        document = json.loads((Path(self.repo) / "plans" / "remote-mlx-fallback.json").read_text())
        document["server"]["args"]["chat_template_kwargs"] = {"enable_thinking": False}
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(RemotePlanError, "chat_template_kwargs"):
                load_remote_plan(self.write_plan(root, document), repo_root=self.repo)
        llama_on_mlx = plan_document()
        llama_on_mlx["machine"]["backend"] = "mlx"
        llama_on_mlx["server"]["args"]["chat_template_kwargs"] = {"enable_thinking": False}
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(RemotePlanError, "chat_template_kwargs"):
                load_remote_plan(self.write_plan(root, llama_on_mlx), repo_root=self.repo)

    def test_rejects_llama_batch_for_mlx_before_measurement(self):
        from bench.remote_cli import validate_requested_steps

        document = plan_document()
        document["machine"]["backend"] = "mlx"
        with self.assertRaisesRegex(ValueError, "batch"):
            validate_requested_steps(document, ["speed", "batch"])
        with self.assertRaisesRegex(ValueError, "coding"):
            validate_requested_steps(plan_document(), ["speed", "coding"])

    def test_rejects_mutable_pins_bad_hashes_and_absolute_model_file(self):
        mutations = (
            ("runtime", "revision", "main"),
            ("runtime", "sha256", "1" * 63),
            ("model", "revision", "latest"),
            ("model", "sha256", "short"),
            ("model", "files", [{"path": "/external/model.gguf", "sha256": "3" * 64, "size_bytes": 1}]),
        )
        for section, field, value in mutations:
            with self.subTest(section=section, field=field), tempfile.TemporaryDirectory() as root:
                document = plan_document()
                document[section][field] = value
                with self.assertRaises(RemotePlanError):
                    load_remote_plan(self.write_plan(root, document), repo_root=self.repo)

    def test_requires_exact_fit_matrix_and_frozen_concurrency_fixtures(self):
        with tempfile.TemporaryDirectory() as root:
            document = plan_document()
            document["fit"].pop()
            with self.assertRaisesRegex(RemotePlanError, "fit"):
                load_remote_plan(self.write_plan(root, document), repo_root=self.repo)

        with tempfile.TemporaryDirectory() as root:
            document = plan_document()
            document["coding"]["fixtures"].pop()
            with self.assertRaisesRegex(RemotePlanError, "fixtures"):
                load_remote_plan(self.write_plan(root, document), repo_root=self.repo)

    def test_accepts_opt_in_metal_residency_rows_without_changing_standard_matrix(self):
        with tempfile.TemporaryDirectory() as root:
            document = plan_document()
            document["machine"]["backend"] = "metal"
            document["fit"] = [
                {"id": "1x32k", "slots": 1, "context_tokens": 32768},
                {"id": "1x64k", "slots": 1, "context_tokens": 65536},
                {"id": "2x32k", "slots": 2, "context_tokens": 32768},
                {"id": "2x64k", "slots": 2, "context_tokens": 65536},
            ]
            load_remote_plan(self.write_plan(root, document), repo_root=self.repo)

        with tempfile.TemporaryDirectory() as root:
            document = plan_document()
            document["machine"]["backend"] = "metal"
            load_remote_plan(self.write_plan(root, document), repo_root=self.repo)

        with tempfile.TemporaryDirectory() as root:
            document = plan_document()
            document["fit"][0] = {"id": "1x32k", "slots": 1, "context_tokens": 32768}
            with self.assertRaisesRegex(RemotePlanError, "fit"):
                load_remote_plan(self.write_plan(root, document), repo_root=self.repo)

    def test_m6_residency_uses_the_prompt_15_gib_main_drive_threshold(self):
        from bench.remote_cli import minimum_mac_main_free

        standard = plan_document()
        standard["machine"]["backend"] = "metal"
        standard["fit"] = [
            {"id": "1x64k", "slots": 1, "context_tokens": 65536},
            {"id": "2x64k", "slots": 2, "context_tokens": 65536},
            {"id": "4x32k", "slots": 4, "context_tokens": 32768},
            {"id": "4x64k", "slots": 4, "context_tokens": 65536},
        ]
        residency = dict(standard, fit=[
            {"id": "1x32k", "slots": 1, "context_tokens": 32768},
            {"id": "1x64k", "slots": 1, "context_tokens": 65536},
            {"id": "2x32k", "slots": 2, "context_tokens": 32768},
            {"id": "2x64k", "slots": 2, "context_tokens": 65536},
        ])

        omlx = {
            "runtime": {"engine": "omlx"},
            "machine": {"backend": "mlx"},
            "fit": [
                {"id": "1x32k", "slots": 1, "context_tokens": 32768},
                {"id": "1x64k", "slots": 1, "context_tokens": 65536},
            ],
        }
        self.assertEqual(minimum_mac_main_free(standard), 40 * 1024 ** 3)
        self.assertEqual(minimum_mac_main_free(residency), 15 * 1024 ** 3)
        self.assertEqual(minimum_mac_main_free(omlx), 15 * 1024 ** 3)

    def test_rejects_non_public_fixture_and_wrong_limits(self):
        with tempfile.TemporaryDirectory() as root:
            document = plan_document()
            document["coding"]["fixtures"][0] = "evals/tasks/real/private-task"
            with self.assertRaisesRegex(RemotePlanError, "public Polyglot"):
                load_remote_plan(self.write_plan(root, document), repo_root=self.repo)

        with tempfile.TemporaryDirectory() as root:
            document = plan_document()
            document["server"]["port"] = 22
            with self.assertRaisesRegex(RemotePlanError, "port"):
                load_remote_plan(self.write_plan(root, document), repo_root=self.repo)

    def test_rejects_missing_schema_nested_extra_and_non_integer_values(self):
        with tempfile.TemporaryDirectory() as root:
            document = plan_document()
            del document["speed"]
            with self.assertRaisesRegex(RemotePlanError, "speed"):
                load_remote_plan(self.write_plan(root, document), repo_root=self.repo)

        with tempfile.TemporaryDirectory() as root:
            document = plan_document()
            document["machine"]["unexpected"] = True
            with self.assertRaisesRegex(RemotePlanError, "machine.unexpected"):
                load_remote_plan(self.write_plan(root, document), repo_root=self.repo)

        with tempfile.TemporaryDirectory() as root:
            document = plan_document()
            document["coding"]["attempts"] = True
            with self.assertRaisesRegex(RemotePlanError, "attempts"):
                load_remote_plan(self.write_plan(root, document), repo_root=self.repo)


class RemoteRunStateTests(unittest.TestCase):
    def test_prepare_creates_private_run_state_key_and_plan_snapshot(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as root:
            plan_path = Path(root) / "plan.json"
            plan_path.write_text(json.dumps(plan_document()))

            run = prepare_run(
                plan_path,
                output_root=Path(root) / "runs",
                host_ref="opaque-host",
                remote_root="/operator/private/run",
                repo_root=repo,
            )

            self.assertEqual(stat.S_IMODE(run.run_dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(run.key_path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE((run.run_dir / "state.json").stat().st_mode), 0o600)
            state = run.load_state()
            self.assertNotIn("api_key", state)
            self.assertEqual(state["plan_sha256"], run.plan.plan_sha256)

    def test_generation_guard_refuses_mixed_resume(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as root:
            plan_path = Path(root) / "plan.json"
            plan_path.write_text(json.dumps(plan_document()))
            run = prepare_run(
                plan_path,
                output_root=Path(root) / "runs",
                host_ref="opaque-host",
                remote_root="/operator/private/run",
                repo_root=repo,
            )
            run.set_generation({"sha256": "a" * 64})
            run.mark_step("manifest")

            self.assertIsNone(run.set_generation({"sha256": "a" * 64}))
            with self.assertRaisesRegex(RuntimeError, "generation"):
                run.set_generation({"sha256": "b" * 64})

    def test_receipt_failure_stops_the_launched_remote_server(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as root:
            plan_path = Path(root) / "plan.json"
            plan_path.write_text(json.dumps(plan_document()))
            run = prepare_run(
                plan_path,
                output_root=Path(root) / "runs",
                host_ref="opaque-host",
                remote_root="/operator/private/run",
                repo_root=repo,
            )
            paths = {"plan": "/private/plan", "key": "/private/key", "mlx_proxy": "/private/proxy"}
            with (
                mock.patch("bench.remote.install_remote_run", return_value=paths),
                mock.patch("bench.remote.stream_remote_script", return_value=b"server pid 123"),
                mock.patch("bench.remote.ssh_run", side_effect=RuntimeError("receipt unavailable")),
                mock.patch("bench.remote.stop_remote_server") as stop,
                self.assertRaisesRegex(RuntimeError, "receipt unavailable"),
            ):
                start_remote_server(run, repo_root=repo, binary="llama-server", model_root="/private/models")

            stop.assert_called_once_with(run)

    def test_reuses_selected_local_forward_port_for_resume(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as root:
            plan_path = Path(root) / "plan.json"
            plan_path.write_text(json.dumps(plan_document()))
            run = prepare_run(
                plan_path,
                output_root=Path(root) / "runs",
                host_ref="opaque-host",
                remote_root="/operator/private/run",
                repo_root=repo,
            )

            self.assertEqual(run.select_local_port(18080), 18080)
            self.assertEqual(run.select_local_port(None), 18080)
            with self.assertRaisesRegex(RuntimeError, "different local port"):
                run.select_local_port(18081)

    def test_teardown_requires_instance_volumes_and_keys_before_complete(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as root:
            plan_path = Path(root) / "plan.json"
            plan_path.write_text(json.dumps(plan_document()))
            run = prepare_run(
                plan_path,
                output_root=Path(root) / "runs",
                host_ref="opaque-host",
                remote_root="/operator/private/run",
                repo_root=repo,
            )
            for item in ("instance", "volumes"):
                confirm_teardown(run, item, receipt=f"absent-{item}", at="2026-12-06T00:00:00+00:00")
            self.assertFalse(run.teardown_complete())
            confirm_teardown(run, "keys", receipt="deleted-local-and-remote", at="2026-12-06T00:00:00+00:00")
            self.assertTrue(run.teardown_complete())


class RemoteCommandTests(unittest.TestCase):
    def test_ssh_argv_keeps_host_ref_and_remote_command_separate(self):
        argv, command = build_ssh_argv("opaque-host", ["python3", "-", "--id", "remote-r9700"])

        self.assertEqual(argv[:3], ["ssh", "-o", "BatchMode=yes"])
        self.assertIn("opaque-host", argv)
        self.assertEqual(argv[-1], command)
        self.assertIn("'opaque-host'", command) if "opaque-host" in command else None
        self.assertEqual(command, "python3 - --id remote-r9700")

    def test_ssh_port_override_keeps_host_ref_out_of_shell_text(self):
        with mock.patch.dict(os.environ, {"LOCALGAUGE_REMOTE_SSH_PORT": "2222"}):
            argv, command = build_ssh_argv("localhost", ["true"])

        self.assertIn("-p", argv)
        self.assertIn("2222", argv)
        self.assertEqual(command, "true")

    def test_rejects_shell_fragments_in_host_ref_but_not_hyphenated_aliases(self):
        for value in ("host; touch /tmp/x", "$(id)", "bad host", "-oProxyCommand=x"):
            with self.subTest(value=value), self.assertRaisesRegex(RemotePlanError, "host"):
                build_ssh_argv(value, ["true"])

        argv, command = build_ssh_argv("gpu-1.example", ["printf", "%s", "safe value"])
        self.assertEqual(argv[-2:], ["gpu-1.example", command])
        self.assertEqual(command, "printf %s 'safe value'")

    def test_host_ref_redaction_never_leaks_local_or_remote_identity(self):
        self.assertEqual(portable_host_ref("gpu-1.example"), "opaque-ssh-host")
        self.assertNotIn("gpu-1", portable_host_ref("gpu-1"))


if __name__ == "__main__":
    unittest.main()
