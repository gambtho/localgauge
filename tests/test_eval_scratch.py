"""Where attempt folders go, and what is left of them after a run."""

import argparse
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals import run_suite
from evals.run_task import evaluate, parser

HEAVY = ("state-1", "verification-state-1", "real-module-cache", "real-source-cache", "solver-go-mod-1", "inference-1")
KEPT = ("attempt-1", "host-capture-1.jsonl", "pi-events-1.jsonl", "pi-stderr-1.log")


def _legacy_fixture(root: Path) -> Path:
    fixture = root / "fixture"
    fixture.mkdir()
    (fixture / "TASK.md").write_text("Fix it.\n")
    (fixture / "acceptance.json").write_text(json.dumps({
        "name": "legacy", "allowed_paths": ["main.go"], "test_paths": [], "criteria": [],
    }))
    return fixture


def _read_only_module_tree(directory: Path) -> None:
    """Lay out files the way `go mod download` does: read-only files in read-only folders."""
    module = directory / "cache" / "download" / "example.com" / "mod@v1.0.0"
    module.mkdir(parents=True)
    (module / "go.mod").write_text("module example.com/mod\n")
    for path in (module / "go.mod", module, module.parent, module.parent.parent):
        path.chmod(stat.S_IRUSR | (stat.S_IXUSR if path.is_dir() else 0))


def _fake_attempt(seen: list[Path], *, error: BaseException | None = None):
    """Stand in for run_attempt: write what a real-task attempt writes, then return or fail."""

    def run_attempt(**kwargs):
        run_root = kwargs["run_root"]
        seen.append(run_root)
        number = kwargs["number"]
        for name in HEAVY:
            (run_root / name).mkdir()
            (run_root / name / "payload").write_text("x" * 1024)
        _read_only_module_tree(run_root / "real-module-cache")
        _read_only_module_tree(run_root / "solver-go-mod-1")
        (run_root / "attempt-1").mkdir()
        (run_root / "attempt-1" / "main.go").write_text("package main\n")
        for name in KEPT[1:]:
            (run_root / name).write_text("{}\n")
        if error is not None:
            raise error
        return {
            "attempt": number, "pass": True, "failing_criteria": [], "needed_intervention": False,
            "metrics": None, "elapsed_wall_seconds": 0.1, "tool_calls": 0, "tool_errors": 0,
            "artifacts": {
                "attempt_dir": str(run_root / "attempt-1"),
                "state_dir": str(run_root / "state-1"),
                "verification_state_dir": str(run_root / "verification-state-1"),
                "pi_events": str(run_root / "pi-events-1.jsonl"),
                "pi_stderr": str(run_root / "pi-stderr-1.log"),
                "capture": str(run_root / "host-capture-1.jsonl"),
            },
        }

    return run_attempt


def _make_writable(root: Path) -> None:
    for directory, _names, _files in os.walk(root):
        os.chmod(directory, 0o700)


class ScratchCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(_make_writable, self.root)
        self.fixture = _legacy_fixture(self.root)

    def _args(self, **overrides):
        values = dict(
            fixture=str(self.fixture), output_dir=str(self.root / "results"),
            base_url="http://unused.invalid/v1", model="example/model",
            context_window=4096, attempts=1, max_tokens=64, timeout_seconds=30,
            scratch_dir=self.root / "scratch",
        )
        values.update(overrides)
        return argparse.Namespace(**values)

    def _evaluate(self, args, run_attempt):
        with mock.patch("evals.run_task.server_metadata", return_value={"n_ctx": 4096}), \
             mock.patch("evals.run_task.ensure_slot_available"), \
             mock.patch("evals.run_task.SandboxPaths.from_repo", return_value=mock.Mock()), \
             mock.patch("evals.run_task.run_attempt", side_effect=run_attempt):
            return evaluate(args)

    def _result(self):
        return json.loads(next((self.root / "results").glob("*-legacy.json")).read_text())

    def test_finished_attempt_removes_heavy_folders_including_read_only_go_modules(self):
        seen: list[Path] = []
        status = self._evaluate(self._args(), _fake_attempt(seen))

        self.assertEqual(status, 0)
        self.assertEqual(self._result()["summary"]["pass_count"], 1)
        run_root = seen[0]
        for name in HEAVY:
            self.assertFalse((run_root / name).exists(), name)
        for name in KEPT:
            self.assertTrue((run_root / name).exists(), name)

    def test_run_folder_is_private_to_its_owner(self):
        seen: list[Path] = []
        old_umask = os.umask(0o022)
        try:
            self._evaluate(self._args(), _fake_attempt(seen))
        finally:
            os.umask(old_umask)

        self.assertEqual(stat.S_IMODE(seen[0].stat().st_mode), 0o700)

    def test_cleanup_of_a_vanished_run_folder_only_warns(self):
        seen: list[Path] = []

        def vanish(**kwargs):
            attempt = _fake_attempt(seen)(**kwargs)
            _make_writable(kwargs["run_root"])
            __import__("shutil").rmtree(kwargs["run_root"])
            return attempt

        self.assertEqual(self._evaluate(self._args(), vanish), 0)
        self.assertEqual(self._result()["summary"]["pass_count"], 1)

    def test_keep_scratch_keeps_heavy_folders(self):
        seen: list[Path] = []
        status = self._evaluate(self._args(keep_scratch=True), _fake_attempt(seen))

        self.assertEqual(status, 0)
        for name in HEAVY + KEPT:
            self.assertTrue((seen[0] / name).exists(), name)

    def test_keep_scratch_is_a_command_line_flag(self):
        self.assertFalse(parser().parse_args([]).keep_scratch)
        self.assertTrue(parser().parse_args(["--keep-scratch"]).keep_scratch)

    def test_result_links_still_resolve_after_cleanup(self):
        seen: list[Path] = []
        self._evaluate(self._args(), _fake_attempt(seen))

        artifacts = self._result()["attempts"][0]["artifacts"]
        for key in ("attempt_dir", "pi_events", "pi_stderr", "capture"):
            self.assertTrue(artifacts[key].startswith("<scratch>/"), artifacts[key])
            self.assertTrue((seen[0] / artifacts[key].removeprefix("<scratch>/")).exists(), key)
        self.assertTrue((self.root / "results").glob("*-legacy-summary.md"))

    def test_interrupted_run_writes_its_result_then_removes_heavy_folders(self):
        seen: list[Path] = []
        with self.assertRaises(KeyboardInterrupt):
            self._evaluate(self._args(), _fake_attempt(seen, error=KeyboardInterrupt()))

        self.assertIn("KeyboardInterrupt", self._result()["aborted"])
        for name in HEAVY:
            self.assertFalse((seen[0] / name).exists(), name)
        self.assertTrue((seen[0] / "pi-events-1.jsonl").exists())

    def test_failed_setup_check_leaves_no_attempt_folder(self):
        with mock.patch("evals.run_task.server_metadata", return_value={"n_ctx": 4096}), \
             mock.patch("evals.run_task.SandboxPaths.from_repo", side_effect=RuntimeError("pytest was not found")):
            with self.assertRaisesRegex(RuntimeError, "pytest"):
                evaluate(self._args())

        self.assertFalse((self.root / "scratch").exists() and any((self.root / "scratch").iterdir()))

    def test_failed_cleanup_keeps_the_result_and_the_next_run_still_works(self):
        seen: list[Path] = []
        real_rmtree = __import__("shutil").rmtree

        def fail_midway(path, *args, **kwargs):
            if Path(path).name == "verification-state-1":
                raise PermissionError(13, "Permission denied", str(path))
            return real_rmtree(path, *args, **kwargs)

        with mock.patch("evals.run_task.shutil.rmtree", side_effect=fail_midway):
            first = self._evaluate(self._args(), _fake_attempt(seen))
        self.assertEqual(first, 0)
        self.assertEqual(self._result()["summary"]["pass_count"], 1)
        self.assertTrue((seen[0] / "verification-state-1").exists())

        # A half-deleted folder from the earlier run, read-only modules included,
        # sits beside the next run without breaking it or being touched by it.
        _read_only_module_tree(seen[0] / "leftover-modules")
        second = self._evaluate(self._args(), _fake_attempt(seen))

        self.assertEqual(second, 0)
        self.assertNotEqual(seen[0], seen[1])
        self.assertTrue((seen[0] / "leftover-modules").exists())
        for name in HEAVY:
            self.assertFalse((seen[1] / name).exists(), name)


class DefaultScratchParentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)
        self.fixture = _legacy_fixture(self.root)

    def _run_root(self, environment, scratch_dir=None):
        seen: list[Path] = []
        args = argparse.Namespace(
            fixture=str(self.fixture), output_dir=str(self.root / "results"),
            base_url="http://unused.invalid/v1", model="example/model",
            context_window=4096, attempts=1, max_tokens=64, timeout_seconds=30,
            scratch_dir=scratch_dir,
        )
        with mock.patch.dict(os.environ, environment, clear=True), \
             mock.patch("evals.run_task.server_metadata", return_value={"n_ctx": 4096}), \
             mock.patch("evals.run_task.ensure_slot_available"), \
             mock.patch("evals.run_task.SandboxPaths.from_repo", return_value=mock.Mock()), \
             mock.patch("evals.run_task.run_attempt", side_effect=_fake_attempt(seen)):
            evaluate(args)
        return seen[0]

    def test_defaults_to_the_disk_cache_not_the_runtime_directory(self):
        runtime = self.root / "runtime"
        runtime.mkdir()
        run_root = self._run_root({
            "HOME": str(self.root / "home"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "XDG_RUNTIME_DIR": str(runtime),
        })

        self.assertEqual(run_root.parent, (self.root / "cache" / "localgauge" / "scratch").resolve())
        self.assertEqual(list(runtime.iterdir()), [])

    def test_falls_back_to_dot_cache_in_home(self):
        run_root = self._run_root({"HOME": str(self.root / "home")})

        self.assertEqual(run_root.parent, (self.root / "home" / ".cache" / "localgauge" / "scratch").resolve())

    def test_scratch_dir_still_wins(self):
        run_root = self._run_root(
            {"HOME": str(self.root / "home"), "XDG_CACHE_HOME": str(self.root / "cache")},
            scratch_dir=self.root / "chosen",
        )

        self.assertEqual(run_root.parent, (self.root / "chosen").resolve())


class SuiteScratchOptionTests(unittest.TestCase):
    def test_suite_passes_scratch_options_to_each_task(self):
        args = run_suite.parser().parse_args(["--scratch-dir", "/scratch/here", "--keep-scratch"])
        runner = run_suite._runner_args(args, Path("fixture"), Path("out"))

        self.assertEqual(runner.scratch_dir, Path("/scratch/here"))
        self.assertTrue(runner.keep_scratch)

    def test_suite_defaults_leave_the_choice_to_run_task(self):
        args = run_suite.parser().parse_args([])
        runner = run_suite._runner_args(args, Path("fixture"), Path("out"))

        self.assertIsNone(runner.scratch_dir)
        self.assertFalse(runner.keep_scratch)


if __name__ == "__main__":
    unittest.main()
