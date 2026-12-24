import importlib.util
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bench.profile import extract_max_tokens, extract_n_ctx, generate_agent_dir


def load_pi_local_installer():
    path = Path(__file__).resolve().parents[1] / "profiles" / "pi-local" / "install.py"
    spec = importlib.util.spec_from_file_location("pi_local_install", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PiLocalLauncherTests(unittest.TestCase):
    LAUNCHER = Path(__file__).resolve().parents[1] / "profiles" / "pi-local" / "pi-local"

    def launch(self, *, help_text: str, **environment: str) -> tuple[list[str], list[str]]:
        """Run the launcher with stand-in python3 and pi programs; return the arguments each one got."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stub = '#!/bin/sh\nif [ "$1" = --help ]; then echo "$HELP_TEXT"; exit; fi\nprintf "%s\\n" "$@" > "$0.args"\n'
            for name in ("python3", "pi"):
                (root / name).write_text(stub)
                (root / name).chmod(0o755)
            subprocess.run(
                ["bash", str(self.LAUNCHER), "-p", "fix it"], check=True, capture_output=True, text=True, timeout=30,
                env={"PATH": f"{root}:/usr/bin:/bin", "HOME": str(root), "HELP_TEXT": help_text,
                     "PI_LOCAL_BASE_URL": "http://127.0.0.1:50123/v1", "PI_LOCAL_MODEL": "org/model",
                     "PI_LOCAL_AGENT_DIR": "/agent", **environment},
            )
            install, pi = ((root / f"{name}.args").read_text().splitlines() for name in ("python3", "pi"))
        self.assertEqual(install[0], str(self.LAUNCHER.parent / "install.py"))
        return install[1:], pi

    def test_optional_arguments_are_left_out_when_unset(self):
        install, pi = self.launch(help_text="no such option")

        self.assertEqual(install, ["--base-url", "http://127.0.0.1:50123/v1", "--model", "org/model",
                                   "--agent-dir", "/agent", "--max-tokens", "8192"])
        self.assertEqual(pi, ["--provider", "local-llama", "--model", "org/model", "--no-extensions", "--no-skills",
                              "--no-prompt-templates", "--tools", "read,edit,write,bash", "--offline", "--no-session",
                              "-p", "fix it"])

    def test_optional_arguments_are_passed_when_set(self):
        install, pi = self.launch(help_text="  --no-mcp  Turn off MCP", PI_LOCAL_CONTEXT_WINDOW="4096",
                                  PI_LOCAL_API="openai-responses")

        self.assertEqual(install[-4:], ["--context-window", "4096", "--api", "openai-responses"])
        self.assertEqual(pi[pi.index("--no-skills") + 1], "--no-mcp")

    def test_array_expansions_are_safe_on_bash_3_2(self):
        # macOS ships bash 3.2, where "${empty[@]}" is an unbound variable under `set -u`. Newer versions
        # accept it, so running the script here can't show the problem.
        script = self.LAUNCHER.read_text()
        arrays = re.findall(r"^(\w+)=\(\)$", script, re.MULTILINE)
        self.assertTrue(arrays)
        for name in arrays:
            with self.subTest(array=name):
                guarded = '${%s[@]+"${%s[@]}"}' % (name, name)
                self.assertIn(guarded, script)
                self.assertNotIn("${%s[@]}" % name, script.replace(guarded, ""))


class PiLocalInstallerTests(unittest.TestCase):
    def run_installer_and_get_requested_url(self, model: str) -> str:
        installer = load_pi_local_installer()
        with tempfile.TemporaryDirectory() as temporary_dir:
            argv = [
                "install.py",
                "--base-url", "http://127.0.0.1:8080/v1",
                "--model", model,
                "--agent-dir", str(Path(temporary_dir) / "agent"),
            ]
            with (
                mock.patch.object(installer.sys, "argv", argv),
                mock.patch.object(installer, "validate_endpoint_transport"),
                mock.patch.object(
                    installer,
                    "get_json",
                    return_value={"default_generation_settings": {"n_ctx": 65536}},
                ) as get_json,
                mock.patch.object(installer, "generate_agent_dir"),
            ):
                self.assertEqual(installer.main(), 0)

        return get_json.call_args.args[0]

    def test_live_props_selects_the_requested_router_model(self):
        self.assertEqual(
            self.run_installer_and_get_requested_url("org/example:model"),
            "http://127.0.0.1:8080/props?model=org%2Fexample%3Amodel",
        )

    def test_without_a_model_live_props_url_stays_bare(self):
        self.assertEqual(
            self.run_installer_and_get_requested_url(""),
            "http://127.0.0.1:8080/props",
        )

    def test_forwards_runtime_sampling_params_to_generated_profile(self):
        installer = load_pi_local_installer()
        with tempfile.TemporaryDirectory() as temporary_dir:
            argv = [
                "install.py",
                "--base-url", "http://127.0.0.1:18080/v1",
                "--model", "Qwen3-8B-4bit",
                "--agent-dir", str(Path(temporary_dir) / "agent"),
            ]
            with (
                mock.patch.object(installer.sys, "argv", argv),
                mock.patch.dict(os.environ, {"PI_LOCAL_SAMPLING_PARAMS": '{"enable_thinking":false}'}),
                mock.patch.object(installer, "validate_endpoint_transport"),
                mock.patch.object(installer, "get_json", return_value={"n_ctx": 40960}),
                mock.patch.object(installer, "generate_agent_dir") as generate,
            ):
                self.assertEqual(installer.main(), 0)

        self.assertEqual(generate.call_args.kwargs["sampling_params"], {"enable_thinking": False})


class PropsParsingTests(unittest.TestCase):
    def test_reads_live_context_from_llama_props(self):
        self.assertEqual(extract_n_ctx({"default_generation_settings": {"n_ctx": 65536}}), 65536)

    def test_rejects_missing_or_invalid_context(self):
        for props in ({}, {"default_generation_settings": {"n_ctx": 0}}, {"n_ctx": "large"}):
            with self.subTest(props=props), self.assertRaises(ValueError):
                extract_n_ctx(props)


class PiLocalWrapperTests(unittest.TestCase):
    def run_with_pi_help(self, help_text: str, max_tokens: int | None = None) -> tuple[list[str], list[str]]:
        repo_root = Path(__file__).resolve().parents[1]
        wrapper = repo_root / "profiles" / "pi-local" / "pi-local"
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            (bin_dir / "python3").write_text(
                "#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > \"$FAKE_PYTHON_ARGS\"\n"
            )
            (bin_dir / "pi").write_text(
                "#!/usr/bin/env bash\n"
                "if [[ ${1:-} == --help ]]; then\n"
                "  printf '%s\\n' \"${FAKE_PI_HELP:-}\"\n"
                "  exit 0\n"
                "fi\n"
                "printf '%s\\n' \"$@\" > \"$FAKE_PI_ARGS\"\n"
            )
            for executable in (bin_dir / "python3", bin_dir / "pi"):
                executable.chmod(0o755)
            args_path = root / "args"
            installer_args_path = root / "installer-args"
            env = os.environ.copy()
            env.update({
                "FAKE_PI_HELP": help_text,
                "FAKE_PI_ARGS": str(args_path),
                "FAKE_PYTHON_ARGS": str(installer_args_path),
                "PATH": f"{bin_dir}{os.pathsep}{os.defpath}",
                "PI_LOCAL_AGENT_DIR": str(root / "agent"),
            })
            if max_tokens is not None:
                env["PI_BENCH_MAX_TOKENS"] = str(max_tokens)
            completed = subprocess.run(
                [str(wrapper), "--mode", "json", "-p", "hello"],
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            return args_path.read_text().splitlines(), installer_args_path.read_text().splitlines()

    def test_passes_no_mcp_when_pi_supports_it(self):
        pi_args, _installer_args = self.run_with_pi_help("  --no-mcp  disable MCP servers")

        self.assertIn("--no-mcp", pi_args)

    def test_omits_no_mcp_when_pi_rejects_it(self):
        pi_args, _installer_args = self.run_with_pi_help("  --offline  disable network access")

        self.assertNotIn("--no-mcp", pi_args)

    def test_forwards_runtime_max_tokens_to_profile_installer(self):
        _pi_args, installer_args = self.run_with_pi_help("--offline", max_tokens=32768)

        self.assertIn("--max-tokens", installer_args)
        self.assertEqual(installer_args[installer_args.index("--max-tokens") + 1], "32768")

    def test_failed_help_probe_stops_before_starting_pi(self):
        repo_root = Path(__file__).resolve().parents[1]
        wrapper = repo_root / "profiles" / "pi-local" / "pi-local"
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            (bin_dir / "python3").write_text("#!/usr/bin/env bash\nexit 0\n")
            (bin_dir / "pi").write_text(
                "#!/usr/bin/env bash\n"
                "if [[ ${1:-} == --help ]]; then exit 92; fi\n"
                "printf '%s\\n' \"$@\" > \"$FAKE_PI_ARGS\"\n"
            )
            for executable in (bin_dir / "python3", bin_dir / "pi"):
                executable.chmod(0o755)
            args_path = root / "args"
            env = os.environ.copy()
            env.update({
                "FAKE_PI_ARGS": str(args_path),
                "PATH": f"{bin_dir}{os.pathsep}{os.defpath}",
                "PI_LOCAL_AGENT_DIR": str(root / "agent"),
            })
            completed = subprocess.run(
                [str(wrapper)], env=env, text=True, capture_output=True, timeout=10, check=False,
            )
            launched_pi = args_path.exists()

        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("pi --help failed", completed.stderr)
        self.assertFalse(launched_pi)

    def test_help_probe_does_not_expose_capture_credential_handoff(self):
        repo_root = Path(__file__).resolve().parents[1]
        wrapper = repo_root / "profiles" / "pi-local" / "pi-local"
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            (bin_dir / "python3").write_text("#!/usr/bin/env bash\nexit 0\n")
            (bin_dir / "pi").write_text(
                "#!/usr/bin/env bash\n"
                "if [[ ${1:-} == --help ]]; then\n"
                "  if [[ -n ${PI_BENCH_TOKEN_FD:-} || -n ${NODE_OPTIONS:-} ]]; then exit 91; fi\n"
                "  printf '%s\\n' '  --no-mcp  disable MCP servers'\n"
                "  exit 0\n"
                "fi\n"
                "printf '%s\\n' \"$@\" > \"$FAKE_PI_ARGS\"\n"
            )
            for executable in (bin_dir / "python3", bin_dir / "pi"):
                executable.chmod(0o755)
            args_path = root / "args"
            env = os.environ.copy()
            env.update({
                "FAKE_PI_ARGS": str(args_path),
                "PATH": f"{bin_dir}{os.pathsep}{os.defpath}",
                "PI_LOCAL_AGENT_DIR": str(root / "agent"),
                "PI_BENCH_TOKEN_FD": "99",
                "NODE_OPTIONS": "--require=/fake-preload.cjs",
            })
            completed = subprocess.run(
                [str(wrapper)], env=env, text=True, capture_output=True, timeout=10, check=False,
            )
            actual_args = args_path.read_text().splitlines()

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--no-mcp", actual_args)


class ProfileLimitTests(unittest.TestCase):
    def test_reads_model_max_tokens_from_profile_template(self):
        repo_root = Path(__file__).resolve().parents[1]
        template = json.loads((repo_root / "profiles" / "pi-local" / "templates" / "models.json.template").read_text())

        self.assertEqual(extract_max_tokens(template), 8192)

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
            self.assertEqual(extract_max_tokens(models), 8192)

    def test_generates_request_sampling_params_without_changing_defaults(self):
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary_dir:
            agent_dir = Path(temporary_dir) / "agent"
            generate_agent_dir(
                repo_root / "profiles" / "pi-local" / "templates",
                agent_dir,
                base_url="http://127.0.0.1:18080/v1",
                model="Qwen3-8B-4bit",
                context_window=40960,
                sampling_params={"enable_thinking": False},
            )

            model = json.loads((agent_dir / "models.json").read_text())["providers"]["local-llama"]["models"][0]

        self.assertEqual(model["samplingParams"], {"enable_thinking": False})

    def test_generates_the_requested_profile_max_tokens(self):
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary_dir:
            agent_dir = Path(temporary_dir) / "agent"
            generate_agent_dir(
                repo_root / "profiles" / "pi-local" / "templates",
                agent_dir,
                base_url="http://127.0.0.1:8080/v1",
                model="example/model",
                context_window=65536,
                max_tokens=32768,
            )

            models = json.loads((agent_dir / "models.json").read_text())

        self.assertEqual(extract_max_tokens(models), 32768)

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
