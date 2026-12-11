import hashlib
import tempfile
import unittest
from pathlib import Path

from scripts.remote.serve import build_llama_server_argv, portable_command


class RemoteServeTests(unittest.TestCase):
    def plan(self):
        return {
            "runtime": {"executable_sha256": None},
            "model": {"files": [{"path": "UD/model-00001-of-00002.gguf", "sha256": "1" * 64, "size_bytes": 1}]},
            "server": {
                "port": 18080,
                "model_alias": "portable-model",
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
        }

    def test_builds_loopback_authenticated_server_command(self):
        argv = build_llama_server_argv(
            self.plan(),
            binary=Path("/private/runtime/llama-server"),
            model_root=Path("/private/models"),
            api_key="secret-key",
        )

        self.assertIn("--host", argv)
        self.assertEqual(argv[argv.index("--host") + 1], "127.0.0.1")
        self.assertEqual(argv[argv.index("--port") + 1], "18080")
        self.assertEqual(argv[argv.index("--api-key") + 1], "secret-key")
        self.assertNotIn("100.64", " ".join(argv))

    def test_chat_template_kwargs_are_serialized_into_argv(self):
        plan = self.plan()
        plan["server"]["args"]["chat_template_kwargs"] = {"enable_thinking": False}
        argv = build_llama_server_argv(
            plan,
            binary=Path("/private/runtime/llama-server"),
            model_root=Path("/private/models"),
            api_key="secret-key",
        )

        self.assertIn("--chat-template-kwargs", argv)
        self.assertEqual(argv[argv.index("--chat-template-kwargs") + 1], '{"enable_thinking":false}')

    def test_plan_without_chat_template_kwargs_omits_the_flag(self):
        argv = build_llama_server_argv(
            self.plan(),
            binary=Path("/private/runtime/llama-server"),
            model_root=Path("/private/models"),
            api_key="secret-key",
        )

        self.assertNotIn("--chat-template-kwargs", argv)

    def test_portable_command_redacts_paths_and_key_without_changing_flags(self):
        argv = build_llama_server_argv(
            self.plan(),
            binary=Path("/private/runtime/llama-server"),
            model_root=Path("/private/models"),
            api_key="secret-key",
        )
        command = portable_command(argv, api_key="secret-key")

        self.assertNotIn("secret-key", command)
        self.assertNotIn("/private", command)
        self.assertIn("--host 127.0.0.1", command)
        self.assertIn("--parallel 2", command)
        self.assertIn("[REDACTED]", command)

    def test_launch_identity_verifies_binary_and_first_model_shard(self):
        from scripts.remote.serve import verify_launch_artifacts

        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            binary = root / "llama-server"
            model = root / "UD" / "model-00001-of-00002.gguf"
            binary.write_bytes(b"binary")
            model.parent.mkdir()
            model.write_bytes(b"model")
            plan = self.plan()
            plan["runtime"]["executable_sha256"] = hashlib.sha256(b"binary").hexdigest()
            plan["model"]["files"][0]["sha256"] = hashlib.sha256(b"model").hexdigest()
            plan["model"]["files"][0]["size_bytes"] = 5
            second = root / "model-2.gguf"
            second.write_bytes(b"more")
            plan["model"]["files"].append({
                "path": "model-2.gguf",
                "sha256": hashlib.sha256(b"more").hexdigest(),
                "size_bytes": 4,
            })

            identity = verify_launch_artifacts(plan, binary, root)
            self.assertEqual(identity["binary_sha256"], plan["runtime"]["executable_sha256"])
            self.assertEqual(len(identity["model_shards"]), 2)
            model.write_bytes(b"wrong")
            with self.assertRaisesRegex(ValueError, "model"):
                verify_launch_artifacts(plan, binary, root)

    def test_rejects_positive_mtp_instead_of_silently_dropping_it(self):
        plan = self.plan()
        plan["server"]["args"]["mtp"] = 1

        with self.assertRaisesRegex(ValueError, "MTP"):
            build_llama_server_argv(plan, Path("llama-server"), Path("models"), "secret")

    def test_refuses_non_loopback_plan_or_missing_model(self):
        plan = self.plan()
        plan["server"]["host"] = "0.0.0.0"
        with self.assertRaisesRegex(ValueError, "loopback"):
            build_llama_server_argv(plan, Path("llama-server"), Path("models"), "secret")

        plan = self.plan()
        with self.assertRaisesRegex(ValueError, "model"):
            build_llama_server_argv(plan, Path("llama-server"), Path("models"), "secret", require_files=True)


if __name__ == "__main__":
    unittest.main()
