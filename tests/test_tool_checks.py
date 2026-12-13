"""The sandbox tool checks as a list of results, shared by runs, Bench and doctor."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals.bench_control import BenchRefusal, BenchRunController, load_presets
from evals.sandbox import SandboxPaths, check_tools, probe_python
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
