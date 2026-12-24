import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals import delegate, real_tasks, task
from evals.task import _git_environment, FixtureSpec, load_fixture_spec, prepare_attempt, snapshot_tree, verify_attempt


def init_repo(root: Path) -> None:
    environment = _git_environment()
    subprocess.run(["git", "init", "-q", "--template="], cwd=root, env=environment, check=True)
    subprocess.run(["git", "config", "user.email", "eval@example.invalid"], cwd=root, env=environment, check=True)
    subprocess.run(["git", "config", "user.name", "Evaluation"], cwd=root, env=environment, check=True)
    subprocess.run(["git", "add", "."], cwd=root, env=environment, check=True)
    subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "baseline"], cwd=root, env=environment, check=True)


class GitMaintenanceTests(unittest.TestCase):
    def packs_after_commit(self, environment: dict[str, str]) -> list[Path]:
        """Commit in a repository where git's automatic cleanup is due, and return the packs it wrote."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            # git counts the loose objects in one folder, objects/17, to decide that cleanup is due.
            names = (f"{number}\n".encode() for number in range(10_000))
            due = [name for name in names if hashlib.sha1(b"blob %d\0" % len(name) + name).hexdigest().startswith("17")]
            for number, content in enumerate(due[:4]):
                (root / f"{number}.txt").write_bytes(content)

            def git(*arguments: str) -> None:
                subprocess.run(["git", *arguments], cwd=root, env=environment, check=True, capture_output=True)

            git("init", "-q", "--template=")
            for name, value in (("user.email", "eval@example.invalid"), ("user.name", "Evaluation"),
                                ("gc.auto", "1"), ("gc.autoDetach", "false"), ("maintenance.auto", "true"),
                                ("maintenance.autoDetach", "false"), ("maintenance.strategy", "gc")):
                git("config", name, value)
            git("add", ".")
            git("commit", "--no-gpg-sign", "-qm", "baseline")
            return list((root / ".git" / "objects" / "pack").glob("*.pack"))

    def test_harness_git_never_starts_background_cleanup(self):
        unprotected = {name: value for name, value in _git_environment().items() if not name.startswith("GIT_CONFIG_")}
        unprotected.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        self.assertTrue(self.packs_after_commit(unprotected), "cleanup was not due, so this test proves nothing")

        for module in (task, real_tasks, delegate):
            with self.subTest(module=module.__name__):
                self.assertEqual(self.packs_after_commit(module._git_environment()), [])


class FixtureSpecTests(unittest.TestCase):
    def test_loads_language_and_test_command_from_acceptance(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            fixture = Path(temporary_dir)
            (fixture / "TASK.md").write_text("Fix it.\n")
            (fixture / "implementation.py").write_text("pass\n")
            (fixture / "test_impl.py").write_text("def test_ok(): pass\n")
            (fixture / "acceptance.json").write_text(json.dumps({
                "name": "python-sample",
                "language": "python",
                "test_command": ["pytest", "-q"],
                "allowed_paths": ["implementation.py"],
                "test_paths": ["test_impl.py"],
                "criteria": ["pytest -q passes"],
            }))

            spec = load_fixture_spec(fixture)

            self.assertEqual(spec.language, "python")
            self.assertEqual(spec.test_command, ("pytest", "-q"))

    def test_loads_fixture_spec_and_hashes_protected_files(self):
        fixture = Path(__file__).resolve().parents[1] / "evals" / "tasks" / "go-bugfix-01"

        spec = load_fixture_spec(fixture)

        self.assertEqual(spec.name, "go-bugfix-01")
        self.assertEqual(spec.allowed_paths, ("intervals/merge.go",))
        self.assertEqual(spec.test_paths, ("intervals/merge_test.go",))
        self.assertEqual(spec.test_sha256["intervals/merge_test.go"], hashlib.sha256(
            (fixture / "intervals/merge_test.go").read_bytes()
        ).hexdigest())

    def test_prepare_attempt_ignores_inherited_git_location(self):
        fixture = Path(__file__).resolve().parents[1] / "evals" / "tasks" / "go-bugfix-01"
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            foreign = root / "foreign-git-dir"
            with mock.patch.dict(
                os.environ,
                {"GIT_DIR": str(foreign), "GIT_WORK_TREE": str(root / "foreign-work-tree")},
            ):
                attempt = prepare_attempt(fixture, root / "attempt")

            self.assertFalse(foreign.exists())
            self.assertTrue((attempt / ".git").is_dir())

    def test_prepare_attempt_copies_fixture_and_commits_baseline(self):
        fixture = Path(__file__).resolve().parents[1] / "evals" / "tasks" / "go-bugfix-01"
        with tempfile.TemporaryDirectory() as temporary_dir:
            parent = Path(temporary_dir)

            attempt = prepare_attempt(fixture, parent / "attempt")

            self.assertFalse((attempt / ".git").is_symlink())
            self.assertEqual(
                subprocess.run(
                    ["git", "status", "--short"], cwd=attempt, text=True,
                    capture_output=True, check=True,
                ).stdout,
                "",
            )
            self.assertEqual(
                subprocess.run(
                    ["git", "log", "-1", "--format=%s"], cwd=attempt, text=True,
                    capture_output=True, check=True,
                ).stdout.strip(),
                "evaluation baseline",
            )


class PolyglotFixtureTests(unittest.TestCase):
    def test_pinned_polyglot_sample_has_five_tasks_per_language(self):
        root = Path(__file__).resolve().parents[1] / "evals" / "tasks" / "polyglot"
        specs = [load_fixture_spec(path) for path in sorted(root.iterdir()) if path.is_dir()]

        self.assertEqual(len(specs), 10)
        self.assertEqual(sum(spec.language == "go" for spec in specs), 5)
        self.assertEqual(sum(spec.language == "python" for spec in specs), 5)
        self.assertTrue((root / "LICENSE").is_file())
        self.assertTrue((root / "SOURCE.md").is_file())


class VerificationTests(unittest.TestCase):
    def make_spec(self, root: Path) -> FixtureSpec:
        test_path = root / "tests" / "behavior_test.go"
        test_path.parent.mkdir(parents=True)
        test_path.write_text("package tests\n")
        (root / "implementation.go").write_text("package example\n")
        return FixtureSpec(
            name="sample",
            task="Fix it.",
            language="go",
            test_command=("go", "test", "./..."),
            allowed_paths=("implementation.go",),
            test_paths=("tests/behavior_test.go",),
            test_sha256={"tests/behavior_test.go": hashlib.sha256(test_path.read_bytes()).hexdigest()},
            file_snapshot=snapshot_tree(root),
        )

    def test_acceptance_passes_only_when_tests_hashes_and_paths_match(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            spec = self.make_spec(root)
            init_repo(root)
            (root / "implementation.go").write_text("package example\n\nconst Fixed = true\n")

            result = verify_attempt(root, spec, test_command=["true"])

            self.assertTrue(result["pass"])
            self.assertEqual(result["failing_criteria"], [])

    def test_acceptance_rejects_changed_protected_test(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            spec = self.make_spec(root)
            init_repo(root)
            (root / "tests" / "behavior_test.go").write_text("changed")

            result = verify_attempt(root, spec, test_command=["true"])

            self.assertFalse(result["pass"])
            self.assertIn("protected_test_hash_mismatch", result["failing_criteria"])

    def test_snapshot_ignores_pytest_metadata_but_rejects_bytecode(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            (root / "implementation.py").write_text("pass\n")
            before = snapshot_tree(root)
            cache = root / ".pytest_cache" / "v" / "cache"
            cache.mkdir(parents=True)
            (cache / "nodeids").write_text("[]\n")
            (root / "__pycache__").mkdir()
            (root / "__pycache__" / "module.pyc").write_bytes(b"cache")

            after = snapshot_tree(root)

            self.assertNotEqual(after, before)
            self.assertNotIn(".pytest_cache/v/cache/nodeids", after)
            self.assertIn("__pycache__/module.pyc", after)

    def test_acceptance_rejects_out_of_scope_diff(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            spec = self.make_spec(root)
            init_repo(root)
            (root / "extra.go").write_text("package example\n")

            result = verify_attempt(root, spec, test_command=["true"])

            self.assertFalse(result["pass"])
            self.assertIn("diff_out_of_scope", result["failing_criteria"])

    def test_acceptance_rejects_file_hidden_by_git_excludes(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            spec = self.make_spec(root)
            init_repo(root)
            (root / "implementation.go").write_text("package example\n\nconst Fixed = true\n")
            (root / "hidden.go").write_text("package example\n")
            (root / ".git" / "info").mkdir(exist_ok=True)
            (root / ".git" / "info" / "exclude").write_text("hidden.go\n")

            result = verify_attempt(root, spec, test_command=["true"])

            self.assertFalse(result["pass"])
            self.assertIn("hidden.go", result["out_of_scope_paths"])
            self.assertIn("diff_out_of_scope", result["failing_criteria"])

    def test_acceptance_rejects_added_special_file(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            spec = self.make_spec(root)
            init_repo(root)
            (root / "implementation.go").write_text("package example\n\nconst Fixed = true\n")
            os.mkfifo(root / "extra.pipe")

            result = verify_attempt(root, spec, test_command=["true"])

            self.assertFalse(result["pass"])
            self.assertIn("extra.pipe", result["out_of_scope_paths"])

    def test_acceptance_records_a_timed_out_test_as_failure(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            spec = self.make_spec(root)
            init_repo(root)
            (root / "implementation.go").write_text("package example\n\nconst Fixed = true\n")

            result = verify_attempt(
                root,
                spec,
                test_command=["python3", "-c", "import time; time.sleep(2)"],
                test_timeout_seconds=0.05,
            )

            self.assertFalse(result["pass"])
            self.assertIn("test_timed_out", result["failing_criteria"])

    def test_acceptance_records_real_test_failure_and_diff(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            spec = self.make_spec(root)
            init_repo(root)
            (root / "implementation.go").write_text("package example\n\nconst Broken = true\n")

            result = verify_attempt(root, spec, test_command=["false"])

            self.assertFalse(result["pass"])
            self.assertIn("test_failed", result["failing_criteria"])
            self.assertIn("implementation.go", result["git_diff"])
            self.assertIn("test", json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    unittest.main()
