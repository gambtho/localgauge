import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from bench.remote import RemotePlanError, load_remote_plan
from scripts.remote.bootstrap import OMLX_PIN, select_runtime_pin, validate_plan_pin
from scripts.remote.serve_omlx import build_omlx_command, portable_receipt
from tests.test_remote_benchmark import FIXTURES, plan_document


class OmlxPlanTests(unittest.TestCase):
    def omlx_plan(self):
        document = plan_document()
        document["id"] = "m6-qwen3-8b-omlx-c1"
        document["machine"] = {
            "id": "apple-m6-mac-mini-24gb",
            "class": "Apple M6 24 GiB unified memory",
            "backend": "mlx",
        }
        document["runtime"] = {
            "engine": "omlx",
            "adapter": "omlx-v1",
            "build": "0.8.5",
            "revision": OMLX_PIN["revision"],
            "sha256": OMLX_PIN["sha256"],
            "source": "prebuilt",
        }
        document["server"] = {
            "port": 18080,
            "model_alias": "Qwen3-8B-4bit",
            "args": {"parallel": 1, "ctx_size": 32768, "max_concurrent_requests": 1},
        }
        document["fit"] = [
            {"id": "1x32k", "slots": 1, "context_tokens": 32768},
            {"id": "1x64k", "slots": 1, "context_tokens": 65536},
        ]
        document["speed"]["batch_streams"] = [1]
        document["coding"]["concurrency"] = [1]
        document["coding"]["fixtures"] = list(FIXTURES)
        return document

    def test_loads_omlx_c1_plan_but_refuses_c2_shape(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            path = root / "plan.json"
            path.write_text(json.dumps(self.omlx_plan()))
            plan = load_remote_plan(path, repo_root=Path(__file__).resolve().parents[1])
            self.assertEqual(plan.document["runtime"]["engine"], "omlx")
            self.assertEqual(plan.document["coding"]["concurrency"], [1])

            invalid = self.omlx_plan()
            invalid["coding"]["concurrency"] = [1, 2]
            path.write_text(json.dumps(invalid))
            with self.assertRaisesRegex(RemotePlanError, "C1"):
                load_remote_plan(path, repo_root=Path(__file__).resolve().parents[1])

    def test_omlx_runtime_pin_is_exact_and_revision_verified(self):
        pin = select_runtime_pin("mlx", "arm64", engine="omlx")
        self.assertEqual(pin["engine"], "omlx")
        self.assertEqual(pin["version"], "0.8.5")
        self.assertEqual(pin["revision"], "318f6c65e1ba74772233e67b0c0e1b094f5ba96c")
        self.assertEqual(pin["sha256"], "31e217f4b90f3902066298c1f9e03b3f7213b31051259c25a3061a5ed0477698")
        self.assertEqual(pin["size_bytes"], 41769123)
        validate_plan_pin(self.omlx_plan(), pin)

    def test_omlx_lock_records_hash_verified_dependency_set(self):
        lock = Path(__file__).resolve().parents[1] / "scripts" / "remote" / "omlx-0.8.5-requirements.txt"
        digest = hashlib.sha256(lock.read_bytes()).hexdigest()

        self.assertEqual(digest, OMLX_PIN["dependency_lock_sha256"])
        self.assertIn("omlx @ https://github.com/jundot/omlx/releases/download/v0.8.5/", lock.read_text())
        self.assertIn("mlx==0.32.5", lock.read_text())
        self.assertIn("mlx-lm @ git+https://github.com/ml-explore/mlx-lm@0d4d3d04f8ab7ce4a51e7209e8615755a48ba94d", lock.read_text())


class OmlxLauncherTests(unittest.TestCase):
    def test_builds_one_headless_loopback_c1_process_without_key_in_argv(self):
        plan = {
            "server": {
                "port": 18080,
                "model_alias": "Qwen3-8B-4bit",
                "args": {"parallel": 1, "max_concurrent_requests": 1},
            },
        }
        command = build_omlx_command(
            plan,
            python=Path("/private/venv/bin/python"),
            model_root=Path("/private/models"),
            base_path=Path("/private/omlx-base"),
        )

        self.assertEqual(command[:4], [
            "/private/venv/bin/python", "-m", "omlx.cli", "serve",
        ])
        self.assertEqual(command[command.index("--host") + 1], "127.0.0.1")
        self.assertEqual(command[command.index("--port") + 1], "18080")
        self.assertEqual(command[command.index("--max-concurrent-requests") + 1], "1")
        self.assertIn("--headless", command)
        self.assertNotIn("--no-cache", command)
        self.assertEqual(
            command[command.index("--paged-ssd-cache-max-size") + 1],
            "10GB",
        )
        self.assertEqual(command[command.index("--hot-cache-max-size") + 1], "2GB")
        self.assertNotIn("--api-key", command)
        self.assertNotIn("secret", " ".join(command))

    def test_portable_receipt_redacts_private_paths_and_key(self):
        receipt = portable_receipt(
            process={"name": "omlx", "pid": 123},
            key="super-secret",
            command=[
                "/private/python", "-m", "omlx.cli", "serve",
                "--model-dir", "/private/models", "--base-path", "/private/base",
            ],
        )
        text = json.dumps(receipt, sort_keys=True)
        self.assertNotIn("/private", text)
        self.assertNotIn("super-secret", text)
        self.assertIn("omlx.cli", text)


if __name__ == "__main__":
    unittest.main()
