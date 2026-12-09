import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bench.remote import RemotePlanError, load_remote_plan, prepare_run
from bench.remote_cli import _manifest, run_private, validate_requested_steps
from scripts.remote.bootstrap import OMLX_PIN, _python311, select_runtime_pin, validate_plan_pin
from scripts.remote.serve_omlx import build_omlx_command, portable_receipt, prepare_pid_file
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

            missing_adapter = self.omlx_plan()
            missing_adapter["runtime"].pop("adapter")
            path.write_text(json.dumps(missing_adapter))
            with self.assertRaisesRegex(RemotePlanError, "adapter.*required"):
                load_remote_plan(path, repo_root=Path(__file__).resolve().parents[1])

            llama_mismatch = self.omlx_plan()
            llama_mismatch["runtime"] = dict(plan_document()["runtime"], adapter="omlx-v1")
            path.write_text(json.dumps(llama_mismatch))
            with self.assertRaisesRegex(RemotePlanError, "non-oMLX"):
                load_remote_plan(path, repo_root=Path(__file__).resolve().parents[1])

            stock_invalid = self.omlx_plan()
            stock_invalid["runtime"] = {
                "engine": "mlx-lm",
                "adapter": "mlx-lm-v1",
                "build": "0.32.2",
                "revision": "9" * 40,
                "sha256": "8" * 64,
                "source": "prebuilt",
            }
            path.write_text(json.dumps(stock_invalid))
            with self.assertRaisesRegex(RemotePlanError, "adapter is unsupported"):
                load_remote_plan(path, repo_root=Path(__file__).resolve().parents[1])

    def test_omlx_accepts_the_default_manifest_step(self):
        validate_requested_steps(self.omlx_plan(), ["manifest", "speed", "interference"])

    def test_manifest_only_stops_before_starting_a_server(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            plan_path = root / "plan.json"
            plan_path.write_text(json.dumps(self.omlx_plan()))
            run = prepare_run(
                plan_path,
                output_root=root / "runs",
                host_ref="opaque-host",
                remote_root="/external/remote-run",
                repo_root=Path(__file__).resolve().parents[1],
            )
            manifest = {
                "disk_free_bytes": 20 * 1024 ** 3,
                "remote_root_disk_free_bytes": 30 * 1024 ** 3,
            }
            with mock.patch("bench.remote_cli._manifest", return_value=manifest), \
                    mock.patch("bench.remote_cli.collect_private_run") as collect, \
                    mock.patch("bench.remote_cli.start_remote_server") as start:
                run_private(
                    run=run,
                    repo_root=Path(__file__).resolve().parents[1],
                    server_binary="python",
                    model_root="/external/model",
                    local_port=None,
                    steps=["manifest"],
                    coding_released=False,
                )

        collect.assert_called_once_with(run)
        start.assert_not_called()

    def test_manifest_measures_the_external_remote_root_separately(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            plan_path = root / "plan.json"
            plan_path.write_text(json.dumps(self.omlx_plan()))
            run = prepare_run(
                plan_path,
                output_root=root / "runs",
                host_ref="opaque-host",
                remote_root="/external/remote-run",
                repo_root=Path(__file__).resolve().parents[1],
            )
            probes = [
                json.dumps({"disk_free_bytes": 20 * 1024 ** 3}).encode(),
                json.dumps({"disk_free_bytes": 30 * 1024 ** 3}).encode(),
            ]
            with mock.patch("bench.remote_cli.stream_remote_script", side_effect=probes), \
                    mock.patch("bench.remote_cli.ssh_run") as ssh:
                manifest = _manifest(run, repo_root=Path(__file__).resolve().parents[1])

        self.assertEqual(manifest["remote_root_disk_free_bytes"], 30 * 1024 ** 3)
        self.assertEqual(manifest["remote_root_disk_path"], "/external/remote-run")
        ssh.assert_called_once_with("opaque-host", ["mkdir", "-p", "/external/remote-run"])

    def test_omlx_runtime_pin_is_exact_and_revision_verified(self):
        pin = select_runtime_pin("mlx", "arm64", engine="omlx")
        self.assertEqual(pin["engine"], "omlx")
        self.assertEqual(pin["version"], "0.8.5")
        self.assertEqual(pin["revision"], "318f6c65e1ba74772233e67b0c0e1b094f5ba96c")
        self.assertEqual(pin["sha256"], "31e217f4b90f3902066298c1f9e03b3f7213b31051259c25a3061a5ed0477698")
        self.assertEqual(pin["size_bytes"], 41769123)
        validate_plan_pin(self.omlx_plan(), pin)

    def test_omlx_bootstrap_selects_an_explicit_python_311_interpreter(self):
        with mock.patch("scripts.remote.bootstrap.sys.executable", "/python3.13"), \
                mock.patch("scripts.remote.bootstrap._python_version", side_effect=lambda path: (3, 13) if str(path) == "/python3.13" else (3, 11)), \
                mock.patch("scripts.remote.bootstrap.shutil.which", return_value="/private/python3.11"):
            self.assertEqual(_python311(), Path("/private/python3.11"))

    def test_omlx_lock_records_hash_verified_dependency_set(self):
        lock = Path(__file__).resolve().parents[1] / "scripts" / "remote" / "omlx-0.8.5-requirements.txt"
        digest = hashlib.sha256(lock.read_bytes()).hexdigest()

        self.assertEqual(digest, OMLX_PIN["dependency_lock_sha256"])
        self.assertIn("omlx @ https://github.com/jundot/omlx/releases/download/v0.8.5/", lock.read_text())
        self.assertIn("mlx==0.32.5", lock.read_text())
        self.assertIn("mlx-lm @ git+https://github.com/ml-explore/mlx-lm@0d4d3d04f8ab7ce4a51e7209e8615755a48ba94d", lock.read_text())


class OmlxLauncherTests(unittest.TestCase):
    def test_preserves_pid_record_while_its_process_is_live(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "server.pid"
            path.write_text('[{"name":"omlx","pid":123}]\n')
            with mock.patch("scripts.remote.serve_omlx.os.kill"):
                with self.assertRaisesRegex(RuntimeError, "live oMLX process"):
                    prepare_pid_file(path)

            self.assertEqual(json.loads(path.read_text())[0]["pid"], 123)

    def test_removes_pid_record_only_after_its_process_exits(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "server.pid"
            path.write_text('[{"name":"omlx","pid":123}]\n')
            with mock.patch("scripts.remote.serve_omlx.os.kill", side_effect=ProcessLookupError):
                prepare_pid_file(path)

            self.assertFalse(path.exists())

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
            model_root=Path("/private/models/Qwen3-8B-4bit"),
            base_path=Path("/private/omlx-base"),
        )

        self.assertEqual(command[:4], [
            "/private/venv/bin/python", "-m", "omlx.cli", "serve",
        ])
        self.assertEqual(command[command.index("--host") + 1], "127.0.0.1")
        self.assertEqual(command[command.index("--port") + 1], "18080")
        self.assertEqual(command[command.index("--max-concurrent-requests") + 1], "1")
        self.assertEqual(
            command[command.index("--model-dir") + 1],
            "/private/models/Qwen3-8B-4bit",
        )
        self.assertIn("--headless", command)
        self.assertNotIn("--no-cache", command)
        self.assertEqual(
            command[command.index("--paged-ssd-cache-max-size") + 1],
            "10GB",
        )
        self.assertEqual(command[command.index("--hot-cache-max-size") + 1], "2GB")
        self.assertNotIn("--api-key", command)
        self.assertNotIn("secret", " ".join(command))

    def test_rejects_model_directory_whose_name_does_not_match_alias(self):
        plan = {
            "server": {
                "port": 18080,
                "model_alias": "Qwen3-8B-4bit",
                "args": {"parallel": 1, "max_concurrent_requests": 1},
            },
        }
        with self.assertRaisesRegex(ValueError, "directory name"):
            build_omlx_command(
                plan,
                python=Path("python"),
                model_root=Path("/private/models/apple-m6-mac-mini-24gb"),
                base_path=Path("/private/base"),
            )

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
