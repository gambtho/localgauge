import argparse
import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from scripts.remote.serve_mlx import build_mlx_commands, launch, portable_receipt, wait_for_services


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

    def test_receipt_write_failure_rolls_back_both_process_groups(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            plan = root / "plan.json"
            plan.write_text(json.dumps({"server": {"port": 8080, "model_alias": "mlx-model", "args": {"ctx_size": 32768}}}))
            key = root / "api-key"
            key.write_text("secret")
            key.chmod(0o600)
            receipt_dir = root / "receipt-as-directory"
            receipt_dir.mkdir()
            args = argparse.Namespace(
                plan=plan, python=Path("python"), proxy_script=root / "proxy.py", model_root=root,
                api_key_file=key, upstream_port=18081, mlx_log=root / "mlx.log", proxy_log=root / "proxy.log",
                pid_file=root / "pids.json", receipt=receipt_dir,
            )
            handles = [mock.Mock(pid=10), mock.Mock(pid=11)]
            with mock.patch("scripts.remote.serve_mlx.subprocess.Popen", side_effect=handles), mock.patch("scripts.remote.serve_mlx.wait_for_services"), mock.patch("scripts.remote.serve_mlx.os.killpg") as kill:
                with self.assertRaises(OSError):
                    launch(args)

            self.assertEqual([call.args[0] for call in kill.call_args_list], [10, 11])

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
