"""Held-out tasks run from a folder outside any repository, and nothing from them lands in one."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

from evals import run_suite, run_task
from evals.private_tasks import load_private_tasks
from evals.viewer import ViewerIndex
from evals.viewer_html import render_attempt, render_suite
from tests.test_compare_profile import CompareTestCase
from tests.test_eval_ignored_files import FIXED, make_task, run_on_host
from tests.test_eval_run_record import FAKE_PI, REQUEST

MARKER = "HELD-OUT TASK TEXT"


class PrivateTaskTestCase(CompareTestCase):
    def setUp(self):
        super().setUp()
        self.root = self.root.resolve()
        self.tasks = self.root / "private"
        self.add_task("made-up-answer")
        self.tree = self.root / "tree"
        self.tree.mkdir()
        (self.tree / ".git").mkdir()

    def add_task(self, name):
        building = self.root / f"build-{name}"
        made = make_task(building, "*.log\n")
        manifest = json.loads((made / "task.json").read_text())
        (made / "task.json").write_text(json.dumps({**manifest, "name": name}))
        (made / "TASK.md").write_text(f"{MARKER}: return 42.\n")
        hidden = made / "hidden.patch"
        hidden.write_text(hidden.read_text().replace("assert answer() == 42", f"assert answer() == 42, '{MARKER}'"))
        shutil.copytree(made, self.tasks / name)

    def command(self, module, *flags, write=None):
        """Run a command's main() with a made-up Pi and return its exit code and printed text."""
        plan = {"requests": [REQUEST], "write": write or {"app.py": FIXED}, "delete": [], "executable": [],
                "stop_reasons": ["stop"], "sleep": 0}

        def sandbox(_paths, *, task_dir, inner_command, inference_socket=None, extra_env=None, **_options):
            return [sys.executable, "-c", FAKE_PI, json.dumps(plan), str(task_dir), str(inference_socket),
                    extra_env["PI_BENCH_TOKEN_FD"]]

        argv = [module.__name__, "--task-root", str(self.tasks), "--attempts", "1", "--model", "example/model",
                "--base-url", f"http://127.0.0.1:{self.endpoint.server_port}/v1",
                "--shell-limit-seconds", "0", *map(str, flags)]  # The made-up Pi loads no extension.
        printed = io.StringIO()
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.dict(os.environ, {"LOCALGAUGE_CONFIG": str(self.root / "no-config.json")}), \
             mock.patch("evals.run_task.SandboxPaths.from_repo", return_value=mock.Mock(pi_release=self.release)), \
             mock.patch("evals.run_task.build_bwrap_command", side_effect=sandbox), \
             mock.patch("evals.run_task.make_offline_verification_runner", return_value=run_on_host), \
             contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            try:
                code = module.main()
            except SystemExit as stop:
                code = stop.code
        return code, printed.getvalue()

    def private_suite(self, *flags, **options):
        self.output = self.root / "private-results"
        return self.command(run_suite, "--output-dir", self.output, "--scratch-dir", self.root / "scratch",
                            *flags, **options)

    def saved_record(self):
        (path,) = (path for path in self.output.glob("*.json") if path.name not in {"suite-run.json", "summary.json"})
        return json.loads(path.read_text())


class PrivateRunTests(PrivateTaskTestCase):
    def test_a_suite_runs_every_task_in_the_folder_and_records_which_set_it_was(self):
        (self.tasks / "evidence" / "made-up-answer").mkdir(parents=True)
        code, text = self.private_suite()

        self.assertEqual(code, 0, text)
        record = self.saved_record()
        private = load_private_tasks(self.tasks)
        self.assertTrue(record["attempts"][0]["pass"])
        self.assertIs(record["held_out"], True)
        self.assertEqual(record["private_set_sha256"], private.sha256)
        self.assertEqual(record["fixture"], "private/made-up-answer")
        self.assertEqual(record["task_set"], {"id": "private-tasks", "version": private.versions["made-up-answer"]})
        summary = json.loads((self.output / "summary.json").read_text())
        self.assertEqual(summary["task_set"], {"id": "private-tasks", "version": private.sha256})
        self.assertIs(summary["held_out"], True)

    def test_no_result_file_names_the_folder(self):
        code, text = self.private_suite()
        self.assertEqual(code, 0, text)

        for path in self.output.iterdir():
            self.assertNotIn(str(self.tasks), path.read_text(), path.name)

    def test_an_error_that_names_the_folder_is_saved_without_it(self):
        (self.tasks / "made-up-answer" / "setup.patch").write_text("not a patch\n")
        manifest = self.tasks / "made-up-answer" / "task.json"
        document = json.loads(manifest.read_text())
        document["patches"]["setup"] = "setup.patch"
        manifest.write_text(json.dumps(document))
        self.private_suite()

        record = self.saved_record()
        self.assertIn("<private-tasks>/made-up-answer/setup.patch", record["aborted"])

    def test_resume_skips_a_finished_private_task(self):
        self.assertEqual(self.private_suite()[0], 0)
        before = sorted(self.output.iterdir())

        code, text = self.private_suite("--resume")

        self.assertEqual(code, 0, text)
        self.assertEqual(sorted(self.output.iterdir()), before)

    def test_one_task_can_be_chosen_by_name(self):
        self.add_task("made-up-other")
        code, text = self.private_suite("made-up-other")

        self.assertEqual(code, 0, text)
        self.assertEqual(self.saved_record()["task"], "made-up-other")

    def test_run_task_takes_a_private_task_by_name(self):
        self.output = self.root / "single"
        code, text = self.command(run_task, "--fixture", "made-up-answer", "--output-dir", self.output,
                                  "--scratch-dir", self.root / "scratch")

        self.assertEqual(code, 0, text)
        self.assertEqual(self.saved_record()["private_set_sha256"], load_private_tasks(self.tasks).sha256)

    def test_a_public_task_says_it_is_not_held_out(self):
        record = self.run_task()

        self.assertIs(record["held_out"], False)
        self.assertNotIn("private_set_sha256", record)

    def test_without_the_option_a_folder_outside_the_repository_is_still_refused(self):
        with self.assertRaisesRegex(ValueError, "outside an allow-listed suite"):
            run_suite._resolve_fixture(self.tasks / "made-up-answer")

    def test_the_set_hash_changes_with_any_task_file_and_not_with_the_notes_beside_them(self):
        before = load_private_tasks(self.tasks).sha256
        (self.tasks / "catalogue.json").write_text("{}")
        self.assertEqual(load_private_tasks(self.tasks).sha256, before)

        (self.tasks / "made-up-answer" / "TASK.md").write_text("Return 43.\n")
        self.assertNotEqual(load_private_tasks(self.tasks).sha256, before)

    def test_a_task_outside_the_folder_and_a_renamed_one_are_refused(self):
        private = load_private_tasks(self.tasks)
        for value in ("missing", "../build-made-up-answer/task", str(self.root / "build-made-up-answer" / "task")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "not in the private task folder"):
                private.select(value)
        (self.tasks / "made-up-answer").rename(self.tasks / "renamed")
        with self.assertRaisesRegex(ValueError, "folder name"):
            load_private_tasks(self.tasks)


class GuardTests(PrivateTaskTestCase):
    def refused(self, module, *flags, reason):
        before = {path for path in self.root.rglob("*")}
        code, text = self.command(module, *flags)
        self.assertEqual(code, 2, text)
        self.assertIn(reason, text)
        self.assertEqual({path for path in self.root.rglob("*")}, before)

    def test_results_scratch_and_cache_inside_a_git_work_tree_are_refused_before_anything_is_written(self):
        outside = self.root / "outside"
        link = self.root / "link"
        link.symlink_to(self.tree)
        for inside in (self.tree / "new" / "folder", link / "results"):
            for label, folders in {
                "results folder": (inside, outside), "scratch folder": (outside, inside),
            }.items():
                for module, fixture in ((run_suite, ()), (run_task, ("--fixture", "made-up-answer"))):
                    with self.subTest(inside=inside, label=label, module=module.__name__):
                        self.refused(module, *fixture, "--output-dir", folders[0], "--scratch-dir", folders[1],
                                     reason=f"{label} is inside a Git work tree")
        self.refused(run_task, "--fixture", "made-up-answer", "--output-dir", outside, "--scratch-dir", outside,
                     "--cache-dir", self.tree, reason="cache folder is inside a Git work tree")

    def test_a_linked_worktree_whose_git_entry_is_a_file_counts(self):
        (self.tree / ".git").rmdir()
        (self.tree / ".git").write_text("gitdir: /elsewhere\n")
        self.refused(run_suite, "--output-dir", self.tree, "--scratch-dir", self.root / "s",
                     reason="inside a Git work tree")

    def test_the_default_results_folder_is_refused_because_it_is_in_the_checkout(self):
        self.refused(run_suite, "--scratch-dir", self.root / "s", reason="results folder is inside the Localgauge checkout")
        self.refused(run_task, "--fixture", "made-up-answer", "--scratch-dir", self.root / "s",
                     reason="results folder is inside the Localgauge checkout")

    def test_the_checkout_is_refused_even_without_its_git_folder(self):
        copy = self.root / "unpacked-release"
        copy.mkdir()
        with mock.patch("evals.private_tasks.REPO_ROOT", copy):
            self.refused(run_suite, "--output-dir", copy / "results", "--scratch-dir", self.root / "s",
                         reason="results folder is inside the Localgauge checkout")

    def test_the_temporary_folder_counts_because_grading_copies_hidden_files_there(self):
        with mock.patch.object(tempfile, "tempdir", str(self.tree)):
            self.refused(run_suite, "--output-dir", self.root / "r", "--scratch-dir", self.root / "s",
                         reason="temporary folder is inside a Git work tree")

    def test_a_cache_that_links_into_a_git_work_tree_is_refused(self):
        for name in ("go-mod", "sources"):
            cache = self.root / f"cache-{name}"
            cache.mkdir()
            (cache / name).symlink_to(self.tree)
            with self.subTest(name=name):
                self.refused(run_task, "--fixture", "made-up-answer", "--output-dir", self.root / "r",
                             "--scratch-dir", self.root / "s", "--cache-dir", cache,
                             reason="cache folder is inside a Git work tree")

    def test_one_task_that_is_its_own_repository_is_refused(self):
        (self.tasks / "made-up-answer" / ".git").mkdir()
        self.refused(run_suite, "--output-dir", self.root / "r", "--scratch-dir", self.root / "s",
                     reason="private task folder is inside a Git work tree")

    def test_a_task_folder_inside_a_git_work_tree_is_refused(self):
        shutil.move(self.tasks, self.tree / "private")
        self.tasks = self.tree / "private"
        self.refused(run_suite, "--output-dir", self.root / "r", "--scratch-dir", self.root / "s",
                     reason="private task folder is inside a Git work tree")


class NoTaskTextTests(PrivateTaskTestCase):
    def test_summaries_and_the_viewer_leave_private_task_text_out(self):
        wrong = f"def answer():\n    return 1  # {MARKER}\n"
        self.assertEqual(self.private_suite(write={"app.py": wrong})[0], 0)
        record = self.saved_record()
        self.assertFalse(record["attempts"][0]["pass"])
        # The text is in the private record, so the views below have something to leave out.
        self.assertIn(MARKER, json.dumps(record))

        # A provider's error text can quote the prompt.
        error = {"response_status": 400, "error": f"bad input: {MARKER}"}
        record["aborted"] = f"RuntimeError: {MARKER}"
        record["attempts"][0] |= {"request_errors": [error], "capture_error": MARKER, "slot_recovery_error": MARKER}
        record["attempts"][0]["metrics"]["server_requests"].append(error)

        for path in (self.output / "summary.json", *self.output.glob("*.md")):
            self.assertNotIn(MARKER, path.read_text(), path.name)
        summary = json.loads((self.output / "summary.json").read_text())
        index = ViewerIndex([record, summary], {}, machines={}, repo_root=self.root)
        data = index.attempt(record["run_id"], 1)
        self.assertNotIn(MARKER, json.dumps(data))
        page = render_attempt(index, data, "")
        self.assertNotIn(MARKER, page)
        self.assertIn("held-out", page)
        self.assertNotIn(MARKER, render_suite(index, index.suite(summary["run_id"]), ""))


if __name__ == "__main__":
    import unittest

    unittest.main()
