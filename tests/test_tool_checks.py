"""The sandbox tool checks as a list of results, shared by runs, Bench and doctor."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals.bench_control import BenchRefusal, BenchRunController, load_presets
from evals.sandbox import PI_INSTALL_FIX, PI_VERSION, OfflineSandboxPaths, SandboxPaths, check_tools, probe_python
from tests.toolfixtures import PYTEST_PACKAGES, ToolTree

REPO_ROOT = Path(__file__).resolve().parents[1]


def by_id(report):
    return {check.id: check for check in report.checks}


class ToolCheckListTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory()
        self.tree = ToolTree(Path(self._temporary.name))

    def tearDown(self):
        self._temporary.cleanup()

    def check(self):
        return check_tools(REPO_ROOT, **self.tree.check_kwargs())

    def test_an_accepted_setup_passes_every_check_and_yields_sandbox_paths(self):
        report = self.check()

        self.assertEqual(report.failures, ())
        self.assertEqual([check.id for check in report.checks],
                         ["bwrap", "node", "go", "python3", "pytest", "pi"])
        self.assertTrue(all(check.status == "ok" for check in report.checks))
        install = self.tree.bin.parent.resolve()
        self.assertEqual(report.paths.python_root, install)
        self.assertEqual(report.paths.node_root, install)
        self.assertEqual(report.paths.pi_release, self.tree.pi.resolve())
        self.assertEqual({path.name for path in report.paths.python_test_packages}, set(PYTEST_PACKAGES))
        self.assertEqual(report.python_version, "3.14.3")

    def test_every_missing_tool_is_reported_at_once_with_its_fix(self):
        self.tree.tools.update({"bwrap": None, "node": None, "go": None})

        checks = by_id(self.check())

        self.assertEqual(checks["bwrap"].summary, "bwrap executable was not found on PATH")
        self.assertIn("sudo apt install bubblewrap", checks["bwrap"].fix)
        self.assertEqual(checks["node"].status, "fail")
        self.assertIn("sudo apt install nodejs", checks["node"].fix)
        self.assertEqual(checks["go"].status, "fail")
        self.assertIn("sudo apt install golang-go", checks["go"].fix)
        self.assertEqual(checks["pytest"].status, "ok")

    def test_missing_python_skips_the_pytest_probe(self):
        self.tree.tools["python3"] = None

        checks = by_id(self.check())

        self.assertEqual(checks["python3"].status, "fail")
        self.assertIn("sudo apt install python3", checks["python3"].fix)
        self.assertEqual(checks["pytest"].status, "skip")
        self.assertEqual(self.tree.probe_calls, [])

    def test_a_version_manager_shim_fails_with_the_real_install_fix(self):
        mise = self.tree.root / "usr" / "bin" / "mise"
        mise.parent.mkdir(parents=True)
        mise.write_text("")
        shims = self.tree.root / "shims"
        shims.mkdir()
        for name in ("go", "node"):
            (shims / name).symlink_to(mise)
            self.tree.tools[name] = str(shims / name)

        checks = by_id(self.check())

        for name in ("go", "node"):
            self.assertEqual(checks[name].status, "fail")
            self.assertIn(f"resolves to {mise}", checks[name].summary)
            self.assertIn("version-manager shim", checks[name].summary)
            self.assertIn(f"mise where {name}", checks[name].fix)

    def test_a_missing_pytest_package_names_the_configured_python(self):
        self.tree.missing_packages = {"pluggy", "iniconfig"}

        check = by_id(self.check())["pytest"]

        python = (self.tree.bin / "python3.14").resolve()
        self.assertEqual(check.status, "fail")
        self.assertIn(f"pytest package pluggy was not found for {python}", check.summary)
        self.assertIn("iniconfig", check.summary)
        self.assertIn(f"`{python} -m pip install pytest`", check.fix)
        self.assertIn("python3-pytest", check.fix)

    def test_a_pytest_next_to_python_that_links_into_another_install_is_refused(self):
        other = self.tree.root / "other" / "bin"
        other.mkdir(parents=True)
        (other / "pytest").write_text("")
        (self.tree.bin / "pytest").unlink()
        (self.tree.bin / "pytest").symlink_to(other / "pytest")

        check = by_id(self.check())["pytest"]

        self.assertEqual(check.status, "fail")
        self.assertIn("must come from the same install root", check.summary)
        self.assertIn(str((other / "pytest").resolve()), check.summary)

    def test_a_probe_that_cannot_run_python_fails_with_a_fix(self):
        self.tree.probe_error = OSError("Exec format error")

        check = by_id(self.check())["pytest"]

        self.assertEqual(check.status, "fail")
        self.assertIn("Exec format error", check.summary)
        self.assertIn("--version", check.fix)

    def test_pi_release_without_the_pi_command_fails(self):
        (self.tree.pi / "node_modules" / ".bin" / "pi").unlink()

        check = by_id(self.check())["pi"]

        self.assertEqual(check.status, "fail")
        self.assertIn("has no node_modules/.bin/pi", check.summary)
        self.assertIn("PI_EVAL_PI_RELEASE", check.fix)

    def test_a_missing_pi_release_folder_is_a_missing_path(self):
        self.tree.pi = self.tree.root / "nowhere"

        report = self.check()

        self.assertEqual(by_id(report)["pi"].error, FileNotFoundError)
        with self.assertRaisesRegex(FileNotFoundError, "required sandbox pi_release path does not exist"):
            report.raise_first_failure()

    def test_tool_roots_that_contain_home_fail(self):
        report = check_tools(REPO_ROOT, **{**self.tree.check_kwargs(), "home": self.tree.bin.parent / "user"})

        check = by_id(report)["home"]
        self.assertEqual(check.status, "fail")
        self.assertIn("node, go, python3", check.summary)
        self.assertIn("outside your home directory", check.fix)


class ConfiguredPythonOwnsTheProbeTests(unittest.TestCase):
    """The launcher's own packages no longer decide; the python3 the sandbox mounts does."""

    def test_launcher_without_pytest_accepts_a_configured_python_that_has_it(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            tree = ToolTree(Path(temporary_dir))
            with mock.patch("importlib.util.find_spec", return_value=None):
                report = check_tools(REPO_ROOT, **tree.check_kwargs())

        self.assertEqual(report.failures, ())
        self.assertEqual(tree.probe_calls, [(tree.bin / "python3.14").resolve()])
        self.assertNotEqual(tree.probe_calls[0], Path(sys.executable).resolve())

    def test_launcher_with_pytest_does_not_hide_a_configured_python_without_it(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            tree = ToolTree(Path(temporary_dir))
            tree.missing_packages = {"pytest"}
            report = check_tools(REPO_ROOT, **tree.check_kwargs())

        self.assertEqual(by_id(report)["pytest"].status, "fail")

    def test_from_repo_probes_through_the_python_on_path(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            tree = ToolTree(Path(temporary_dir))
            with mock.patch("evals.sandbox.shutil.which", side_effect=tree.which), \
                 mock.patch("evals.sandbox.probe_python", side_effect=tree.probe), \
                 mock.patch("evals.sandbox.Path.home", return_value=tree.home), \
                 mock.patch.dict(os.environ, tree.environ, clear=True):
                paths = SandboxPaths.from_repo(REPO_ROOT)

        self.assertEqual(paths.python_root, tree.bin.parent.resolve())
        self.assertEqual(tree.probe_calls, [(tree.bin / "python3.14").resolve()])

    def test_probe_python_runs_the_given_interpreter(self):
        document = probe_python(Path(sys.executable), ("json", "no_such_package_for_localgauge"))

        self.assertEqual(document["version"], sys.version.split()[0])
        self.assertTrue(document["packages"]["json"]["package"])
        self.assertTrue(document["packages"]["json"]["origin"].endswith("__init__.py"))
        self.assertIsNone(document["packages"]["no_such_package_for_localgauge"])


class BenchUsesTheListTests(unittest.TestCase):
    def controller(self, tree, output_root):
        return BenchRunController(
            lambda: {"reachable": True, "slots": 1, "model": "m", "base_url": "http://127.0.0.1:9/v1"},
            mock.Mock(),
            repo_root=REPO_ROOT,
            presets=load_presets(REPO_ROOT),
            output_root=output_root,
        )

    def test_bench_pre_queue_check_matches_from_repo(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            tree = ToolTree(Path(temporary_dir))
            controller = self.controller(tree, Path(temporary_dir) / "runs")
            self.addCleanup(controller.shutdown)

            def checks(root):
                return check_tools(root, **tree.check_kwargs())

            with mock.patch("evals.bench_control.check_tools", side_effect=checks):
                controller.tool_check()  # an accepted setup still passes

                tree.missing_packages = {"pytest"}
                with self.assertRaises(RuntimeError) as from_bench:
                    controller.tool_check()
                with self.assertRaises(BenchRefusal) as refusal:
                    controller.queue("smoke")

            with mock.patch("evals.sandbox.shutil.which", side_effect=tree.which), \
                 mock.patch("evals.sandbox.probe_python", side_effect=tree.probe), \
                 mock.patch.dict(os.environ, tree.environ, clear=True), \
                 self.assertRaises(RuntimeError) as from_repo:
                SandboxPaths.from_repo(REPO_ROOT)

        self.assertEqual(str(from_bench.exception), str(from_repo.exception))
        self.assertIn("pytest package pytest was not found", str(refusal.exception))
        self.assertIn("Run ./localgauge doctor", str(refusal.exception))


if __name__ == "__main__":
    unittest.main()


class ConfiguredToolPathTests(unittest.TestCase):
    """Absolute tool paths from the settings file come before PATH."""

    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory()
        self.tree = ToolTree(Path(self._temporary.name))
        self.config = self.tree.root / "config.json"

    def tearDown(self):
        self._temporary.cleanup()

    def write_tools(self, **tools):
        self.config.write_text(json.dumps({"schema_version": 1, "tools": tools}))
        environ = {**self.tree.environ, "LOCALGAUGE_CONFIG": str(self.config)}
        environ.pop("PI_EVAL_PI_RELEASE")
        return environ

    def all_tools(self):
        return {name: str(self.tree.bin / name) for name in ("bwrap", "node", "go", "python3")} | {
            "pi_release": str(self.tree.pi)}

    def test_configured_paths_are_used_when_path_is_bare(self):
        environ = self.write_tools(**self.all_tools())

        report = check_tools(REPO_ROOT, which=lambda name: None, probe=self.tree.probe,
                             environ=environ, home=self.tree.home)

        self.assertEqual(report.failures, ())
        install = self.tree.bin.parent.resolve()
        self.assertEqual(report.paths.bwrap, (self.tree.bin / "bwrap").resolve())
        self.assertEqual(report.paths.node_root, install)
        self.assertEqual(report.paths.go_root, install)
        self.assertEqual(report.paths.python_root, install)
        self.assertEqual(report.paths.pi_release, self.tree.pi.resolve())
        self.assertEqual(by_id(report)["go"].detail["source"], "config")

    def test_from_repo_uses_configured_paths_with_a_bare_path(self):
        environ = self.write_tools(**self.all_tools())
        environ["PATH"] = "/usr/bin:/bin"
        with mock.patch("evals.sandbox.shutil.which", return_value=None), \
             mock.patch("evals.sandbox.probe_python", side_effect=self.tree.probe), \
             mock.patch("evals.sandbox.Path.home", return_value=self.tree.home), \
             mock.patch.dict(os.environ, environ, clear=True):
            paths = SandboxPaths.from_repo(REPO_ROOT)

        self.assertEqual(paths.go_root, self.tree.bin.parent.resolve())
        self.assertEqual(paths.pi_release, self.tree.pi.resolve())

    def test_a_configured_path_wins_over_path(self):
        other = self.tree.root / "other" / "bin"
        other.mkdir(parents=True)
        (other / "go").write_text("")
        (other / "go").chmod(0o755)
        environ = self.write_tools(go=str(other / "go"))

        report = check_tools(REPO_ROOT, which=self.tree.which, probe=self.tree.probe,
                             environ={**environ, "PI_EVAL_PI_RELEASE": str(self.tree.pi)}, home=self.tree.home)

        self.assertEqual(report.paths.go_root, other.parent.resolve())
        self.assertEqual(report.paths.node_root, self.tree.bin.parent.resolve())

    def test_the_pi_environment_variable_wins_over_the_file(self):
        environ = self.write_tools(pi_release=str(self.tree.root / "nowhere"))
        environ["PI_EVAL_PI_RELEASE"] = str(self.tree.pi)

        report = check_tools(REPO_ROOT, which=self.tree.which, probe=self.tree.probe,
                             environ=environ, home=self.tree.home)

        self.assertEqual(report.paths.pi_release, self.tree.pi.resolve())

    def test_a_configured_path_that_is_gone_fails_and_names_the_file(self):
        environ = self.write_tools(node=str(self.tree.root / "gone" / "bin" / "node"))

        report = check_tools(REPO_ROOT, which=self.tree.which, probe=self.tree.probe,
                             environ={**environ, "PI_EVAL_PI_RELEASE": str(self.tree.pi)}, home=self.tree.home)

        node = by_id(report)["node"]
        self.assertEqual(node.status, "fail")
        self.assertIn("gone", node.summary)
        self.assertIn(str(self.config), node.fix)
        self.assertIsNone(report.paths)

    def test_a_configured_path_that_is_not_executable_fails(self):
        (self.tree.bin / "node").chmod(0o644)
        environ = self.write_tools(node=str(self.tree.bin / "node"))

        report = check_tools(REPO_ROOT, which=self.tree.which, probe=self.tree.probe,
                             environ={**environ, "PI_EVAL_PI_RELEASE": str(self.tree.pi)}, home=self.tree.home)

        self.assertEqual(by_id(report)["node"].status, "fail")
        self.assertIn("not an executable file", by_id(report)["node"].summary)

    def test_a_configured_directory_fails(self):
        environ = self.write_tools(go=str(self.tree.bin))

        report = check_tools(REPO_ROOT, which=self.tree.which, probe=self.tree.probe,
                             environ={**environ, "PI_EVAL_PI_RELEASE": str(self.tree.pi)}, home=self.tree.home)

        self.assertEqual(by_id(report)["go"].status, "fail")

    def test_a_relative_configured_path_fails(self):
        environ = self.write_tools(go="bin/go")

        report = check_tools(REPO_ROOT, which=self.tree.which, probe=self.tree.probe,
                             environ={**environ, "PI_EVAL_PI_RELEASE": str(self.tree.pi)}, home=self.tree.home)

        self.assertEqual(by_id(report)["go"].status, "fail")
        self.assertIn("absolute", by_id(report)["go"].summary)

    def test_offline_verification_uses_configured_paths(self):
        environ = self.write_tools(**self.all_tools())
        with mock.patch("evals.sandbox.shutil.which", return_value=None), \
             mock.patch("evals.sandbox.Path.home", return_value=self.tree.home), \
             mock.patch.dict(os.environ, environ, clear=True):
            paths = OfflineSandboxPaths.from_host()

        self.assertEqual(paths.bwrap, (self.tree.bin / "bwrap").resolve())
        self.assertEqual(paths.go_root, self.tree.bin.parent.resolve())


class PiVersionWarningTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.tree = ToolTree(Path(self._temporary.name), pi_version="0.0.1")

    def resolve(self, **options):
        stderr = io.StringIO()
        with mock.patch("evals.sandbox.shutil.which", side_effect=self.tree.which), \
             mock.patch("evals.sandbox.probe_python", side_effect=self.tree.probe), \
             mock.patch("evals.sandbox.Path.home", return_value=self.tree.home), \
             mock.patch.dict(os.environ, self.tree.environ, clear=True), \
             contextlib.redirect_stderr(stderr):
            paths = SandboxPaths.from_repo(REPO_ROOT, **options)
        self.assertEqual(paths.pi_release, self.tree.pi.resolve())
        return stderr.getvalue()

    def test_another_pi_version_warns_with_the_install_command_and_still_resolves(self):
        check = {check.id: check for check in check_tools(REPO_ROOT, **self.tree.check_kwargs()).checks}["pi"]

        self.assertEqual(check.status, "warn")
        self.assertEqual(check.detail["version"], "0.0.1")
        self.assertIn("0.0.1", check.summary)
        self.assertIn(f"Pi {PI_VERSION}", check.summary)
        self.assertIn(f"@earendil-works/pi-coding-agent@{PI_VERSION}", check.fix)
        self.assertIn("PI_EVAL_PI_RELEASE", check.fix)

    def test_preflight_prints_the_warning_only_when_a_run_asks_for_it(self):
        warned = self.resolve(show_warnings=True)

        self.assertIn("warning: ", warned)
        self.assertIn("0.0.1", warned)
        # The hosted profile's tool sandbox returns stderr to the model.
        self.assertEqual(self.resolve(), "")

    def test_preflight_is_quiet_on_the_pinned_version(self):
        package = self.tree.pi / "node_modules" / "@earendil-works" / "pi-coding-agent" / "package.json"
        package.write_text(json.dumps({"version": PI_VERSION}))

        self.assertEqual(self.resolve(show_warnings=True), "")


class PiPinTests(unittest.TestCase):
    def test_current_project_checks_pin_pi_1_10_0(self):
        self.assertEqual(PI_VERSION, "1.10.0")
        install = "@earendil-works/pi-coding-agent@1.10.0"
        self.assertIn(install, PI_INSTALL_FIX)
        for document in ("README.md", "docs/getting-started.md"):
            text = (REPO_ROOT / document).read_text()
            self.assertIn(install, text, document)
            self.assertNotIn("pi-coding-agent@1.7.0", text, document)
        self.assertIn("Pi 1.6.1 for committed reference runs", (REPO_ROOT / "docs/getting-started.md").read_text())
