"""Where attempt folders go, and what is left of them after a run."""

import argparse
import io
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
             mock.patch("evals.run_task.SandboxPaths.from_repo", return_value=mock.Mock(pi_release=Path("/no-pi-release"))), \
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


DAY = 24 * 3600


def _old_run(parent: Path, name: str, *, age_days: float, size: int = 1024, lock: bool = True,
             keep: bool = False) -> Path:
    """Seed a run folder the way an earlier run_task leaves it, then backdate it."""
    folder = parent / f"model-go-bugfix-{name}"
    folder.mkdir(parents=True)
    (folder / "attempt-1").mkdir()
    (folder / "attempt-1" / "main.go").write_bytes(b"x" * size)
    if lock:
        (folder / "run.lock").write_text("")
    if keep:
        (folder / "keep-scratch").write_text("")
    _backdate(folder, age_days)
    return folder


def _backdate(folder: Path, age_days: float) -> None:
    when = __import__("time").time() - age_days * DAY
    for directory, names, files in os.walk(folder):
        for name in (*names, *files):
            os.utime(os.path.join(directory, name), (when, when), follow_symlinks=False)
    os.utime(folder, (when, when))


def _hold_lock(folder: Path):
    """Hold the run lock from another process, as a run in progress does."""
    import subprocess
    import sys

    child = subprocess.Popen(
        [sys.executable, "-c",
         "import fcntl, sys, time\n"
         "handle = open(sys.argv[1], 'r+')\n"
         "fcntl.flock(handle, fcntl.LOCK_EX)\n"
         "print('locked', flush=True)\n"
         "time.sleep(600)\n",
         str(folder / "run.lock")],
        stdout=subprocess.PIPE, text=True,
    )
    assert child.stdout.readline().strip() == "locked"
    return child


class ScratchSweepTests(unittest.TestCase):
    """Each run first removes old run folders from the scratch folder, never a running one."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(_make_writable, self.root)
        self.fixture = _legacy_fixture(self.root)
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()

    def _evaluate(self, *, max_bytes=None, run_attempt=None, **overrides):
        seen: list[Path] = []
        values = dict(
            fixture=str(self.fixture), output_dir=str(self.root / "results"),
            base_url="http://unused.invalid/v1", model="example/model",
            context_window=4096, attempts=1, max_tokens=64, timeout_seconds=30,
            scratch_dir=self.scratch,
        )
        values.update(overrides)
        patches = [
            mock.patch("evals.run_task.server_metadata", return_value={"n_ctx": 4096}),
            mock.patch("evals.run_task.ensure_slot_available"),
            mock.patch("evals.run_task.SandboxPaths.from_repo", return_value=mock.Mock(pi_release=Path("/no-pi-release"))),
            mock.patch("evals.run_task.run_attempt", side_effect=run_attempt or _fake_attempt(seen)),
        ]
        if max_bytes is not None:
            patches.append(mock.patch("evals.run_task.SCRATCH_MAX_BYTES", max_bytes))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.assertEqual(evaluate(argparse.Namespace(**values)), 0)
        return seen

    def test_folders_older_than_seven_days_are_removed(self):
        old = _old_run(self.scratch, "20261201T000000Z-00000001", age_days=8)
        recent = _old_run(self.scratch, "20261210T000000Z-00000002", age_days=6)

        self._evaluate()

        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())

    def test_old_folder_with_read_only_go_modules_is_removed(self):
        old = _old_run(self.scratch, "20261201T000000Z-00000001", age_days=8)
        _read_only_module_tree(old / "real-module-cache")
        _backdate(old, 8)

        self._evaluate()

        self.assertFalse(old.exists())

    def test_oldest_folders_go_first_until_the_rest_fit_the_size_limit(self):
        megabyte = 1024 * 1024
        oldest = _old_run(self.scratch, "20261210T000000Z-00000001", age_days=3, size=megabyte)
        middle = _old_run(self.scratch, "20261211T000000Z-00000002", age_days=2, size=megabyte)
        newest = _old_run(self.scratch, "20261212T000000Z-00000003", age_days=1, size=megabyte)

        seen = self._evaluate(max_bytes=int(2.5 * megabyte))

        self.assertFalse(oldest.exists())
        self.assertTrue(middle.exists())
        self.assertTrue(newest.exists())
        self.assertTrue(seen[0].exists())

    def test_a_folder_in_use_is_kept_however_old_or_large(self):
        busy = _old_run(self.scratch, "20261201T000000Z-00000001", age_days=30, size=1024 * 1024)
        child = _hold_lock(busy)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)

        self._evaluate(max_bytes=1)

        self.assertTrue((busy / "attempt-1" / "main.go").exists())

    def test_a_killed_run_is_removed_once_its_process_is_gone(self):
        killed = _old_run(self.scratch, "20261201T000000Z-00000001", age_days=30)
        child = _hold_lock(killed)
        child.kill()
        child.wait()

        self._evaluate()

        self.assertFalse(killed.exists())

    def test_a_running_run_holds_its_own_lock(self):
        import fcntl

        seen: list[Path] = []
        held: list[bool] = []

        def run_attempt(**kwargs):
            with open(kwargs["run_root"] / "run.lock", "r+") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    held.append(True)
                else:
                    held.append(False)
            return _fake_attempt(seen)(**kwargs)

        self._evaluate(run_attempt=run_attempt)

        self.assertEqual(held, [True])

    def test_a_folder_without_a_lock_is_removed_only_by_age(self):
        unlocked = _old_run(self.scratch, "20261212T000000Z-00000001", age_days=1, size=1024 * 1024, lock=False)
        stale = _old_run(self.scratch, "20261201T000000Z-00000002", age_days=8, lock=False)

        self._evaluate(max_bytes=1)

        self.assertTrue(unlocked.exists())
        self.assertFalse(stale.exists())

    def test_keep_scratch_folders_are_removed_only_by_age(self):
        kept = _old_run(self.scratch, "20261212T000000Z-00000001", age_days=1, size=1024 * 1024, keep=True)
        expired = _old_run(self.scratch, "20261201T000000Z-00000002", age_days=8, keep=True)

        self._evaluate(max_bytes=1)

        self.assertTrue(kept.exists())
        self.assertFalse(expired.exists())

    def test_keep_scratch_marks_the_run_folder(self):
        seen = self._evaluate(keep_scratch=True)

        self.assertTrue((seen[0] / "keep-scratch").exists())

    def test_other_files_in_the_scratch_folder_are_left_alone(self):
        other = self.scratch / "notes"
        other.mkdir()
        lookalike = self.scratch / "model-go-bugfix-mine"
        lookalike.mkdir()
        for path in (other, lookalike):
            when = __import__("time").time() - 30 * DAY
            os.utime(path, (when, when))

        self._evaluate(max_bytes=1)

        self.assertTrue(other.exists())
        self.assertTrue(lookalike.exists())

    def test_result_links_still_resolve_after_the_sweep(self):
        _old_run(self.scratch, "20261201T000000Z-00000001", age_days=8)
        seen = self._evaluate()

        result = json.loads(next((self.root / "results").glob("*-legacy.json")).read_text())
        for key in ("attempt_dir", "pi_events", "pi_stderr", "capture"):
            link = result["attempts"][0]["artifacts"][key]
            self.assertTrue((seen[0] / link.removeprefix("<scratch>/")).exists(), key)

    def test_age_counts_from_the_newest_change_anywhere_in_the_folder(self):
        touched = _old_run(self.scratch, "20261201T000000Z-00000001", age_days=8)
        (touched / "attempt-1" / "main.go").write_text("changed yesterday\n")
        os.utime(touched, (0, 0))

        self._evaluate()

        self.assertTrue(touched.exists())

    def test_keep_scratch_folders_count_their_days_from_the_end_of_the_run(self):
        seen: list[Path] = []

        def long_ago(**kwargs):
            attempt = _fake_attempt(seen)(**kwargs)
            _backdate(kwargs["run_root"], 8)
            return attempt

        self._evaluate(keep_scratch=True, run_attempt=long_ago)
        self._evaluate()

        self.assertTrue(seen[0].exists())

    def test_the_run_lock_is_released_when_writing_the_result_fails(self):
        import fcntl

        seen: list[Path] = []
        with mock.patch("evals.run_task.write_summary", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                self._evaluate(run_attempt=_fake_attempt(seen))

        with open(seen[0] / "run.lock", "r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_a_run_skips_its_sweep_while_another_sweep_is_going(self):
        import fcntl

        old = _old_run(self.scratch, "20261201T000000Z-00000001", age_days=8)
        with open(self.scratch / ".sweep.lock", "a+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self._evaluate()

        self.assertTrue(old.exists())

    def test_kept_and_running_folders_do_not_push_finished_runs_out(self):
        megabyte = 1024 * 1024
        _old_run(self.scratch, "20261210T000000Z-00000001", age_days=3, size=3 * megabyte, keep=True)
        busy = _old_run(self.scratch, "20261210T000000Z-00000002", age_days=3, size=3 * megabyte)
        child = _hold_lock(busy)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        finished = _old_run(self.scratch, "20261212T000000Z-00000003", age_days=1, size=megabyte)

        self._evaluate(max_bytes=2 * megabyte)

        self.assertTrue(finished.exists())

    def test_a_file_system_without_flock_still_runs(self):
        old = _old_run(self.scratch, "20261201T000000Z-00000001", age_days=8)
        unsupported = OSError(37, "No locks available")
        stderr = io.StringIO()
        with mock.patch("evals.run_task.fcntl.flock", side_effect=unsupported), \
             mock.patch("sys.stderr", stderr):
            seen = self._evaluate()

        self.assertIn("could not", stderr.getvalue())
        self.assertTrue(old.exists())
        self.assertFalse((seen[0] / "run.lock").exists())
        self.assertEqual(self._progress_state(), "complete")

    def _progress_state(self):
        status = next((self.root / "results").glob(".bench-progress*"))
        return json.loads(status.read_text())["state"]

    def test_a_sweep_failure_only_warns(self):
        _old_run(self.scratch, "20261201T000000Z-00000001", age_days=8)
        stderr = io.StringIO()
        with mock.patch("evals.run_task._remove_tree", side_effect=PermissionError(13, "Permission denied")), \
             mock.patch("sys.stderr", stderr):
            self._evaluate()

        self.assertIn("could not sweep", stderr.getvalue())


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
             mock.patch("evals.run_task.SandboxPaths.from_repo", return_value=mock.Mock(pi_release=Path("/no-pi-release"))), \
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
