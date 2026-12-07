import tempfile
import unittest
from pathlib import Path

from scripts.remote.serve import build_llama_server_argv, portable_command


class RemoteServeTests(unittest.TestCase):
    def plan(self):
        return {
            "model": {"files": [{"path": "UD/model-00001-of-00002.gguf"}]},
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
