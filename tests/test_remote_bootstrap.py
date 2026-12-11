import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.remote.bootstrap import (
    BootstrapError,
    bootstrap,
    build_bootstrap_receipt,
    model_downloads,
    parse_mlx_lock,
    select_runtime_pin,
    validate_plan_pin,
    verify_file,
)


class BootstrapPinTests(unittest.TestCase):
    def plan(self, backend="cuda"):
        return {
            "schema_version": 1,
            "id": "fixture-remote",
            "machine": {"id": "fixture-host", "class": "GPU", "backend": backend},
            "runtime": {
                "engine": "mlx-lm" if backend == "mlx" else "llama.cpp",
                "build": "0.32.2" if backend == "mlx" else "b13034",
                "revision": "93e6d4a6447b3080861985947f0820e76fcb957d" if backend == "mlx" else "04a0341f21138bd25e19bc04ecfd4df38dd0866f",
                "sha256": "5c0991248cfff5872503d74f466d2532dd8cb7fb3670cb9be7a06d7305dadc04" if backend == "mlx" else select_runtime_pin(backend, "x86_64")["sha256"],
                **({"executable_sha256": select_runtime_pin(backend, "x86_64")["executable_sha256"]} if backend != "mlx" else {}),
                "source": "prebuilt",
            },
            "model": {
                "repository": "example/public-model",
                "revision": "a" * 40,
                "files": [{
                    "path": "weights/model.safetensors",
                    "sha256": "b" * 64,
                    "size_bytes": 123,
                }],
            },
            "server": {"port": 8081, "model_alias": "fixture-model", "args": {}},
        }

    def test_pins_official_llama_backend_assets_and_mlx_wheel(self):
        expected = {
            "cuda": "572e68fff0b18ab136dc9d6b2f2862a9598bc24fc4a0af247e256a4d172d79b9",
            "rocm": "fecc5213ce6b5d1652dc5f06f5549972bbe315f0c778f38f4b677ffd87328616",
            "vulkan": "731606b4b6f69a09ee698ce810d52245e53e49f7c1973bec5a33b12682dae0e5",
            "metal": "495d4fc50cd3f0c7e55f87edd4e42cc456f593355f7364f8d3869224b3322f45",
        }
        for backend, digest in expected.items():
            with self.subTest(backend=backend):
                pin = select_runtime_pin(backend, "arm64" if backend == "metal" else "x86_64")
                self.assertEqual(pin["sha256"], digest)
                self.assertNotIn("latest", pin["url"])
                self.assertRegex(pin.get("executable_sha256", ""), r"^[0-9a-f]{64}$")
                if backend == "rocm":
                    self.assertEqual(pin["executable_sha256"], "ac0a9125316f23a52e4bf115ec17411f7248f9548c937f2c31ee149eba2e2205")
        mlx = select_runtime_pin("mlx", "arm64")
        self.assertEqual(mlx["version"], "0.32.2")
        self.assertEqual(mlx["sha256"], "5c0991248cfff5872503d74f466d2532dd8cb7fb3670cb9be7a06d7305dadc04")

    def test_mlx_runtime_dependency_lock_is_complete_and_hashed(self):
        path = Path(__file__).resolve().parents[1] / "scripts" / "remote" / "mlx-0.32.2-requirements.txt"
        packages = parse_mlx_lock(path)

        self.assertGreater(len(packages), 30)
        self.assertEqual(packages["mlx-lm"], "0.32.2")
        self.assertEqual(packages["mlx"], "0.32.5")
        for line in path.read_text().splitlines():
            if line and not line.startswith("#"):
                self.assertIn(" --hash=sha256=", line)

    def test_rejects_plan_pin_mismatch_and_secret_or_mutable_paths(self):
        plan = self.plan()
        plan["runtime"]["revision"] = "f" * 40
        with self.assertRaisesRegex(BootstrapError, "revision"):
            validate_plan_pin(plan, select_runtime_pin("cuda", "x86_64"))

        plan = self.plan()
        plan["model"]["repository"] = "private/model"
        downloads = model_downloads(plan)
        self.assertEqual(downloads[0]["url"], "https://huggingface.co/private/model/resolve/" + "a" * 40 + "/weights/model.safetensors")
        self.assertNotIn("token=", downloads[0]["url"])

    def test_m6_plans_use_exact_hugging_face_repository_paths(self):
        expected = {
            "plans/remote-m6-qwen3-8b-q4-k-m.json": "Qwen3-8B-Q4_K_M.gguf",
            "plans/remote-m6-qwen3-14b-q4-k-m.json": "Qwen3-14B-Q4_K_M.gguf",
            "plans/remote-m6-inkling-2-mini-q3-k-xl.json": "Inkling-2-Mini-UD-Q3_K_XL.gguf",
            "plans/remote-m6-qwen3.8-27b-ud-iq3-xxs.json": "Qwen3.8-27B-UD-IQ3_XXS.gguf",
            "plans/remote-m6-minicpm5-15b-a2.5b-q4-k-m.json": "MiniCPM5-15B-A2.5B-Q4_K_M.gguf",
            "plans/remote-m6-nanbeige4.3-3b-q8-0.json": "Nanbeige4.3-3B-Q8_0.gguf",
        }
        root = Path(__file__).resolve().parents[1]
        for relative, filename in expected.items():
            with self.subTest(plan=relative):
                plan = json.loads((root / relative).read_text())
                downloads = model_downloads(plan)
                self.assertEqual(downloads[0]["path"], filename)
                self.assertTrue(downloads[0]["url"].endswith("/" + filename))

    def test_omlx_default_model_directory_uses_the_served_alias(self):
        plan = self.plan("mlx")
        plan["runtime"] = {
            "engine": "omlx",
            "build": "0.8.5",
            "revision": "318f6c65e1ba74772233e67b0c0e1b094f5ba96c",
            "sha256": "31e217f4b90f3902066298c1f9e03b3f7213b31051259c25a3061a5ed0477698",
            "source": "prebuilt",
        }
        plan["server"]["model_alias"] = "Qwen3-8B-4bit"
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "plan.json"
            path.write_text(json.dumps(plan))
            with mock.patch("scripts.remote.bootstrap.platform.machine", return_value="arm64"):
                receipt = bootstrap(path, Path(root) / "bootstrap", dry_run=True)

        self.assertEqual(receipt["model_destination"], "<private-root>/Qwen3-8B-4bit")

    def test_builds_resume_download_manifest_without_private_paths(self):
        plan = self.plan("mlx")
        runtime = select_runtime_pin("mlx", "arm64")
        receipt = build_bootstrap_receipt(plan, runtime, model_root="/private/run/models", runtime_root="/private/run/runtime")
        serialized = json.dumps(receipt, sort_keys=True)

        self.assertIn("<private-root>", serialized)
        self.assertNotIn("/private/run", serialized)
        self.assertEqual(receipt["runtime"]["version"], "0.32.2")
        self.assertEqual(receipt["model"][0]["size_bytes"], 123)
        self.assertTrue(receipt["resume"])

    def test_verify_file_checks_real_bytes_and_size(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "asset"
            path.write_bytes(b"portable model")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()

            self.assertEqual(verify_file(path, digest, len(path.read_bytes())), digest)
            with self.assertRaisesRegex(BootstrapError, "SHA-256"):
                verify_file(path, "0" * 64, len(path.read_bytes()))
            with self.assertRaisesRegex(BootstrapError, "size"):
                verify_file(path, digest, 2)

    def test_safe_extraction_allows_internal_symlinks_but_not_escaping_links(self):
        from scripts.remote.bootstrap import safe_extract_tar

        with tempfile.TemporaryDirectory() as root:
            archive = Path(root) / "links.tar.gz"
            with tarfile.open(archive, "w:gz") as stream:
                data = b"library"
                target = tarfile.TarInfo("package/lib.so.1")
                target.size = len(data)
                stream.addfile(target, io.BytesIO(data))
                link = tarfile.TarInfo("package/lib.so")
                link.type = tarfile.SYMTYPE
                link.linkname = "lib.so.1"
                stream.addfile(link)
            destination = Path(root) / "destination"
            safe_extract_tar(archive, destination)
            self.assertTrue((destination / "package" / "lib.so").is_symlink())

            escaping = Path(root) / "escaping.tar.gz"
            with tarfile.open(escaping, "w:gz") as stream:
                link = tarfile.TarInfo("package/lib.so")
                link.type = tarfile.SYMTYPE
                link.linkname = "../../outside"
                stream.addfile(link)
            with self.assertRaisesRegex(BootstrapError, "archive member"):
                safe_extract_tar(escaping, Path(root) / "other")

    def test_safe_extraction_refuses_archive_traversal(self):
        from scripts.remote.bootstrap import safe_extract_tar

        with tempfile.TemporaryDirectory() as root:
            archive = Path(root) / "bad.tar.gz"
            with tarfile.open(archive, "w:gz") as stream:
                data = b"escape"
                info = tarfile.TarInfo("../outside")
                info.size = len(data)
                stream.addfile(info, io.BytesIO(data))
            destination = Path(root) / "destination"
            destination.mkdir()

            with self.assertRaisesRegex(BootstrapError, "archive member"):
                safe_extract_tar(archive, destination)

    def test_download_resume_requests_only_remaining_range(self):
        from scripts.remote.bootstrap import download_file

        class Response:
            status = 206
            headers = {"Content-Length": "2"}

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, size=-1):
                if not getattr(self, "done", False):
                    self.done = True
                    return b"cd"
                return b""

        with tempfile.TemporaryDirectory() as root, mock.patch("scripts.remote.bootstrap.urlopen") as opener:
            target = Path(root) / "file"
            target.write_bytes(b"ab")
            opener.return_value = Response()
            digest = hashlib.sha256(b"abcd").hexdigest()

            verify = download_file("https://example.invalid/file", target, digest, 4)

        self.assertEqual(verify, digest)
        request = opener.call_args.args[0]
        self.assertEqual(request.get_header("Range"), "bytes=2-")


if __name__ == "__main__":
    unittest.main()
