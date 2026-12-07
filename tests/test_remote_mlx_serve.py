import json
import tempfile
import unittest
from pathlib import Path

from scripts.remote.serve_mlx import build_mlx_commands, portable_receipt, wait_for_services


class MlxServeTests(unittest.TestCase):
    def test_binds_both_internal_server_and_authenticated_frontend_to_loopback(self):
        plan = {
            "server": {"port": 8080, "model_alias": "mlx-model", "args": {"ctx_size": 32768, "parallel": 4}},
        }
        commands = build_mlx_commands(
            plan,
            python=Path("/private/mlx-venv/bin/python"),
            proxy_script=Path("/private/mlx_auth_proxy.py"),
            model_root=Path("/private/models"),
            api_key_file=Path("/private/api-key"),
            upstream_port=18081,
        )

        self.assertIn("--host", commands["mlx"])
        self.assertEqual(commands["mlx"][commands["mlx"].index("--host") + 1], "127.0.0.1")
        self.assertEqual(commands["proxy"][commands["proxy"].index("--listen-port") + 1], "8080")
        self.assertEqual(commands["mlx"][commands["mlx"].index("--decode-concurrency") + 1], "4")
        self.assertEqual(commands["proxy"][commands["proxy"].index("--slots") + 1], "4")
        self.assertIn("--api-key-file", commands["proxy"])
        self.assertNotIn("secret", " ".join(commands["proxy"]))

    def test_refuses_mlx_child_that_exits_before_health(self):
        class Process:
            def poll(self):
                return 9

        with self.assertRaisesRegex(RuntimeError, "MLX child exited"):
            wait_for_services([Process()], probe=lambda: None, timeout=0.1, poll_interval=0.01)

    def test_receipt_redacts_private_paths_and_never_contains_key_bytes(self):
        receipt = portable_receipt(
            [{"name": "mlx", "pid": 1}, {"name": "proxy", "pid": 2}],
            key="super-secret",
            commands={
                "mlx": ["/private/python", "-m", "mlx_lm.server", "--model", "/private/model"],
                "proxy": ["/private/python", "/private/proxy.py", "--api-key-file", "/private/api-key"],
            },
        )
        serialized = json.dumps(receipt)

        self.assertNotIn("super-secret", serialized)
        self.assertNotIn("/private", serialized)
        self.assertIn("mlx_lm.server", serialized)


if __name__ == "__main__":
    unittest.main()
