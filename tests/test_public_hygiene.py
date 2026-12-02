import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.check_home_paths import find_home_path_lines
from scripts.check_private_terms import read_terms


class HomePathCheckTests(unittest.TestCase):
    def test_detects_wsl_and_forward_windows_home_paths(self):
        paths = (
            "/" + "mnt" + "/c/" + "Users/example/work",
            "/" + "c" + "/" + "Users/example/work",
            "/" + "cygdrive/c/" + "Users/example/work",
            "/" + "var/" + "home/example/work",
            "/" + "export/" + "home/example/work",
            "D:" + "/" + "Users/example/work",
            "c:" + "\\" + "users\\example\\work",
            "/" + "root" + "/.cache/model.gguf",
        )

        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(find_home_path_lines(path.encode()), [1])

    def test_ignores_relative_and_case_distinct_unix_roots(self):
        for path in (b"relative/root/file", b"/ROOT/file", b"/Home/example/file"):
            with self.subTest(path=path):
                self.assertEqual(find_home_path_lines(path), [])


class PrePushHookTests(unittest.TestCase):
    def make_repo(self, root: Path) -> tuple[Path, dict[str, str]]:
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        (root / "scripts").mkdir()
        for name in ("check_home_paths.py", "check_private_terms.py", "pre-push-public-privacy"):
            shutil.copy2(scripts / name, root / "scripts" / name)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "config", "user.email", "eval@example.invalid"], cwd=root, check=True)
        subprocess.run(["git", "config", "user.name", "Evaluation"], cwd=root, check=True)
        denylist = root.parent / (root.name + "-denylist.txt")
        denylist.write_text("private-test-term\n")
        environment = os.environ.copy()
        environment["LOCALGAUGE_PUBLIC_DENYLIST"] = str(denylist)
        return root / "scripts" / "pre-push-public-privacy", environment

    def test_fails_when_existing_remote_revision_is_unavailable(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as temporary:
            root = Path(temporary)
            hook, environment = self.make_repo(root)
            (root / "README.md").write_text("clean\n")
            subprocess.run(["git", "add", "README.md", "scripts"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=root, check=True)
            head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()

            completed = subprocess.run(
                [hook, "origin", "unused"],
                cwd=root,
                env=environment,
                input=f"refs/heads/main {head} refs/heads/main {'1' * 40}\n",
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertNotEqual(completed.returncode, 0)

    def test_new_branch_scans_every_unpublished_commit(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as temporary:
            root = Path(temporary)
            hook, environment = self.make_repo(root)
            (root / "README.md").write_text("clean\n")
            subprocess.run(["git", "add", "README.md", "scripts"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=root, check=True)
            base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
            subprocess.run(["git", "update-ref", "refs/remotes/origin/main", base], cwd=root, check=True)
            (root / "dirty.txt").write_text("private-test-term\n")
            subprocess.run(["git", "add", "dirty.txt"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-qm", "temporary private content"], cwd=root, check=True)
            (root / "dirty.txt").unlink()
            subprocess.run(["git", "add", "-u"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-qm", "remove temporary content"], cwd=root, check=True)
            head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()

            completed = subprocess.run(
                [hook, "origin", "unused"],
                cwd=root,
                env=environment,
                input=f"refs/heads/topic {head} refs/heads/topic {'0' * 40}\n",
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertNotEqual(completed.returncode, 0)


class PrivateTermCheckTests(unittest.TestCase):
    def test_rejects_a_denylist_without_terms(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as temporary:
            path = Path(temporary) / "denylist.txt"
            path.write_text("# comment only\n\n")

            with self.assertRaisesRegex(ValueError, "at least one term"):
                read_terms(path)


if __name__ == "__main__":
    unittest.main()
