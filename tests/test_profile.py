import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bench.profile import extract_max_tokens, extract_n_ctx, generate_agent_dir


class PropsParsingTests(unittest.TestCase):
    def test_reads_live_context_from_llama_props(self):
        self.assertEqual(extract_n_ctx({"default_generation_settings": {"n_ctx": 65536}}), 65536)

    def test_rejects_missing_or_invalid_context(self):
        for props in ({}, {"default_generation_settings": {"n_ctx": 0}}, {"n_ctx": "large"}):
            with self.subTest(props=props), self.assertRaises(ValueError):
                extract_n_ctx(props)


class ProfileLimitTests(unittest.TestCase):
    def test_reads_model_max_tokens_from_profile_template(self):
        repo_root = Path(__file__).resolve().parents[1]
        template = json.loads((repo_root / "profiles" / "pi-local" / "templates" / "models.json.template").read_text())

        self.assertEqual(extract_max_tokens(template), 32768)

    def test_rejects_missing_or_invalid_model_max_tokens(self):
        for document in ({}, {"providers": {"local-llama": {"models": [{"maxTokens": 0}]}}}):
            with self.subTest(document=document), self.assertRaises(ValueError):
                extract_max_tokens(document)


class ProfileGenerationTests(unittest.TestCase):
    def test_generates_only_the_local_provider_and_keeps_compaction_on(self):
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary_dir:
            agent_dir = Path(temporary_dir) / "agent"
            generate_agent_dir(
                repo_root / "profiles" / "pi-local" / "templates",
                agent_dir,
                base_url="http://127.0.0.1:8080/v1",
                model="example/model",
                context_window=65536,
            )

            models = json.loads((agent_dir / "models.json").read_text())
            settings = json.loads((agent_dir / "settings.json").read_text())

            self.assertEqual(set(models["providers"]), {"local-llama"})
            self.assertEqual(models["providers"]["local-llama"]["apiKey"], "$PI_LOCAL_API_KEY")
            model = models["providers"]["local-llama"]["models"][0]
            self.assertEqual(model["id"], "example/model")
            self.assertEqual(model["contextWindow"], 65536)
            self.assertTrue(settings["compaction"]["enabled"])
            self.assertEqual(settings["httpIdleTimeoutMs"], 0)
            self.assertEqual({path.name for path in agent_dir.iterdir()}, {"models.json", "settings.json"})

    def test_preserves_known_files_created_by_pi_on_repeated_generation(self):
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary_dir:
            agent_dir = Path(temporary_dir) / "agent"
            args = {
                "base_url": "http://127.0.0.1:8080/v1",
                "model": "example/model",
                "context_window": 65536,
            }
            generate_agent_dir(repo_root / "profiles" / "pi-local" / "templates", agent_dir, **args)
            (agent_dir / "auth.json").write_text("{}\n")
            (agent_dir / "models-store.json").write_text("{}\n")
            (agent_dir / "trust.json").write_text("{}\n")

            generate_agent_dir(repo_root / "profiles" / "pi-local" / "templates", agent_dir, **args)

            self.assertEqual((agent_dir / "auth.json").read_text(), "{}\n")
            self.assertEqual((agent_dir / "models-store.json").read_text(), "{}\n")
            self.assertEqual((agent_dir / "trust.json").read_text(), "{}\n")

    def test_refuses_direct_normal_agent_directory(self):
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary_dir:
            normal_agent = Path(temporary_dir) / ".pi" / "agent"
            normal_agent.mkdir(parents=True)
            (normal_agent / "models.json").write_text("sentinel")
            with (
                mock.patch.dict("os.environ", {"PI_CODING_AGENT_DIR": str(normal_agent)}),
                self.assertRaisesRegex(RuntimeError, "normal Pi agent directory"),
            ):
                generate_agent_dir(
                    repo_root / "profiles" / "pi-local" / "templates",
                    normal_agent,
                    base_url="http://127.0.0.1:8080/v1",
                    model="example/model",
                    context_window=65536,
                )

            self.assertEqual((normal_agent / "models.json").read_text(), "sentinel")

    def test_refuses_symlinked_agent_directory(self):
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            target = root / "target"
            target.mkdir()
            (target / "models.json").write_text("sentinel")
            linked = root / "linked-agent"
            linked.symlink_to(target, target_is_directory=True)

            with self.assertRaisesRegex(RuntimeError, "symlink"):
                generate_agent_dir(
                    repo_root / "profiles" / "pi-local" / "templates",
                    linked,
                    base_url="http://127.0.0.1:8080/v1",
                    model="example/model",
                    context_window=65536,
                )

            self.assertEqual((target / "models.json").read_text(), "sentinel")

    def test_refuses_symlinked_managed_config_files(self):
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            agent_dir = root / "agent"
            target = root / "normal-models.json"
            agent_dir.mkdir()
            target.write_text("sentinel")
            (agent_dir / "models.json").symlink_to(target)

            with self.assertRaisesRegex(RuntimeError, "symlink"):
                generate_agent_dir(
                    repo_root / "profiles" / "pi-local" / "templates",
                    agent_dir,
                    base_url="http://127.0.0.1:8080/v1",
                    model="example/model",
                    context_window=65536,
                )

            self.assertEqual(target.read_text(), "sentinel")


if __name__ == "__main__":
    unittest.main()
