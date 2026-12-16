import json
import os
import shutil
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_eval_sandbox import SANDBOX_INTEGRATION_MISSING

REPO_ROOT = Path(__file__).resolve().parents[1]
PROFILE_DIR = REPO_ROOT / "profiles" / "pi-frontier"
SANDBOX = PROFILE_DIR / "sandbox.py"
WRAPPER = PROFILE_DIR / "pi-frontier"


class FrontierProfileContractTests(unittest.TestCase):
    def test_wrapper_keeps_host_auth_but_all_enabled_tools_are_sandboxed(self):
        text = WRAPPER.read_text()

        self.assertIn("--provider github-copilot", text)
        self.assertIn("--no-extensions", text)
        self.assertIn("--extension", text)
        self.assertIn("--no-skills", text)
        self.assertIn("--no-mcp", text)
        self.assertIn("--no-prompt-templates", text)
        self.assertIn("--tools read,edit,write,bash", text)
        self.assertNotIn("PI_BENCH_API_KEY", text)
        self.assertNotIn("--offline", text)

    def test_wrapper_supports_tool_free_phases_with_request_budget(self):
        text = WRAPPER.read_text()

        self.assertIn("LOCALGAUGE_FRONTIER_BUDGET_FILE", text)
        self.assertIn("LOCALGAUGE_FRONTIER_BUDGET_LIMIT", text)
        self.assertIn("PI_FRONTIER_NO_TOOLS", text)
        self.assertIn("pi_frontier_budget.cjs", text)
        self.assertIn('--require=\\"$budget_preload\\"', text)

    def test_frontier_model_defaults_are_explicit_and_overrideable(self):
        text = WRAPPER.read_text()

        self.assertIn("github-copilot/mai-code-2", text)
        self.assertIn("PI_FRONTIER_MODEL", text)

    @unittest.skipUnless(shutil.which("node"), "Node is required")
    def test_only_the_hosted_transport_hides_the_model_name_pi_adds(self):
        # Pi 1.9.1 and later name the request's model in a `model` section; a custom section replaces it.
        # CI pins an older Pi, so stub the package and pass the options that each version passes.
        model = {"id": "moon-marmot-v7", "name": "moon-marmot-v7", "provider": "localgauge-responses"}
        neutral = "The model is not named in this run."
        for hosted, given, expected in (("1", model, neutral), ("1", None, None), (None, model, None)):
            with self.subTest(hosted=hosted, named=given is not None), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                package = root / "node_modules/@earendil-works/pi-coding-agent"
                package.mkdir(parents=True)
                (package / "package.json").write_text('{"type": "module", "exports": "./index.js"}')
                (package / "index.js").write_text("".join(
                    f"export const create{tool}Tool = () => ({{}});\n" for tool in ("Bash", "Edit", "Read", "Write")))
                (root / "package.json").write_text('{"type": "module"}')
                shutil.copy(PROFILE_DIR / "sandbox-tools.ts", root)
                (root / "task").mkdir()
                env = {**os.environ, "PI_FRONTIER_STATE_DIR": str(root / "state")}
                env.pop("LOCALGAUGE_HOSTED_TRANSPORT", None)
                if hosted:
                    env["LOCALGAUGE_HOSTED_TRANSPORT"] = hosted
                script = """
import extension from "../sandbox-tools.ts";
const systemPromptOptions = { contextFiles: [], sections: {}, model: JSON.parse(process.argv[1]) ?? undefined };
extension({ registerTool() {}, on: (_name, handler) => handler({ systemPromptOptions }) });
console.log(JSON.stringify(systemPromptOptions.sections));
"""
                completed = subprocess.run(
                    ["node", "--input-type=module", "-e", script, json.dumps(given)], cwd=root / "task", env=env,
                    text=True, capture_output=True, timeout=20, check=False)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(json.loads(completed.stdout).get("model"), expected)


@unittest.skipIf(
    SANDBOX_INTEGRATION_MISSING,
    "frontier sandbox integration requires: " + ", ".join(SANDBOX_INTEGRATION_MISSING),
)
class FrontierSandboxIntegrationTests(unittest.TestCase):
    def run_sandbox(self, task: Path, state: Path, *command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "python3",
                str(SANDBOX),
                "--task-dir",
                str(task),
                "--state-dir",
                str(state),
                "--",
                *command,
            ],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )

    def test_host_home_and_credential_paths_are_unreadable_in_tool_sandbox(self):
        home_sentinel = Path.home() / f".pi-frontier-sentinel-{os.getpid()}"
        home_sentinel.write_text("host-home-secret\n")
        auth_path = Path.home() / ".pi" / "agent" / "auth.json"
        credential_path = Path.home() / ".pi" / "credentials.json"
        try:
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                task = root / "task"
                state = root / "state"
                task.mkdir()
                state.mkdir()
                command = self.run_sandbox(
                    task,
                    state,
                    "/bin/sh",
                    "-c",
                    " ".join([
                        f"! test -r {auth_path}",
                        f"&& ! test -r {credential_path}",
                        f"&& ! test -r {home_sentinel}",
                        "&& test -w /workspace",
                        "&& test -w /sandbox",
                    ]),
                )

            self.assertEqual(command.returncode, 0, command.stderr)
            self.assertTrue(home_sentinel.exists())
            self.assertFalse(credential_path.exists() and credential_path == auth_path)
        finally:
            home_sentinel.unlink(missing_ok=True)

    def test_tool_sandbox_has_no_host_or_public_network_route(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                pass
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                task = root / "task"
                state = root / "state"
                task.mkdir()
                state.mkdir()
                command = self.run_sandbox(
                    task,
                    state,
                    "python3",
                    "-c",
                    (
                        "import socket;\n"
                        f"for host,port in [('127.0.0.1',{port}),('1.1.1.1',443)]:\n"
                        " s=socket.socket(); s.settimeout(0.5)\n"
                        " try:\n  s.connect((host,port)); raise SystemExit(9)\n"
                        " except OSError: pass\n"
                        " finally: s.close()\n"
                    ),
                )
        finally:
            listener.close()

        self.assertEqual(command.returncode, 0, command.stderr)

    def test_module_cache_is_available_read_only_when_explicitly_mounted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task = root / "task"
            state = root / "state"
            module_cache = root / "go-mod"
            task.mkdir()
            state.mkdir()
            module_cache.mkdir()
            (module_cache / "probe.txt").write_text("cached dependency\n")
            completed = subprocess.run(
                [
                    "python3",
                    str(SANDBOX),
                    "--task-dir",
                    str(task),
                    "--state-dir",
                    str(state),
                    "--module-cache",
                    str(module_cache),
                    "--",
                    "/bin/sh",
                    "-c",
                    "cat /sandbox/.cache/go-mod/probe.txt && ! printf bad > /sandbox/.cache/go-mod/probe.txt",
                ],
                cwd=REPO_ROOT,
                text=True,
                capture_output=True,
                timeout=30,
                check=False,
            )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("cached dependency", completed.stdout)

    def test_module_cache_bind_cannot_follow_state_symlink_on_host(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task = root / "task"
            state = root / "state"
            module_cache = root / "go-mod"
            outside = root / "outside"
            task.mkdir()
            state.mkdir()
            module_cache.mkdir()
            outside.mkdir()
            (state / ".cache").symlink_to(outside, target_is_directory=True)
            completed = subprocess.run(
                [
                    "python3",
                    str(SANDBOX),
                    "--task-dir",
                    str(task),
                    "--state-dir",
                    str(state),
                    "--module-cache",
                    str(module_cache),
                    "--",
                    "/bin/true",
                ],
                cwd=REPO_ROOT,
                text=True,
                capture_output=True,
                timeout=30,
                check=False,
            )
            outside_created = (outside / "go-mod").exists()

        self.assertFalse(outside_created, completed.stderr)

    def test_bash_environment_does_not_inherit_host_secrets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task = root / "task"
            state = root / "state"
            task.mkdir()
            state.mkdir()
            environment = os.environ.copy()
            environment["PI_FRONTIER_TEST_SECRET"] = "not-for-the-model"
            completed = subprocess.run(
                [
                    "python3",
                    str(SANDBOX),
                    "--task-dir",
                    str(task),
                    "--state-dir",
                    str(state),
                    "--",
                    "/bin/sh",
                    "-c",
                    "test -z ${PI_FRONTIER_TEST_SECRET:-}",
                ],
                cwd=REPO_ROOT,
                env=environment,
                text=True,
                capture_output=True,
                timeout=30,
                check=False,
            )

        self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == "__main__":
    unittest.main()
