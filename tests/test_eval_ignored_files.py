"""Scoring removes the ignored files an attempt leaves behind, and nothing else."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals.real_tasks import RealTaskManifest, evaluate_submission, prepare_real_attempt

GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
HIDDEN_TEST = "from app import answer\nassert answer() == 42\n"
FIXED = "def answer():\n    return 42\n"


def git(root, *arguments):
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *arguments],
                          cwd=root, env=GIT_ENV, check=True, text=True, capture_output=True).stdout


def write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def run_on_host(root, command, env, timeout, network_isolated):
    done = subprocess.run(command, cwd=root, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                          text=True, capture_output=True, timeout=timeout, check=False)
    return {"command": list(command), "returncode": done.returncode, "stdout": done.stdout,
            "stderr": done.stderr, "timed_out": False}


def make_task(root, ignore):
    """Build a one-function repository that ignores the given patterns, and a task that fixes it."""
    source = root / "source"
    write(source, {"app.py": "def answer():\n    return 0\n", "notes.txt": "keep\n",
                   "logs/kept.log": "from the start\n", ".gitignore": ignore})
    git(source, "init", "-q", "--template=")
    git(source, "add", "-A", "-f")
    git(source, "commit", "--no-gpg-sign", "-qm", "start")
    commit = git(source, "rev-parse", "HEAD").strip()
    added = "".join(f"+{line}\n" for line in HIDDEN_TEST.splitlines())
    write(root / "task", {
        "TASK.md": "Return 42.\n",
        "hidden.patch": "diff --git a/hidden_check.py b/hidden_check.py\nnew file mode 100644\n"
                        f"--- /dev/null\n+++ b/hidden_check.py\n@@ -0,0 +1,2 @@\n{added}",
        "reference.patch": "",
        "task.json": json.dumps({
            "schema_version": 1, "name": "answer", "category": "small-bugfix", "prompt_file": "TASK.md",
            "source": {"url": str(source), "license": "MIT", "start_commit": commit, "reference_commit": commit},
            "runtime": {"language": "python", "commands": [[sys.executable, "hidden_check.py"]], "timeout_seconds": 30},
            "paths": {"allowed": ["app.py"], "protected": []},
            "patches": {"hidden": "hidden.patch", "reference": "reference.patch"},
            "acceptance": {"kind": "workspace", "expected_start_failure": "behavioral_test_failed", "require_diff": True},
        }),
    })
    return root / "task"


class IgnoredFilesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def prepare(self, ignore="*.log\n/results/\n"):
        manifest = RealTaskManifest.load(make_task(self.root, ignore) / "task.json")
        self.prepared = prepare_real_attempt(manifest, self.root / "cache", self.root / "attempt")
        self.tree = self.prepared.root

    def score(self):
        return evaluate_submission(self.prepared, self.tree, [], run_on_host)

    def test_a_correct_change_passes_despite_new_ignored_files(self):
        self.prepare()
        write(self.tree, {"app.py": FIXED, "results/run/out.txt": "x", "results/run/.git/HEAD": "x", "debug.log": "x"})

        result = self.score()

        self.assertEqual(result["failing_criteria"], [])
        self.assertEqual(result["changed_paths"], ["app.py"])
        self.assertEqual(result["ignored_files"], {
            "rule": "remove_new", "removed_count": 3,
            "removed": ["debug.log", "results/run/.git/HEAD", "results/run/out.txt"],
        })
        self.assertFalse((self.tree / "debug.log").exists())
        self.assertFalse((self.tree / "results/run/out.txt").exists())

    def test_code_in_a_new_ignored_file_cannot_help(self):
        self.prepare()
        write(self.tree, {"app.py": "from results.helper import answer\n", "results/helper.py": FIXED})

        result = self.score()

        self.assertEqual(result["failing_criteria"], ["behavioral_test_failed"])
        self.assertEqual(result["ignored_files"]["removed"], ["results/helper.py"])

    def test_an_ignored_file_from_the_start_tree_stays(self):
        self.prepare()
        write(self.tree, {"app.py": FIXED, "logs/new.log": "x"})

        result = self.score()

        self.assertTrue(result["pass"])
        self.assertEqual(result["ignored_files"]["removed"], ["logs/new.log"])
        self.assertEqual((self.tree / "logs/kept.log").read_text(), "from the start\n")

    def test_editing_an_ignored_file_from_the_start_tree_is_still_out_of_scope(self):
        self.prepare()
        write(self.tree, {"app.py": FIXED, "logs/kept.log": "edited\n"})

        result = self.score()

        self.assertEqual(result["out_of_scope_paths"], ["logs/kept.log"])
        self.assertEqual((self.tree / "logs/kept.log").read_text(), "edited\n")

    def test_a_new_file_that_is_not_ignored_is_still_out_of_scope(self):
        self.prepare()
        write(self.tree, {"app.py": FIXED, "scratch.txt": "x", "debug.log": "x"})

        result = self.score()

        self.assertEqual(result["failing_criteria"], ["diff_out_of_scope"])
        self.assertEqual(result["out_of_scope_paths"], ["scratch.txt"])
        self.assertTrue((self.tree / "scratch.txt").exists())

    def test_ignore_rules_the_solver_adds_do_not_count(self):
        self.prepare()
        write(self.tree, {"app.py": FIXED, ".gitignore": "*.txt\n", "extra/.gitignore": "*\n", "extra/a.py": "x",
                          "hidden.txt": "x", "debug.log": "x", ".git/info/exclude": "*.txt\n"})

        result = self.score()

        self.assertEqual(result["out_of_scope_paths"], [".gitignore", "extra/.gitignore", "extra/a.py", "hidden.txt"])
        self.assertEqual(result["ignored_files"]["removed"], ["debug.log"])

    def test_the_graders_own_ignore_file_does_not_count(self):
        self.prepare()
        write(self.root / "config", {"git/ignore": "*.txt\n"})
        write(self.tree, {"app.py": FIXED, "scratch.txt": "x"})

        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root / "config")}):
            result = self.score()

        self.assertEqual(result["out_of_scope_paths"], ["scratch.txt"])

    def test_symlinks_are_not_followed(self):
        self.prepare("*.log\nresults\n")
        write(self.root / "outside", {"precious.log": "x"})
        (self.tree / "results").symlink_to(self.root / "outside", target_is_directory=True)
        (self.tree / "linked").symlink_to(self.root / "outside", target_is_directory=True)
        write(self.tree, {"app.py": FIXED})

        result = self.score()

        self.assertTrue((self.root / "outside/precious.log").exists())
        self.assertEqual(result["ignored_files"]["removed"], ["results"])
        self.assertFalse((self.tree / "results").is_symlink())
        self.assertEqual(result["out_of_scope_paths"], ["linked"])

    def test_odd_names_and_read_only_folders_are_removed(self):
        self.prepare()
        names = [":!x.log", "a b\nc.log", "results/mod/locked.txt"]
        write(self.tree, {"app.py": FIXED, **dict.fromkeys(names, "x")})
        (self.tree / "results/mod").chmod(0o555)

        result = self.score()

        self.assertTrue(result["pass"])
        self.assertEqual(result["ignored_files"]["removed"], names)

    def test_the_list_is_capped_but_the_count_is_not(self):
        self.prepare()
        write(self.tree, {"app.py": FIXED, **{f"results/{number:03}": "x" for number in range(120)}})

        ignored = self.score()["ignored_files"]

        self.assertEqual(ignored["removed_count"], 120)
        self.assertEqual(ignored["removed"], [f"results/{number:03}" for number in range(50)])


if __name__ == "__main__":
    unittest.main()
