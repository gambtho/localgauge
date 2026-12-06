import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from bench.remote import (
    RemotePlanError,
    build_ssh_argv,
    load_remote_plan,
    portable_host_ref,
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
            "fixtures": FIXTURES,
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


class RemoteCommandTests(unittest.TestCase):
    def test_ssh_argv_keeps_host_ref_and_remote_command_separate(self):
        argv, command = build_ssh_argv("opaque-host", ["python3", "-", "--id", "remote-r9700"])

        self.assertEqual(argv[:3], ["ssh", "-o", "BatchMode=yes"])
        self.assertIn("opaque-host", argv)
        self.assertEqual(argv[-1], command)
        self.assertIn("'opaque-host'", command) if "opaque-host" in command else None
        self.assertEqual(command, "python3 - --id remote-r9700")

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
