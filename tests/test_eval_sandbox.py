import importlib.util
import json
import os
import shutil
import socket
import subprocess
import tempfile
import types
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from evals.capture_proxy import RecordingProxy
from evals.real_tasks import RealTaskManifest
from evals.run_frontier_task import _prepare_task, _solver_environment
from evals.run_task import pi_local_environment
from evals.sandbox import (
    OfflineSandboxPaths,
    SandboxPaths,
    build_bwrap_command,
    build_offline_bwrap_command,
    plan_offline_verifier,
    plan_solver,
)
from evals.task import prepare_attempt
from tests.toolfixtures import ToolTree

REPO_ROOT = Path(__file__).resolve().parents[1]
VERIFIER_PATHS = (
    "tasks/real/bugfix-intelligence-json/hidden.patch",
    "tasks/real/bugfix-intelligence-json/reference.patch",
    "tasks/real/review-config-default-port/task.json",
    "tasks/real/testgen-intelligence-json/mutant.patch",
    "routes/implement.json",
)


def fixture_solver_command(
    root: Path, bwrap: Path, inner_command: list[str], *, local_profile: bool = False,
) -> list[str]:
    task = prepare_attempt(REPO_ROOT / "evals/tasks/go-bugfix-01", root / "task")
    state = root / "state"
    state.mkdir()
    unused_runtime = root / "unused-runtime"
    unused_runtime.mkdir()
    # The probe uses system Python, the real profile and bench, but no Pi or Go.
    paths = SandboxPaths(
        bwrap=bwrap,
        profile_dir=REPO_ROOT / "profiles/pi-local",
        bench_dir=REPO_ROOT / "bench",
        pi_release=unused_runtime,
        node_root=unused_runtime,
        go_root=unused_runtime,
        python_root=unused_runtime,
    )
    return build_bwrap_command(
        paths, task_dir=task, state_dir=state, inner_command=inner_command, local_profile=local_profile,
    )


def missing_sandbox_integration_requirements() -> list[str]:
    missing = [
        name
        for name in ("bwrap", "node", "go", "python3", "pytest")
        if not shutil.which(name)
    ]
    if importlib.util.find_spec("pluggy") is None:
        missing.append("pluggy")
    pi_override = os.environ.get("PI_EVAL_PI_RELEASE")
    if pi_override:
        if not Path(pi_override).is_dir():
            missing.append("PI_EVAL_PI_RELEASE")
    else:
        install_root = Path.home() / ".pi" / "agent" / "install"
        current_version = install_root / "current-version"
        if not current_version.is_file():
            missing.append("Pi release metadata")
        else:
            try:
                release_version = current_version.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeError):
                missing.append("Pi release metadata")
            else:
                release = install_root / "releases" / release_version
                if not release.is_dir():
                    missing.append("Pi release")
    return missing


SANDBOX_INTEGRATION_MISSING = missing_sandbox_integration_requirements()


def fake_pytest_spec(name: str):
    """Stand in for an installed pytest so path checks run where pytest is absent, as in CI."""
    return types.SimpleNamespace(origin=f"/opt/test-packages/{name}/__init__.py",
                                 submodule_search_locations=[f"/opt/test-packages/{name}"])


class SandboxCommandTests(unittest.TestCase):
    def test_unreadable_pi_release_metadata_is_reported_as_missing(self):
        with mock.patch.dict(os.environ, {"PI_EVAL_PI_RELEASE": ""}), \
             mock.patch("tests.test_eval_sandbox.shutil.which", return_value="/test/tool"), \
             mock.patch("pathlib.Path.is_file", return_value=True), \
             mock.patch("pathlib.Path.read_text", side_effect=OSError("unreadable")):
            missing = missing_sandbox_integration_requirements()

        self.assertIn("Pi release metadata", missing)

    def test_refuses_missing_tool_binaries_instead_of_mounting_working_directory(self):
        def missing_go_or_node(name: str):
            return "/usr/bin/bwrap" if name == "bwrap" else None

        with mock.patch("evals.sandbox.shutil.which", side_effect=missing_go_or_node):
            with self.assertRaisesRegex(RuntimeError, "node executable"):
                SandboxPaths.from_repo(Path(__file__).resolve().parents[1])

    def test_mismatched_python_and_pytest_roots_explain_the_fix(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            tree = ToolTree(Path(temporary_dir))
            (tree.bin / "pytest").unlink()
            other = tree.root / "other" / "bin"
            other.mkdir(parents=True)
            (other / "pytest").write_text("")
            tree.tools["pytest"] = str(other / "pytest")
            with mock.patch("evals.sandbox.shutil.which", side_effect=tree.which), \
                 mock.patch("evals.sandbox.probe_python", side_effect=tree.probe), \
                 mock.patch("evals.sandbox.Path.home", return_value=tree.home), \
                 mock.patch.dict(os.environ, tree.environ, clear=True):
                with self.assertRaises(RuntimeError) as raised:
                    SandboxPaths.from_repo(REPO_ROOT)

        message = str(raised.exception)
        self.assertIn("python3 and pytest must come from the same install root", message)
        self.assertIn(str(tree.bin / "python3.14"), message)
        self.assertIn(str(other / "pytest"), message)
        self.assertIn("python3 -m pip install pytest", message)
        self.assertIn("first on PATH", message)
        self.assertIn("virtual environment", message)

    def test_missing_pi_release_metadata_explains_the_fix(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            tree = ToolTree(Path(temporary_dir))
            home = tree.home
            with mock.patch("evals.sandbox.shutil.which", side_effect=tree.which), \
                 mock.patch("evals.sandbox.probe_python", side_effect=tree.probe), \
                 mock.patch("evals.sandbox.Path.home", return_value=home), \
                 mock.patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(RuntimeError) as raised:
                    SandboxPaths.from_repo(Path(__file__).resolve().parents[1])

        message = str(raised.exception)
        self.assertIn("Pi release was not found at", message)
        self.assertIn(str(home / ".pi" / "agent" / "install" / "current-version"), message)
        self.assertIn("npm install -g", message)
        self.assertIn("https://pi.dev/install.sh", message)
        self.assertIn("PI_EVAL_PI_RELEASE", message)
        self.assertIn("npm install --prefix DIR --ignore-scripts @earendil-works/pi-coding-agent@1.10.0", message)

    def test_adds_network_and_read_only_dependency_cache_mounts(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            paths = SandboxPaths(
                bwrap=Path("/test/bwrap"),
                profile_dir=root / "profile",
                bench_dir=root / "bench",
                pi_release=root / "pi",
                node_root=root / "node",
                go_root=root / "go",
                python_root=root / "python",
            )
            task = root / "task"
            state = root / "state"
            cache = root / "cache"
            task.mkdir()
            state.mkdir()
            cache.mkdir()

            command = build_bwrap_command(
                paths,
                task_dir=task,
                state_dir=state,
                inner_command=["go", "test", "./..."],
                network_isolated=True,
                read_only_binds=((cache, "/sandbox/.cache/go-mod"),),
            )

        self.assertIn("--unshare-net", command)
        bind = command.index(str(cache))
        self.assertEqual(command[bind - 1], "--ro-bind")
        self.assertEqual(command[bind + 1], "/sandbox/.cache/go-mod")

    def test_solver_command_does_not_mount_verifier_data(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            command = fixture_solver_command(Path(temporary_dir), Path("bwrap"), ["true"])

        verifier_root = REPO_ROOT / "evals"
        for index, option in enumerate(command[:command.index("--")]):
            if option not in {"--bind", "--ro-bind"}:
                continue
            source, destination = map(Path, command[index + 1:index + 3])
            self.assertFalse(verifier_root.is_relative_to(source), f"Verifier data mounted at {destination}")
            self.assertFalse(source.is_relative_to(verifier_root), f"Verifier data mounted at {destination}")
            self.assertFalse(destination.is_relative_to("/opt/model/evals"), f"Unexpected bind at {destination}")

    def test_offline_paths_refuse_to_mount_the_host_home(self):
        home = Path("/" + "home" + "/example")
        def tools(name: str):
            return {"bwrap": "/usr/bin/bwrap", "go": str(home / "bin" / "go")}.get(name)

        with mock.patch("evals.sandbox.shutil.which", side_effect=tools), \
             mock.patch("evals.sandbox.Path.home", return_value=home):
            with self.assertRaisesRegex(RuntimeError, "host home directory"):
                OfflineSandboxPaths.from_host()

    def test_offline_paths_do_not_require_node_or_pi(self):
        def offline_tools(name: str):
            return {"bwrap": "/usr/bin/bwrap", "go": "/usr/local/go/bin/go"}.get(name)

        with mock.patch("evals.sandbox.shutil.which", side_effect=offline_tools):
            paths = OfflineSandboxPaths.from_host()

        self.assertEqual(paths.bwrap, Path("/usr/bin/bwrap"))
        self.assertEqual(paths.go_root, Path("/usr/local/go"))

    def test_builds_clear_environment_with_only_required_writable_mounts(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            paths = SandboxPaths(
                bwrap=Path("/test/bwrap"),
                profile_dir=root / "profile",
                bench_dir=root / "bench",
                pi_release=root / "pi",
                node_root=root / "node",
                go_root=root / "go",
                python_root=root / "python",
            )
            task = root / "task"
            state = root / "state"
            task.mkdir()
            state.mkdir()

            command = build_bwrap_command(
                paths,
                task_dir=task,
                state_dir=state,
                inner_command=["/opt/model/profiles/pi-local/pi-local", "--mode", "json", "-p", "fix it"],
                extra_env={"PI_BENCH_CACHE_PROMPT": "false", "EXAMPLE": "value"},
            )

        text = command
        self.assertEqual(text[1], "--unshare-user")
        self.assertIn("--unshare-pid", text)
        self.assertTrue(text[0].endswith("/bwrap"))
        self.assertIn("--clearenv", text)
        self.assertIn("--unshare-net", text)
        self.assertIn("--bind", text)
        self.assertIn("--ro-bind", text)
        mount_destinations = [
            text[index + 2]
            for index, argument in enumerate(text)
            if argument in {"--bind", "--ro-bind"}
        ]
        self.assertFalse(any(destination == str(Path.home()) or destination.startswith(str(Path.home()) + "/") for destination in mount_destinations))
        self.assertEqual(text[text.index("--setenv") + 1:text.index("--setenv") + 3], ["HOME", "/sandbox"])
        self.assertIn("GOTOOLCHAIN", text)
        self.assertIn("local", text)
        self.assertIn("GOFLAGS", text)
        self.assertIn("-mod=mod", text)
        self.assertIn("GOPROXY", text)
        self.assertIn("off", text)
        self.assertIn("PYTEST_ADDOPTS", text)
        self.assertIn("-p no:cacheprovider", text)
        self.assertIn("PI_BENCH_CACHE_PROMPT", text)
        self.assertEqual(text[-5:], [
            "/opt/model/profiles/pi-local/pi-local", "--mode", "json", "-p", "fix it",
        ])


class SandboxArgumentTests(unittest.TestCase):
    """Pin whole Bubblewrap commands, with a made-up host root so they don't depend on this machine."""

    maxDiff = None

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for name in ("task", "state", "cache", "socket", "host/usr/lib/python3/dist-packages",
                     "host/bin", "host/lib", "host/lib64"):
            (self.root / name).mkdir(parents=True)
        self.socket = self.root / "socket" / "proxy.sock"
        self.socket.touch()
        host = mock.patch("evals.sandbox.HOST_ROOT", self.root / "host")
        host.start()
        self.addCleanup(host.stop)

    def system_mounts(self, *names: str) -> list[str]:
        mounts = []
        for name in names:
            mounts += ["--ro-bind", f"{self.root}/host/{name}", f"/{name}"]
            if name == "usr":
                mounts += ["--tmpfs", "/usr/lib/python3/dist-packages",
                           "--remount-ro", "/usr/lib/python3/dist-packages"]
        return mounts

    def solver_paths(self) -> SandboxPaths:
        return SandboxPaths(
            bwrap=Path("/test/bwrap"), profile_dir=Path("/repo/profiles/pi-local"), bench_dir=Path("/repo/bench"),
            pi_release=Path("/test/pi"), node_root=Path("/test/node"), go_root=Path("/test/go"),
            python_root=Path("/test/python"), python_test_packages=(Path("/test/site/pytest"),),
        )

    def solver_command(self, **options) -> list[str]:
        return build_bwrap_command(
            self.solver_paths(), task_dir=self.root / "task", state_dir=self.root / "state", inner_command=["pi-local", "-p", "fix it"],
            **options,
        )

    def offline_command(self, **options) -> list[str]:
        return build_offline_bwrap_command(
            OfflineSandboxPaths(bwrap=Path("/test/bwrap"), go_root=Path("/test/go")),
            task_dir=self.root / "task", state_dir=self.root / "state", module_cache=self.root / "cache",
            inner_command=["go", "test", "./..."], **options,
        )

    def expected_solver_command(self, *system: str) -> list[str]:
        bench = str(REPO_ROOT / "bench")
        return [
            "/test/bwrap", "--unshare-user", "--uid", "65534", "--gid", "65534", "--disable-userns",
            "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--hostname", "sandbox", "--unshare-net",
            "--new-session", "--die-with-parent", "--clearenv",
            "--dir", "/home", "--dir", "/sandbox", "--dir", "/opt", "--dir", "/run",
            "--ro-bind", f"{bench}/empty", "/etc/hostname",
            "--ro-bind", f"{bench}/empty", "/etc/machine-id",
            "--ro-bind", f"{bench}/sandbox.passwd", "/etc/passwd",
            "--ro-bind", f"{bench}/sandbox.group", "/etc/group",
            *self.system_mounts(*system),
            "--ro-bind", "/test/go", "/opt/go",
            "--ro-bind", "/test/pi", "/opt/pi",
            "--ro-bind", "/test/node", "/opt/node",
            "--ro-bind", "/test/python", "/opt/python",
            "--ro-bind", "/test/site/pytest", "/opt/python-deps/pytest",
            "--ro-bind", "/repo/profiles/pi-local", "/opt/model/profiles/pi-local",
            "--ro-bind", "/repo/bench/__init__.py", "/opt/model/bench/__init__.py",
            "--ro-bind", "/repo/bench/http.py", "/opt/model/bench/http.py",
            "--ro-bind", "/repo/bench/profile.py", "/opt/model/bench/profile.py",
            "--ro-bind", "/repo/bench/inference_bridge.py", "/opt/model/bench/inference_bridge.py",
            "--bind", f"{self.root}/task", "/workspace",
            "--bind", f"{self.root}/state", "/sandbox",
            "--tmpfs", "/tmp", "--dir", "/proc", "--dev", "/dev", "--chdir", "/workspace",
            "--ro-bind", f"{self.root}/socket", "/run/model-inference",
            "--setenv", "HOME", "/sandbox",
            "--setenv", "PATH",
            "/opt/pi/node_modules/.bin:/opt/node/bin:/opt/go/bin:/opt/python/bin:/usr/bin:/bin",
            "--setenv", "LANG", "C.UTF-8",
            "--setenv", "LC_ALL", "C.UTF-8",
            "--setenv", "TMPDIR", "/tmp",
            "--setenv", "XDG_CACHE_HOME", "/sandbox/.cache",
            "--setenv", "XDG_CONFIG_HOME", "/sandbox/.config",
            "--setenv", "XDG_DATA_HOME", "/sandbox/.local/share",
            "--setenv", "XDG_RUNTIME_DIR", "/sandbox/.runtime",
            "--setenv", "PI_LOCAL_AGENT_DIR", "/sandbox/.pi-local/agent",
            "--setenv", "GOROOT", "/opt/go",
            "--setenv", "GOTOOLCHAIN", "local",
            "--setenv", "GOFLAGS", "-mod=mod",
            "--setenv", "GOPROXY", "off",
            "--setenv", "GOCACHE", "/sandbox/.cache/go-build",
            "--setenv", "GOMODCACHE", "/sandbox/.cache/go-mod",
            "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
            "--setenv", "PYTEST_ADDOPTS", "-p no:cacheprovider",
            "--setenv", "PYTHONPATH", "/opt/python-deps",
            "--", "/usr/bin/python3", "/opt/model/bench/inference_bridge.py",
            "--socket", "/run/model-inference/proxy.sock", "--port", "50123", "--",
            "pi-local", "-p", "fix it",
        ]

    def expected_offline_command(self, *system: str) -> list[str]:
        return [
            "/test/bwrap", "--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-net",
            "--new-session", "--die-with-parent", "--clearenv",
            "--dir", "/home", "--dir", "/sandbox", "--dir", "/opt",
            "--ro-bind", "/etc", "/etc",
            *self.system_mounts(*system),
            "--ro-bind", "/test/go", "/opt/go",
            "--ro-bind", f"{self.root}/task", "/workspace",
            "--bind", f"{self.root}/state", "/sandbox",
            "--ro-bind", f"{self.root}/cache", "/sandbox/.cache/go-mod",
            "--tmpfs", "/tmp", "--proc", "/proc", "--dev", "/dev", "--chdir", "/workspace",
            "--setenv", "HOME", "/sandbox",
            "--setenv", "PATH", "/opt/go/bin:/usr/bin:/bin",
            "--setenv", "LANG", "C.UTF-8",
            "--setenv", "LC_ALL", "C.UTF-8",
            "--setenv", "TMPDIR", "/tmp",
            "--setenv", "XDG_CACHE_HOME", "/sandbox/.cache",
            "--setenv", "GOTOOLCHAIN", "local",
            "--setenv", "GOFLAGS", "-mod=mod",
            "--setenv", "GOPROXY", "off",
            "--setenv", "GOCACHE", "/sandbox/.cache/go-build",
            "--setenv", "GOMODCACHE", "/sandbox/.cache/go-mod",
            "--", "go", "test", "./...",
        ]

    def test_solver_command_on_a_usual_linux_host(self):
        command = self.solver_command(inference_socket=self.socket, inference_port=50123)

        self.assertEqual(command, self.expected_solver_command("usr", "bin", "lib", "lib64"))

    def test_offline_command_on_a_usual_linux_host(self):
        self.assertEqual(self.offline_command(), self.expected_offline_command("usr", "bin", "lib", "lib64"))

    def test_commands_leave_out_lib64_where_the_host_has_none(self):
        (self.root / "host" / "lib64").rmdir()

        self.assertEqual(self.solver_command(inference_socket=self.socket, inference_port=50123),
                         self.expected_solver_command("usr", "bin", "lib"))
        self.assertEqual(self.offline_command(), self.expected_offline_command("usr", "bin", "lib"))

    def replaced(self, command: list[str], old: list[str], new: list[str]) -> list[str]:
        """Swap one run of arguments, which must appear exactly once."""
        starts = [index for index in range(len(command)) if command[index:index + len(old)] == old]
        self.assertEqual(len(starts), 1, old)
        return command[:starts[0]] + new + command[starts[0] + len(old):]

    def expected_tool_command(self) -> list[str]:
        """The solver sandbox with no model access and no local profile, which is the default."""
        command = self.expected_solver_command("usr", "bin", "lib", "lib64")
        for source, target in (
            ("/repo/profiles/pi-local", "/opt/model/profiles/pi-local"),
            *((f"/repo/bench/{name}", f"/opt/model/bench/{name}")
              for name in ("__init__.py", "http.py", "profile.py", "inference_bridge.py")),
            (f"{self.root}/socket", "/run/model-inference"),
        ):
            command = self.replaced(command, ["--ro-bind", source, target], [])
        return self.replaced(command, [
            "/usr/bin/python3", "/opt/model/bench/inference_bridge.py",
            "--socket", "/run/model-inference/proxy.sock", "--port", "50123", "--",
        ], [])

    def test_fixture_verifier_command_mounts_the_task_read_only(self):
        expected = self.replaced(self.expected_tool_command(), ["--bind", f"{self.root}/task", "/workspace"],
                                 ["--ro-bind", f"{self.root}/task", "/workspace"])

        self.assertEqual(self.solver_command(task_read_only=True), expected)

    def test_tool_command_with_a_module_cache_and_without_pytest(self):
        expected = self.replaced(self.expected_tool_command(),
                                 ["--ro-bind", "/test/site/pytest", "/opt/python-deps/pytest"], [])
        state = ["--bind", f"{self.root}/state", "/sandbox"]
        expected = self.replaced(expected, state, [
            *state, "--dir", "/sandbox/.cache", "--dir", "/sandbox/.cache/go-mod",
            "--ro-bind", f"{self.root}/cache", "/sandbox/.cache/go-mod",
        ])

        self.assertEqual(self.solver_command(
            include_pytest=False, read_only_binds=((self.root / "cache", "/sandbox/.cache/go-mod"),),
        ), expected)

    def test_read_only_bind_outside_the_state_folder_makes_no_folders(self):
        state = ["--bind", f"{self.root}/state", "/sandbox"]
        expected = self.replaced(self.expected_tool_command(), state,
                                 [*state, "--ro-bind", f"{self.root}/cache", "/opt/data"])

        self.assertEqual(self.solver_command(read_only_binds=((self.root / "cache", "/opt/data"),)), expected)

    def test_solver_environment_overrides_keep_their_place_and_mount_the_capture_preload(self):
        preload = "--require=/opt/model/bench/pi_fetch_capture.cjs"
        expected = self.expected_solver_command("usr", "bin", "lib", "lib64")
        bridge = ["--ro-bind", "/repo/bench/inference_bridge.py", "/opt/model/bench/inference_bridge.py"]
        expected = self.replaced(expected, bridge, [
            *bridge, "--ro-bind", "/repo/bench/pi_fetch_capture.cjs", "/opt/model/bench/pi_fetch_capture.cjs"])
        expected = self.replaced(expected, ["--setenv", "GOPROXY", "off"], ["--setenv", "GOPROXY", "direct"])
        python_path = ["--setenv", "PYTHONPATH", "/opt/python-deps"]
        expected = self.replaced(expected, python_path, [*python_path, "--setenv", "NODE_OPTIONS", preload])

        self.assertEqual(self.solver_command(
            inference_socket=self.socket, inference_port=50123,
            extra_env={"NODE_OPTIONS": preload, "GOPROXY": "direct"},
        ), expected)

    def test_feedback_command_without_the_solver_toolchain(self):
        expected = self.expected_tool_command()
        for source, target in (("/test/pi", "/opt/pi"), ("/test/node", "/opt/node"), ("/test/python", "/opt/python"),
                               ("/test/site/pytest", "/opt/python-deps/pytest")):
            expected = self.replaced(expected, ["--ro-bind", source, target], [])
        expected = self.replaced(expected, ["--setenv", "PYTHONPATH", "/opt/python-deps"], [])
        expected = self.replaced(
            expected, ["/opt/pi/node_modules/.bin:/opt/node/bin:/opt/go/bin:/opt/python/bin:/usr/bin:/bin"],
            ["/opt/go/bin:/usr/bin:/bin"])

        self.assertEqual(build_bwrap_command(
            OfflineSandboxPaths(bwrap=Path("/test/bwrap"), go_root=Path("/test/go")),
            task_dir=self.root / "task", state_dir=self.root / "state", inner_command=["pi-local", "-p", "fix it"],
        ), expected)

    def test_commands_share_the_host_network_only_when_asked(self):
        self.assertEqual(self.solver_command(network_isolated=False),
                         self.replaced(self.expected_tool_command(), ["--unshare-net"], []))
        self.assertEqual(
            self.offline_command(network_isolated=False),
            self.replaced(self.expected_offline_command("usr", "bin", "lib", "lib64"), ["--unshare-net"], []))

    def test_plans_account_for_every_sandbox_path_they_use(self):
        """A renderer that cannot remap paths must be able to find the host path behind each name."""
        folders = {"task_dir": self.root / "task", "state_dir": self.root / "state"}
        preload = "/opt/model/bench/pi_fetch_capture.cjs"
        plans = {
            "solver": plan_solver(
                self.solver_paths(), **folders, inner_command=["/opt/model/profiles/pi-local/pi-local", "-p", "fix it"],
                extra_env=pi_local_environment(model="fixture", context_window=4096, max_tokens=512, inherited={}),
                read_only_binds=((self.root / "cache", "/sandbox/.cache/go-mod"),),
                inference_socket=self.socket, inference_port=50123,
            ),
            "verifier": plan_offline_verifier(
                OfflineSandboxPaths(bwrap=Path("/test/bwrap"), go_root=Path("/test/go")), **folders,
                module_cache=self.root / "cache", inner_command=["go", "test", "./..."],
            ),
        }
        for name, plan in plans.items():
            used = {plan.workdir, *(path for mount in plan.mounts for path in mount.masked)}
            if plan.command[0].startswith("/"):
                used.add(plan.command[0])
            for value in plan.environment.values():
                parts = value.removeprefix("--require=").split(":")
                if all(part.startswith("/") for part in parts):
                    used.update(parts)
            targets = [Path(mount.target) for mount in plan.mounts] + [Path(plan.temp_dir), Path("/dev")]
            unexplained = {path for path in used if not any(
                Path(path).is_relative_to(target) or target.is_relative_to(path) for target in targets)}
            with self.subTest(plan=name):
                self.assertEqual(unexplained, set())
                self.assertEqual(plan.environment["TMPDIR"], plan.temp_dir)
                self.assertEqual({mount.source for mount in plan.mounts if mount.writable},
                                 {folders["state_dir"]} | ({folders["task_dir"]} if name == "solver" else set()))
        self.assertIn(preload, {mount.target for mount in plans["solver"].mounts})
        self.assertEqual(plans["solver"].bridge.port, 50123)

    def test_refuses_an_inference_socket_without_a_bridge_port(self):
        with self.assertRaisesRegex(ValueError, "inference_port"):
            self.solver_command(inference_socket=self.socket)


class SandboxIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("MODEL_REAL_TASK_CACHE"), "requires the offline real-task cache")
    @unittest.skipIf(SANDBOX_INTEGRATION_MISSING, "requires the sandbox toolchain")
    def test_real_solver_mount_inventory(self):
        cache = Path(os.environ["MODEL_REAL_TASK_CACHE"])
        modcache = "/sandbox/.cache/go-mod"
        selected = "github.com/prometheus/client_golang@v1.24.1"
        unrelated = "github.com/prometheus/client_golang@v1.23.2"
        self.assertTrue((cache / "go-mod" / selected).is_dir())
        self.assertTrue((cache / "go-mod" / unrelated).is_dir())
        probe = """
import grp, importlib.util, json, os, pwd, sys
from pathlib import Path

def readable_children(root):
    return sorted(p.name for p in root.iterdir() if os.access(p, os.R_OK)) if root.is_dir() else []

def neutral_identity():
    try:
        user, group = pwd.getpwuid(os.getuid()), grp.getgrgid(os.getgid())
        return (user.pw_name == group.gr_name == 'sandbox' and user.pw_dir == '/sandbox'
                and [record.pw_name for record in pwd.getpwall()] == ['sandbox']
                and [record.gr_name for record in grp.getgrall()] == ['sandbox'])
    except KeyError:
        return False

package = sys.argv[4]
os.chdir('/tmp')
package_paths = []
if package:
    # Check source directly: vendored copies need not be on Python's import path.
    for root in ('/usr', '/lib', '/lib64', '/bin', '/opt'):
        for directory, _, files in os.walk(root):
            path = Path(directory)
            if path.name == package and '__init__.py' in files:
                package_paths.append(str(path / '__init__.py'))
            if package == 'packaging' and path.name == '_bundled':
                package_paths.extend(str(path / name) for name in files if name.endswith('.whl'))
    if importlib.util.find_spec(package) is not None:
        package_paths.append('importable outside the workspace')
mountinfo_paths = list(Path('/proc').glob('[0-9]*/mountinfo'))
mountinfo_paths.extend(Path('/proc', p, 'mountinfo') for p in ('self', 'thread-self'))
print(json.dumps({
    'package_paths': package_paths,
    'has_mountinfo': any(os.access(path, os.R_OK) for path in mountinfo_paths),
    'neutral_identity': neutral_identity(),
    'paths': {p: readable_children(Path(p)) for p in ('/', '/etc', '/opt/model', '/opt/model/bench', sys.argv[1])},
    'has_cache': Path(sys.argv[1]).exists(),
    'cache_is_read_only': Path(sys.argv[1]).is_dir() and bool(os.statvfs(sys.argv[1]).f_flag & os.ST_RDONLY),
    'selected': os.access(Path(sys.argv[1]) / sys.argv[2], os.R_OK),
    'unrelated': os.access(Path(sys.argv[1]) / sys.argv[3], os.R_OK),
    'unrelated_zip': os.access(Path(sys.argv[1]) / 'cache/download/github.com/prometheus/client_golang/@v/v1.23.2.zip', os.R_OK),
    'empty_identity_files': all(Path('/etc', n).is_file() and Path('/etc', n).stat().st_size == 0
                                for n in ('hostname', 'machine-id')),
}))
"""
        for slug, package in (("bugfix-intelligence-json", ""), ("click-runner-context", "click"),
                              ("packaging-syntax-details", "packaging")):
            manifest = RealTaskManifest.load(REPO_ROOT / "evals/tasks/real" / slug / "task.json")
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                _, attempt, shared_cache = _prepare_task(manifest.path, manifest, root / "task", cache)
                state = root / "state"
                env = _solver_environment(attempt, state, shared_cache, include_pytest=False)
                command = [
                    "python3", str(REPO_ROOT / "profiles/pi-frontier/sandbox.py"),
                    "--task-dir", str(attempt), "--state-dir", str(state),
                ]
                if "PI_FRONTIER_MODULE_CACHE" in env:
                    command.extend(("--module-cache", env["PI_FRONTIER_MODULE_CACHE"]))
                if env.get("PI_FRONTIER_STDLIB_ONLY") == "1":
                    command.append("--stdlib-only")
                command.extend(("--", "python3", "-c", probe, modcache, selected, unrelated, package))
                completed = subprocess.run(command, text=True, capture_output=True, timeout=30, check=True)
            inventory = json.loads(completed.stdout)
            with self.subTest(task=slug, exposure="host config"):
                self.assertEqual(set(inventory["paths"]["/etc"]) - {"passwd", "group"},
                                 {"hostname", "machine-id"}, inventory)
                self.assertTrue(inventory["empty_identity_files"], inventory)
            with self.subTest(task=slug, exposure="host identity"):
                self.assertTrue(inventory["neutral_identity"], inventory)
            with self.subTest(task=slug, exposure="mount sources"):
                self.assertFalse(inventory["has_mountinfo"], inventory)
            if package:
                with self.subTest(task=slug, exposure="upstream Python package"):
                    self.assertEqual(inventory["package_paths"], [], inventory)
            with self.subTest(task=slug, exposure="harness"):
                self.assertEqual(inventory["paths"]["/opt/model/bench"], [], inventory)
                self.assertEqual(inventory["paths"]["/opt/model"], [], inventory)
            with self.subTest(task=slug, exposure="shared cache"):
                if manifest.runtime.language == "go":
                    self.assertTrue(inventory["selected"], inventory)
                    self.assertTrue(inventory["cache_is_read_only"], inventory)
                    self.assertFalse(inventory["unrelated"], inventory)
                    self.assertFalse(inventory["unrelated_zip"], inventory)
                else:
                    self.assertFalse(inventory["has_cache"], inventory)

    @unittest.skipUnless(shutil.which("bwrap"), "bwrap is required")
    def test_solver_cannot_read_verifier_data(self):
        verifier_root = REPO_ROOT / "evals"
        for relative in VERIFIER_PATHS:
            self.assertTrue((verifier_root / relative).is_file())
        probe = (
            "import os, sys\n"
            "assert os.access('/workspace/TASK.md', os.R_OK), 'solver fixture is missing'\n"
            "readable = [path for path in sys.argv[1:] if os.access(path, os.R_OK)]\n"
            "assert not readable, f'verifier data is readable: {readable}'\n"
        )
        with tempfile.TemporaryDirectory() as temporary_dir:
            command = fixture_solver_command(
                Path(temporary_dir),
                Path(shutil.which("bwrap")),
                ["/usr/bin/python3", "-c", probe, "/opt/model/evals", *(
                    str(root / relative)
                    for root in (Path("/opt/model/evals"), verifier_root)
                    for relative in VERIFIER_PATHS
                )],
            )
            completed = subprocess.run(command, text=True, capture_output=True, timeout=30, check=False)

        self.assertEqual(completed.returncode, 0, completed.stderr)

    @unittest.skipUnless(shutil.which("bwrap"), "bwrap is required")
    def test_local_profile_installs_inside_solver_sandbox(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            command = fixture_solver_command(
                root,
                Path(shutil.which("bwrap")),
                [
                    "/usr/bin/python3", "/opt/model/profiles/pi-local/install.py",
                    "--base-url", "http://127.0.0.1:8080/v1", "--model", "fixture-model",
                    "--agent-dir", "/sandbox/agent", "--context-window", "65536",
                ],
                local_profile=True,
            )
            completed = subprocess.run(command, text=True, capture_output=True, timeout=30, check=False)

            self.assertEqual(completed.returncode, 0, completed.stderr)
            models = json.loads((root / "state/agent/models.json").read_text())
        model = models["providers"]["local-llama"]["models"][0]
        self.assertEqual(model["id"], "fixture-model")
        self.assertEqual(model["contextWindow"], 65536)

    @unittest.skipIf(
        SANDBOX_INTEGRATION_MISSING,
        "sandbox integration requires: " + ", ".join(SANDBOX_INTEGRATION_MISSING),
    )
    def test_python_and_pytest_are_available_without_downloads(self):
        paths = SandboxPaths.from_repo(Path(__file__).resolve().parents[1])
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            task = root / "task"
            state = root / "state"
            task.mkdir()
            state.mkdir()
            command = build_bwrap_command(
                paths,
                task_dir=task,
                state_dir=state,
                inner_command=[
                    "python3", "-m", "pytest", "--version",
                ],
            )
            completed = subprocess.run(command, text=True, capture_output=True, timeout=30, check=False)

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertRegex(completed.stdout, r"pytest 9\.")

    @unittest.skipIf(
        SANDBOX_INTEGRATION_MISSING,
        "sandbox integration requires: " + ", ".join(SANDBOX_INTEGRATION_MISSING),
    )
    def test_only_inference_unix_socket_is_reachable_from_network_namespace(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(self.rfile.read(int(self.headers["Content-Length"])))
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        upstream_thread.start()
        blocked_listener = socket.socket()
        blocked_listener.bind(("127.0.0.1", 0))
        blocked_listener.listen()
        try:
            paths = SandboxPaths.from_repo(Path(__file__).resolve().parents[1])
            with tempfile.TemporaryDirectory() as temporary_dir:
                root = Path(temporary_dir)
                task = root / "task"
                state = root / "state"
                socket_dir = root / "inference"
                task.mkdir()
                state.mkdir()
                socket_dir.mkdir()
                socket_path = socket_dir / "proxy.sock"
                with RecordingProxy(
                    f"http://127.0.0.1:{upstream.server_port}/v1",
                    root / "capture.jsonl",
                    socket_path=socket_path,
                ) as proxy:
                    script = (
                        "const net=require('node:net'); "
                        "const probe=(host,port)=>new Promise(resolve=>{const s=net.createConnection({host,port}); "
                        "const done=value=>{s.destroy();resolve(value)}; s.setTimeout(500,()=>done(false)); "
                        "s.once('connect',()=>done(true)); s.once('error',()=>done(false));}); "
                        f"(async()=>{{const r=await fetch('{proxy.base_url}/chat/completions',"
                        "{method:'POST',headers:{'content-type':'application/json'},body:'{}'}); "
                        f"process.stdout.write(JSON.stringify([r.status,await probe('127.0.0.1',{blocked_listener.getsockname()[1]}),await probe('1.1.1.1',443)]));"
                        "})().catch(error=>{console.error(error);process.exitCode=2});"
                    )
                    command = build_bwrap_command(
                        paths,
                        task_dir=task,
                        state_dir=state,
                        inner_command=["node", "-e", script],
                        inference_socket=socket_path,
                        inference_port=proxy.bridge_port,
                    )
                    completed = subprocess.run(command, text=True, capture_output=True, timeout=30, check=False)

                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(json.loads(completed.stdout), [200, False, False])
                self.assertEqual(received, [b"{}"])
        finally:
            blocked_listener.close()
            upstream.shutdown()
            upstream.server_close()
            upstream_thread.join(timeout=2)

    @unittest.skipIf(
        SANDBOX_INTEGRATION_MISSING,
        "sandbox integration requires: " + ", ".join(SANDBOX_INTEGRATION_MISSING),
    )
    def test_bwrap_passes_one_use_token_fd_to_preload_only(self):
        paths = SandboxPaths.from_repo(Path(__file__).resolve().parents[1])
        read_fd, write_fd = os.pipe()
        os.write(write_fd, b"hidden-token")
        os.close(write_fd)
        try:
            with tempfile.TemporaryDirectory() as temporary_dir:
                root = Path(temporary_dir)
                task = root / "task"
                state = root / "state"
                task.mkdir()
                state.mkdir()
                command = build_bwrap_command(
                    paths,
                    task_dir=task,
                    state_dir=state,
                    inner_command=[
                        "node", "-e",
                        "const fs=require('node:fs'); let pipe=false; "
                        "try { pipe=fs.fstatSync(Number(process.env.SAVED_FD)).isFIFO() } catch {} "
                        "process.stdout.write(JSON.stringify([process.env.PI_BENCH_TOKEN_FD || '', pipe]))",
                    ],
                    extra_env={
                        "NODE_OPTIONS": "--require=/opt/model/bench/pi_fetch_capture.cjs",
                        "PI_BENCH_CAPTURE": "/dev/null",
                        "PI_BENCH_SERVER_URL": "http://127.0.0.1:8080/v1",
                        "PI_BENCH_TOKEN_FD": str(read_fd),
                        "SAVED_FD": str(read_fd),
                    },
                )
                completed = subprocess.run(
                    command,
                    text=True,
                    capture_output=True,
                    timeout=30,
                    check=False,
                    pass_fds=(read_fd,),
                )

                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(json.loads(completed.stdout), ["", False])
        finally:
            os.close(read_fd)

    @unittest.skipUnless(shutil.which("bwrap"), "bwrap is required")
    def test_offline_namespace_denies_a_proven_live_loopback_listener(self):
        bwrap = shutil.which("bwrap")
        assert bwrap is not None
        paths = OfflineSandboxPaths(bwrap=Path(bwrap), go_root=Path("/usr"))
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(2)
        port = listener.getsockname()[1]
        accepted = []

        def accept_one():
            connection, _ = listener.accept()
            accepted.append(True)
            connection.close()

        thread = threading.Thread(target=accept_one, daemon=True)
        thread.start()
        with socket.create_connection(("127.0.0.1", port), timeout=3):
            pass
        thread.join(timeout=3)
        self.assertTrue(accepted)
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            task = root / "task"
            state = root / "state"
            cache = root / "cache"
            task.mkdir()
            state.mkdir()
            cache.mkdir()
            command = build_offline_bwrap_command(
                paths,
                task_dir=task,
                state_dir=state,
                module_cache=cache,
                inner_command=[
                    "python3", "-c",
                    f"import socket; s=socket.socket(); s.settimeout(1);\ntry:\n s.connect(('127.0.0.1',{port}))\n raise SystemExit(9)\nexcept OSError:\n raise SystemExit(0)",
                ],
                network_isolated=True,
            )
            completed = subprocess.run(command, text=True, capture_output=True, timeout=30, check=False)
        listener.close()

        self.assertEqual(completed.returncode, 0, completed.stderr)

    @unittest.skipUnless(shutil.which("bwrap") and shutil.which("go"), "bwrap and Go are required")
    def test_offline_sandbox_runs_go_test_with_only_read_only_module_cache(self):
        paths = OfflineSandboxPaths.from_host()
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            task = root / "task"
            state = root / "state"
            cache = root / "cache"
            task.mkdir()
            state.mkdir()
            cache.mkdir()
            go_version = subprocess.run(
                ["go", "env", "GOVERSION"], text=True, capture_output=True, check=True
            ).stdout.strip().removeprefix("go")
            (task / "go.mod").write_text(f"module example.test/offline\n\ngo {go_version}\n")
            (task / "main.go").write_text("package offline\n\nfunc Value() int { return 2 }\n")
            (task / "main_test.go").write_text("package offline\n\nimport \"testing\"\n\nfunc TestValue(t *testing.T) { if Value() != 2 { t.Fatal(\"bad\") } }\n")
            command = build_offline_bwrap_command(
                paths,
                task_dir=task,
                state_dir=state,
                module_cache=cache,
                inner_command=["go", "test", "./..."],
            )

            completed = subprocess.run(command, text=True, capture_output=True, timeout=60, check=False)

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("ok", completed.stdout)

    @unittest.skipIf(
        SANDBOX_INTEGRATION_MISSING,
        "sandbox integration requires: " + ", ".join(SANDBOX_INTEGRATION_MISSING),
    )
    def test_host_home_sentinel_is_not_readable_inside_same_sandbox(self):
        paths = SandboxPaths.from_repo(Path(__file__).resolve().parents[1])
        sentinel = Path.home() / f".model-eval-sandbox-sentinel-{os.getpid()}"
        sentinel.write_text("host secret sentinel\n")
        try:
            with tempfile.TemporaryDirectory() as temporary_dir:
                root = Path(temporary_dir)
                task = root / "task"
                state = root / "state"
                task.mkdir()
                state.mkdir()
                command = build_bwrap_command(
                    paths,
                    task_dir=task,
                    state_dir=state,
                    inner_command=[
                        "/bin/sh", "-c",
                        f"if /usr/bin/test -r {sentinel}; then echo readable; exit 9; else echo denied; exit 0; fi",
                    ],
                )
                completed = subprocess.run(command, text=True, capture_output=True, timeout=30, check=False)

                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(completed.stdout.strip(), "denied")
        finally:
            sentinel.unlink(missing_ok=True)
        self.assertFalse(sentinel.exists())

    @unittest.skipIf(
        SANDBOX_INTEGRATION_MISSING,
        "sandbox integration requires: " + ", ".join(SANDBOX_INTEGRATION_MISSING),
    )
    def test_task_is_writable_but_system_toolchain_is_read_only(self):
        paths = SandboxPaths.from_repo(Path(__file__).resolve().parents[1])
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            task = root / "task"
            state = root / "state"
            task.mkdir()
            state.mkdir()
            command = build_bwrap_command(
                paths,
                task_dir=task,
                state_dir=state,
                inner_command=[
                    "/bin/sh", "-c",
                    "printf sandbox > /workspace/created && ! printf bad > /usr/sandbox-write-test",
                ],
            )

            completed = subprocess.run(command, text=True, capture_output=True, timeout=30, check=False)

            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual((task / "created").read_text(), "sandbox")


if __name__ == "__main__":
    unittest.main()
