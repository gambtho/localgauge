import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from evals import capture_store
from evals.capture_reconcile import SourceRepo, compare, is_test_path, patch_id, reconcile
from evals.capture_store import CaptureError, CaptureRefused, Store


def _diff(old_line: bytes, new_line: bytes, hunk_header: bytes = b"@@ -1,3 +1,3 @@") -> bytes:
    """A small one-file unified diff changing `x = 1` to *new_line*."""
    return b"".join([
        b"diff --git a/file.py b/file.py\n",
        b"index 1234567..89abcde 100644\n",
        b"--- a/file.py\n",
        b"+++ b/file.py\n",
        hunk_header + b"\n",
        b" context\n",
        b"-" + old_line + b"\n",
        b"+" + new_line + b"\n",
        b" context\n",
    ])


class TestDirectoryRules(unittest.TestCase):
    def test_test_dir(self):
        self.assertTrue(is_test_path("test/foo.py"))

    def test_tests_dir(self):
        self.assertTrue(is_test_path("tests/foo.py"))

    def test_dunder_tests_dir(self):
        self.assertTrue(is_test_path("__tests__/foo.js"))

    def test_spec_dir(self):
        self.assertTrue(is_test_path("spec/foo.rb"))

    def test_testdata_dir(self):
        self.assertTrue(is_test_path("pkg/testdata/golden.txt"))

    def test_nested_test_dir(self):
        self.assertTrue(is_test_path("src/a/test/b.py"))


class TestFilenameRules(unittest.TestCase):
    def test_test_prefix_py(self):
        self.assertTrue(is_test_path("src/test_widget.py"))

    def test_suffix_test_py(self):
        self.assertTrue(is_test_path("src/widget_test.py"))

    def test_suffix_test_go(self):
        self.assertTrue(is_test_path("pkg/widget_test.go"))

    def test_dot_test_ext(self):
        self.assertTrue(is_test_path("src/widget.test.js"))

    def test_dot_spec_ext(self):
        self.assertTrue(is_test_path("src/widget.spec.ts"))

    def test_java_test_suffix(self):
        self.assertTrue(is_test_path("src/main/java/com/example/WidgetTest.java"))

    def test_conftest(self):
        self.assertTrue(is_test_path("tests/conftest.py"))


class TestNegativeExamples(unittest.TestCase):
    def test_contest_py(self):
        self.assertFalse(is_test_path("src/contest.py"))

    def test_testing_md(self):
        self.assertFalse(is_test_path("docs/testing.md"))

    def test_latest_results_py(self):
        self.assertFalse(is_test_path("latest_results.py"))

    def test_plain_module(self):
        self.assertFalse(is_test_path("src/widget.py"))

    def test_test_prefix_non_py(self):
        self.assertFalse(is_test_path("src/test_widget.go"))

    def test_testdata_as_filename_not_dir(self):
        self.assertFalse(is_test_path("src/testdata.py"))

    def test_dot_test_without_ext(self):
        self.assertFalse(is_test_path("src/widget.test"))


class PatchComparisonTests(unittest.TestCase):
    def test_patch_id_empty_input(self):
        self.assertIsNone(patch_id(b""))

    def test_patch_id_whitespace_only_input(self):
        self.assertIsNone(patch_id(b"   \n\t\n  \n"))

    def test_patch_id_ignores_whitespace_in_changed_lines(self):
        base = _diff(b"x = 1", b"x = 2")
        spaced = _diff(b"x = 1", b"x   =   2")
        self.assertIsNotNone(patch_id(base))
        self.assertEqual(patch_id(base), patch_id(spaced))

    def test_patch_id_ignores_hunk_line_numbers(self):
        base = _diff(b"x = 1", b"x = 2", b"@@ -1,3 +1,3 @@")
        shifted = _diff(b"x = 1", b"x = 2", b"@@ -42,3 +42,3 @@")
        self.assertEqual(patch_id(base), patch_id(shifted))

    def test_patch_id_differs_when_changed_line_differs(self):
        base = _diff(b"x = 1", b"x = 2")
        other = _diff(b"x = 1", b"x = 3")
        self.assertNotEqual(patch_id(base), patch_id(other))

    def test_compare_kept_for_whitespace_only_difference(self):
        base = _diff(b"x = 1", b"x = 2")
        spaced = _diff(b"x = 1", b"x   =   2")
        self.assertEqual(compare(base, spaced, None), "kept")

    def test_compare_reworked_for_real_difference(self):
        base = _diff(b"x = 1", b"x = 2")
        other = _diff(b"x = 1", b"x = 3")
        self.assertEqual(compare(base, other, None), "reworked")

    def test_compare_missing_delegate_matching_hash(self):
        landed = _diff(b"x = 1", b"x = 2")
        digest = hashlib.sha256(landed).hexdigest()
        self.assertEqual(compare(landed, None, digest), "kept")

    def test_compare_missing_delegate_mismatching_hash(self):
        landed = _diff(b"x = 1", b"x = 2")
        self.assertIsNone(compare(landed, None, hashlib.sha256(b"other").hexdigest()))



def _git(cwd, *arguments):
    return subprocess.run(
        ["git", *arguments], cwd=cwd, env=capture_store._git_environment(),
        text=True, capture_output=True, check=True,
    ).stdout.strip()


def _commit(repo, message, when):
    stamp = f"@{int(when.timestamp())} +0000"
    environment = {**capture_store._git_environment(), "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    _git(repo, "add", "-A")
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-q", "--no-gpg-sign", "-m", message],
        cwd=repo, env=environment, check=True, capture_output=True,
    )
    return _git(repo, "rev-parse", "HEAD")


STARTED = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
PUBLIC_URL = "https://github.com/example/project"


class SourceFixture(unittest.TestCase):
    """A store plus a local source repository with dated commits."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        if capture_store._enclosing_work_tree(self.root / "x") is not None:
            self.skipTest("temporary directory is inside a Git work tree")
        self.store_path = self.root / "store"
        capture_store.init_store(self.store_path)
        self.store = Store.open(self.store_path)
        (self.store_path / "config" / "public-remotes.txt").write_text(PUBLIC_URL + "\n")
        self.repo = self.root / "source"
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "--template=", "-b", "main")
        (self.repo / "calc.py").write_text("def answer():\n    return 1\n")
        (self.repo / "notes.md").write_text("# Notes\n")
        self.start = _commit(self.repo, "start", STARTED - timedelta(days=1))
        _git(self.repo, "remote", "add", "origin", PUBLIC_URL)
        self.checks = []

    def tearDown(self):
        self.temporary.cleanup()

    def resolver(self, _task):
        return SourceRepo(self.repo, "refs/heads/main")

    def checker(self, tree, command, timeout):
        self.checks.append(sorted(path.name for path in tree.iterdir()))
        completed = subprocess.run(list(command), cwd=tree, capture_output=True, timeout=timeout, check=False)
        return {"passed": completed.returncode == 0, "returncode": completed.returncode, "timed_out": False}

    def worker_diff(self, base, edits):
        """Diff of edits applied at base, made the way delegate makes it, without touching main."""
        scratch = self.root / f"worker-{len(list(self.root.iterdir()))}"
        _git(self.root, "clone", "-q", str(self.repo), str(scratch))
        _git(scratch, "checkout", "-q", base)
        for name, text in edits.items():
            (scratch / name).parent.mkdir(parents=True, exist_ok=True)
            (scratch / name).write_text(text)
        _git(scratch, "add", "-A")
        return _git(scratch, "diff", "--cached", "--binary") + "\n"

    def capture(self, run_id, diff, files, *, task="Make answer() return 2.", ref=None, status="passed",
                started=STARTED, allowed=("calc.py", "tests"), attempts=True):
        record = {
            "schema_version": 2, "record_type": "delegation_result", "run_id": run_id, "status": status,
            "repo": str(self.repo), "ref": ref or self.start, "profile": "pi-local",
            "files_changed": list(files), "diff": diff, "diff_encoding": "utf-8",
            "independent_tests": {"passed": status == "passed"},
            "attempts": [{"attempt": 1}] if attempts else [],
        }
        return capture_store.record_delegate_run(
            self.store, repo=self.repo, task=task, plan=None, allowed_paths=allowed,
            test_command=("python3", "-m", "unittest", "discover", "-s", "tests"), timeout_seconds=60,
            record=record, started_at=started.strftime("%Y-%m-%dT%H:%M:%SZ"), probe=lambda _url: True,
        )

    def reconcile(self, now=STARTED + timedelta(days=1)):
        return reconcile(self.store, now=now, resolver=self.resolver, checker=self.checker)

    def run_doc(self, run_id):
        [path] = (self.store_path / "runs").glob(f"*/*/{run_id}.json")
        return json.loads(path.read_text())

    def task_doc(self, task_id):
        return json.loads((self.store_path / "tasks" / "public" / task_id / "capture.json").read_text())

    FIX = "def answer():\n    return 2\n"
    TEST = (
        "import unittest\nimport calc\n\n\nclass T(unittest.TestCase):\n"
        "    def test_answer(self):\n        self.assertEqual(calc.answer(), 2)\n"
    )


class ReconcileTests(SourceFixture):
    def test_kept_run_builds_a_ready_task(self):
        edits = {"calc.py": self.FIX, "tests/test_calc.py": self.TEST}
        diff = self.worker_diff(self.start, edits)
        captured = self.capture("delegate-1", diff, ["calc.py", "tests/test_calc.py"])
        for name, text in edits.items():
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_text(text.replace("    return 2", "    return  2"))  # whitespace only
        landed = _commit(self.repo, "land", STARTED + timedelta(hours=2))

        report = self.reconcile()

        self.assertEqual([(c.run_id, c.outcome, c.task_state) for c in report.changes], [("delegate-1", "kept", "ready")])
        run = self.run_doc("delegate-1")
        self.assertEqual((run["outcome"], run["landed_commit"]), ("kept", landed))
        task = self.task_doc(captured.task_id)
        self.assertEqual((task["state"], task["check"], task["reference_commit"]), ("ready", "tests", landed))
        self.assertFalse(task["start_check"]["passed"])
        self.assertTrue(task["reference_check"]["passed"])
        task_dir = self.store_path / "tasks" / "public" / captured.task_id
        self.assertIn("tests/test_calc.py", (task_dir / "hidden.patch").read_text())
        self.assertNotIn("calc.py\n", (task_dir / "hidden.patch").read_text().replace("test_calc.py\n", ""))
        self.assertIn("b/calc.py", (task_dir / "reference.patch").read_text())
        self.assertEqual(_git(self.store_path, "log", "-1", "--format=%s"), f"capture: reconcile {captured.task_id}")
        self.assertEqual(_git(self.store_path, "status", "--porcelain", "--", "runs", "tasks"), "")

    def test_a_failing_checker_leaves_the_task_candidate(self):
        edits = {"calc.py": self.FIX, "tests/test_calc.py": self.TEST}
        captured = self.capture("delegate-1", self.worker_diff(self.start, edits), list(edits))
        for name, text in edits.items():
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_text(text)
        _commit(self.repo, "land", STARTED + timedelta(hours=2))

        def broken(_tree, _command, _timeout):
            raise OSError("sandbox missing")

        report = reconcile(self.store, now=STARTED + timedelta(days=1), resolver=self.resolver, checker=broken)

        self.assertEqual([(c.outcome, c.task_state) for c in report.changes], [("kept", "candidate")])
        task = self.task_doc(captured.task_id)
        self.assertEqual(task["start_check"], {"passed": False, "returncode": None, "timed_out": False, "error": "OSError"})

    def test_glob_characters_in_file_names_match_literally(self):
        diff = self.worker_diff(self.start, {"item[1].txt": "one\n"})
        self.capture("delegate-1", diff, ["item[1].txt"], allowed=("item[1].txt",))
        (self.repo / "item1.txt").write_text("other\n")
        _commit(self.repo, "lookalike", STARTED + timedelta(hours=1))
        (self.repo / "item[1].txt").write_text("one\n")
        landed = _commit(self.repo, "land", STARTED + timedelta(hours=2))
        [change] = self.reconcile().changes
        self.assertEqual((change.outcome, self.run_doc("delegate-1")["landed_commit"]), ("kept", landed))

    def test_same_second_commits_pick_the_first_in_history(self):
        diff = self.worker_diff(self.start, {"calc.py": self.FIX})
        self.capture("delegate-1", diff, ["calc.py"])
        when = STARTED + timedelta(hours=1)
        (self.repo / "calc.py").write_text(self.FIX)
        first = _commit(self.repo, "land", when)
        (self.repo / "calc.py").write_text("def answer():\n    return 3\n")
        _commit(self.repo, "follow-up", when)
        [change] = self.reconcile().changes
        self.assertEqual((change.outcome, self.run_doc("delegate-1")["landed_commit"]), ("kept", first))

    def test_missing_start_commit_keeps_the_task_candidate(self):
        edits = {"calc.py": self.FIX, "tests/test_calc.py": self.TEST}
        captured = self.capture("delegate-1", self.worker_diff(self.start, edits), list(edits), ref="f" * 40)
        for name, text in edits.items():
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_text(text)
        _commit(self.repo, "land", STARTED + timedelta(hours=2))
        [change] = self.reconcile().changes
        self.assertEqual((change.outcome, change.task_state), ("kept", "candidate"))
        self.assertEqual(self.checks, [])
        self.assertEqual(self.task_doc(captured.task_id)["check_skipped"], "start commit not in the source repository")

    def test_binary_patches_are_never_stored(self):
        captured = self.capture("delegate-1", self.worker_diff(self.start, {"calc.py": self.FIX}), ["calc.py"],
                                allowed=("calc.py", "tests", "logo.bin"))
        (self.repo / "calc.py").write_text(self.FIX)
        (self.repo / "logo.bin").write_bytes(bytes(range(256)))
        _commit(self.repo, "land", STARTED + timedelta(hours=1))
        [change] = self.reconcile().changes
        self.assertEqual(change.outcome, "kept")
        task_dir = self.store_path / "tasks" / "public" / captured.task_id
        self.assertEqual(sorted(path.name for path in task_dir.iterdir()), ["TASK.md", "capture.json"])
        self.assertEqual(self.task_doc(captured.task_id)["check_skipped"], "binary patch")

    def test_shallow_source_leaves_runs_pending(self):
        self.capture("delegate-1", self.worker_diff(self.start, {"calc.py": self.FIX}), ["calc.py"])
        (self.repo / "calc.py").write_text(self.FIX)
        _commit(self.repo, "land", STARTED + timedelta(hours=1))
        shallow = self.root / "shallow"
        _git(self.root, "clone", "-q", "--depth", "1", "--no-local", str(self.repo), str(shallow))
        report = reconcile(self.store, now=STARTED + timedelta(days=30), checker=self.checker,
                           resolver=lambda _task: SourceRepo(shallow, "HEAD"))
        self.assertEqual([c.outcome for c in report.skipped], ["pending"])
        self.assertIn("shallow", report.skipped[0].detail)

    def test_squash_of_several_runs_on_a_side_branch_keeps_each_run(self):
        _git(self.repo, "checkout", "-q", "-b", "lane")
        first = self.worker_diff(self.start, {"calc.py": self.FIX})
        self.capture("delegate-1", first, ["calc.py"])
        (self.repo / "calc.py").write_text(self.FIX)
        lane_commit = _commit(self.repo, "lane 1", STARTED + timedelta(minutes=5))
        second = self.worker_diff(lane_commit, {"notes.md": "# Notes\n\nMore.\n"})
        self.capture("delegate-2", second, ["notes.md"], task="Extend the notes.", ref=lane_commit,
                     started=STARTED + timedelta(minutes=10), allowed=("notes.md",))
        _git(self.repo, "checkout", "-q", "main")
        (self.repo / "calc.py").write_text(self.FIX)
        (self.repo / "notes.md").write_text("# Notes\n\nMore.\n")
        (self.repo / "other.txt").write_text("unrelated\n")
        _commit(self.repo, "squash", STARTED + timedelta(hours=3))
        _git(self.repo, "branch", "-q", "-D", "lane")

        report = self.reconcile()

        self.assertEqual(sorted((c.run_id, c.outcome) for c in report.changes),
                         [("delegate-1", "kept"), ("delegate-2", "kept")])

    def test_landed_change_that_differs_is_reworked(self):
        diff = self.worker_diff(self.start, {"calc.py": self.FIX})
        self.capture("delegate-1", diff, ["calc.py"])
        (self.repo / "calc.py").write_text("def answer():\n    return 1 + 1\n")
        _commit(self.repo, "land", STARTED + timedelta(hours=1))
        self.assertEqual([c.outcome for c in self.reconcile().changes], ["reworked"])

    def test_commits_before_the_run_or_after_14_days_do_not_count(self):
        diff = self.worker_diff(self.start, {"calc.py": self.FIX})
        self.capture("delegate-1", diff, ["calc.py"])
        (self.repo / "calc.py").write_text(self.FIX)
        _commit(self.repo, "late", STARTED + timedelta(days=15))

        report = self.reconcile(now=STARTED + timedelta(days=3))
        self.assertEqual([(c.outcome, c.detail) for c in report.skipped], [("pending", "nothing landed yet")])
        self.assertEqual(self.run_doc("delegate-1")["outcome"], "pending")

        report = self.reconcile(now=STARTED + timedelta(days=16))
        self.assertEqual([c.outcome for c in report.changes], ["rejected"])
        self.assertEqual(self.reconcile(now=STARTED + timedelta(days=17)).changes, [])

    def test_setup_error_run_gets_no_diff_and_shares_the_retry_task(self):
        failed = self.capture("delegate-1", "", [], status="error", attempts=False)
        retried = self.capture("delegate-2", self.worker_diff(self.start, {"calc.py": self.FIX}), ["calc.py"])
        self.assertEqual(failed.task_id, retried.task_id)
        (self.repo / "calc.py").write_text(self.FIX)
        _commit(self.repo, "land", STARTED + timedelta(hours=1))

        report = self.reconcile()

        self.assertEqual(sorted((c.run_id, c.outcome, c.detail.split()[0]) for c in report.changes),
                         [("delegate-1", "no-diff", "setup-error"), ("delegate-2", "kept", "landed")])
        [row] = capture_store.count_runs(self.store)
        self.assertEqual(row["outcome"], {"kept": 1, "reworked": 0, "rejected": 0, "pending": 0, "no-diff": 1})
        self.assertEqual((row["n3"], row["final"]), (1, True))

    def test_missing_transcript_falls_back_to_the_diff_hash(self):
        diff = self.worker_diff(self.start, {"calc.py": self.FIX})
        self.capture("delegate-1", diff, ["calc.py"])
        (self.store_path / "transcripts" / "delegate-1.json").unlink()
        (self.repo / "calc.py").write_text(self.FIX.replace("2", " 2"))
        _commit(self.repo, "land", STARTED + timedelta(hours=1))
        report = self.reconcile()
        self.assertEqual([c.outcome for c in report.skipped], ["pending"])
        self.assertIn("transcript is gone", report.skipped[0].detail)

    def test_unavailable_source_leaves_runs_pending(self):
        self.capture("delegate-1", self.worker_diff(self.start, {"calc.py": self.FIX}), ["calc.py"])

        def missing(_task):
            raise CaptureError("no local path for private:x")

        report = reconcile(self.store, now=STARTED + timedelta(days=30), resolver=missing, checker=self.checker)
        self.assertEqual([c.detail for c in report.skipped], ["source unavailable: no local path for private:x"])
        self.assertEqual(self.run_doc("delegate-1")["outcome"], "pending")


class OverrideAndCountTests(SourceFixture):
    def test_latest_override_wins_and_count_shows_it(self):
        diff = self.worker_diff(self.start, {"calc.py": self.FIX})
        self.capture("delegate-1", diff, ["calc.py"])
        (self.repo / "calc.py").write_text("def answer():\n    return 1 + 1\n")
        _commit(self.repo, "land", STARTED + timedelta(hours=1))
        self.reconcile()
        [row] = capture_store.count_runs(self.store)
        self.assertEqual((row["outcome"]["reworked"], row["n3"], row["overrides"]), (1, 0, 0))

        with mock.patch("evals.capture_store.utc_now", return_value="2026-12-10T01:00:00Z"):
            capture_store.record_override(self.store, "delegate-1", "kept", "Same change, squashed with a rename.")
        with mock.patch("evals.capture_store.utc_now", return_value="2026-12-10T02:00:00Z"):
            capture_store.record_override(self.store, "delegate-1", "rejected", "Reverted later.")
        with mock.patch("evals.capture_store.utc_now", return_value="2026-12-10T03:00:00Z"):
            name = capture_store.record_override(self.store, "delegate-1", "kept", "Kept after all.")

        self.assertTrue(name.startswith("overrides/delegate-1-20261210T030000Z"))
        override = json.loads((self.store_path / name).read_text())
        self.assertEqual((override["by"], override["training"], override["canary"]), ("tom", "excluded", self.store.canary))
        [row] = capture_store.count_runs(self.store)
        self.assertEqual((row["outcome"]["kept"], row["outcome"]["reworked"], row["n3"], row["overrides"]), (1, 0, 1, 1))
        self.assertEqual(self.run_doc("delegate-1")["outcome"], "reworked")
        self.assertEqual(_git(self.store_path, "log", "-1", "--format=%s"), "capture: override delegate-1")

    def test_same_second_overrides_apply_in_write_order(self):
        self.capture("delegate-1", self.worker_diff(self.start, {"calc.py": self.FIX}), ["calc.py"])
        with mock.patch("evals.capture_store.utc_now", return_value="2026-12-10T01:00:00Z"):
            for outcome in ("kept", "rejected", "reworked", "rejected", "reworked", "rejected",
                            "reworked", "rejected", "reworked", "rejected", "kept"):
                capture_store.record_override(self.store, "delegate-1", outcome, "Changed my mind.")
        self.assertEqual(capture_store.load_overrides(self.store)["delegate-1"]["outcome"], "kept")

    def test_failed_write_keeps_the_previous_file(self):
        target = self.store_path / "runs" / "keep.json"
        capture_store._write_private(self.store_path, "runs/keep.json", b"old\n")
        with mock.patch("os.replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            capture_store._write_private(self.store_path, "runs/keep.json", b"new\n")
        self.assertEqual(target.read_bytes(), b"old\n")
        self.assertEqual(sorted(path.name for path in target.parent.iterdir()), ["keep.json"])

    def test_override_validates_its_input_and_scans_the_reason(self):
        self.capture("delegate-1", self.worker_diff(self.start, {"calc.py": self.FIX}), ["calc.py"])
        with self.assertRaisesRegex(CaptureError, "no captured run"):
            capture_store.record_override(self.store, "delegate-9", "kept", "why")
        with self.assertRaisesRegex(CaptureError, "--outcome"):
            capture_store.record_override(self.store, "delegate-1", "pending", "why")
        with self.assertRaisesRegex(CaptureError, "--reason"):
            capture_store.record_override(self.store, "delegate-1", "kept", "  ")
        with self.assertRaisesRegex(CaptureRefused, "home-path"):
            capture_store.record_override(self.store, "delegate-1", "kept", "See /" + "home/someone/notes.")
        self.assertEqual(list((self.store_path / "overrides").glob("*.json")) if (self.store_path / "overrides").exists() else [], [])

    def test_n3_counts_each_local_passed_kept_task_once_per_week(self):
        diff = self.worker_diff(self.start, {"calc.py": self.FIX})
        self.capture("delegate-1", diff, ["calc.py"])
        self.capture("delegate-2", diff, ["calc.py"], started=STARTED + timedelta(minutes=1))
        self.capture("delegate-3", diff, ["calc.py"], status="failed", started=STARTED + timedelta(minutes=2))
        (self.repo / "calc.py").write_text(self.FIX)
        _commit(self.repo, "land", STARTED + timedelta(hours=1))
        self.reconcile()
        [row] = capture_store.count_runs(self.store)
        self.assertEqual(row["outcome"]["kept"], 3)
        self.assertEqual(row["n3"], 1)
        self.assertEqual((row["endpoint"], row["local_share"]), ({"local": 3, "hosted": 0}, 1.0))

    def test_unverified_kept_run_is_its_own_verdict_and_not_counted(self):
        diff = self.worker_diff(self.start, {"calc.py": self.FIX})
        self.capture("delegate-1", diff, ["calc.py"], status="unverified")
        (self.repo / "calc.py").write_text(self.FIX)
        _commit(self.repo, "land", STARTED + timedelta(hours=1))
        self.reconcile()
        [row] = capture_store.count_runs(self.store)
        self.assertEqual(row["outcome"]["kept"], 1)
        self.assertEqual(row["verdict"], {"passed": 0, "unverified": 1, "failed": 0, "error": 0})
        self.assertEqual(row["n3"], 0)

    def test_hosted_runs_do_not_count(self):
        diff = self.worker_diff(self.start, {"calc.py": self.FIX})
        self.capture("delegate-1", diff, ["calc.py"])
        [path] = (self.store_path / "runs").glob("*/*/delegate-1.json")
        run = json.loads(path.read_text())
        run.update({"endpoint_class": "hosted", "outcome": "kept"})
        path.write_text(json.dumps(run))
        [row] = capture_store.count_runs(self.store)
        self.assertEqual((row["outcome"]["kept"], row["n3"], row["local_share"]), (1, 0, 0.0))

    def test_cli_reconcile_override_and_count(self):
        diff = self.worker_diff(self.start, {"calc.py": self.FIX})
        self.capture("delegate-1", diff, ["calc.py"])
        (self.repo / "calc.py").write_text(self.FIX)
        _commit(self.repo, "land", STARTED + timedelta(hours=1))

        def run(*arguments):
            output = io.StringIO()
            with redirect_stdout(output), \
                    mock.patch("evals.capture_reconcile.default_resolver", return_value=self.resolver):
                code = capture_store.main(["--store", str(self.store_path), *arguments])
            return code, output.getvalue()

        code, output = run("reconcile")
        self.assertEqual(code, 0)
        self.assertRegex(output, r"delegate-1\s+task \w+\s+kept\s+landed in \w{12}")
        code, output = run("count")
        self.assertIn("kept 1 reworked 0 rejected 0 pending 0 no-diff 0", output)
        self.assertIn("(local 100%)  | overrides 0  | N3 1 (final)", output)
        code, output = run("override", "delegate-1", "--outcome", "reworked", "--reason", "Tidied by hand.")
        self.assertEqual(code, 0)
        self.assertIn("recorded overrides/delegate-1-", output)
        code, output = run("count", "--json")
        [row] = json.loads(output)
        self.assertEqual((row["n3"], row["overrides"], row["outcome"]["reworked"]), (0, 1, 1))
        code, output = run("reconcile")
        self.assertEqual(output, "no pending runs\n")


class HostedRefusalTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        if capture_store._enclosing_work_tree(self.root / "x") is not None:
            self.skipTest("temporary directory is inside a Git work tree")
        capture_store.init_store(self.root / "store")
        self.store = Store.open(self.root / "store")

    def tearDown(self):
        self.temporary.cleanup()

    def test_hosted_profiles_never_get_a_private_task(self):
        repo = self.root / "private-repo"
        repo.mkdir()
        _git(repo, "init", "-q", "--template=")
        (repo / "a.py").write_text("x = 1\n")
        ref = _commit(repo, "start", STARTED)
        captured = capture_store.record_delegate_run(
            self.store, repo=repo, task="Fix x.", plan=None, allowed_paths=("a.py",),
            test_command=("python3", "-m", "unittest"), timeout_seconds=60,
            record={"run_id": "delegate-1", "ref": ref, "status": "passed", "files_changed": [], "diff": ""},
            started_at="2026-12-09T12:00:00Z",
        )
        self.assertEqual(captured.visibility, "private")
        for profile in ("pi-hosted-executor", "hosted-responses", "gateway-hosted"):
            with self.subTest(profile), self.assertRaisesRegex(CaptureError, "refusing to give a private task"):
                capture_store.task_for_profile(self.store, captured.task_id, profile)
        self.assertEqual(capture_store.task_for_profile(self.store, captured.task_id, "pi-local").name, captured.task_id)
        capture_store.refuse_hosted_private("public", "pi-hosted-executor")


if __name__ == "__main__":
    unittest.main()
