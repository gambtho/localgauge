import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from evals import capture_store
from evals.capture_store import (
    CaptureError,
    CaptureRefused,
    Store,
    classify_source,
    count_runs,
    init_store,
    list_tasks,
    normalize_https_remote,
    record_delegate_run,
    scan_content,
    secret_findings,
)
from evals.delegate import main as delegate_main
from tests import test_delegate

PUBLIC_URL = "https://github.com/example/project"
# Built at run time so no token-shaped literal is committed.
FAKE_TOKEN = "ghp_" + "Ab3d" * 9
HOST_HOME = "/" + "home" + "/someone"


def git(cwd, *arguments):
    return subprocess.run(
        ["git", *arguments], cwd=cwd, env=capture_store._git_environment(),
        text=True, capture_output=True, check=True,
    ).stdout.strip()


def make_repo(path, origin=None):
    path.mkdir(parents=True)
    git(path, "init", "-q", "--template=")
    (path / "a.py").write_text("x = 1\n")
    git(path, "add", "a.py")
    git(path, "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-q", "--no-gpg-sign", "-m", "start")
    if origin:
        git(path, "remote", "add", "origin", origin)
    return git(path, "rev-parse", "HEAD")


def delegate_record(run_id="delegate-0001", ref="0" * 40, status="passed", stdout="ok", diff="+x = 2\n"):
    return {
        "schema_version": 2,
        "record_type": "delegation_result",
        "run_id": run_id,
        "status": status,
        "repo": HOST_HOME + "/work/project",
        "ref": ref,
        "profile": "pi-local",
        "files_changed": ["a.py"],
        "diff": diff,
        "diff_encoding": "utf-8",
        "worker_test_runs": [{"command": "python3 -m unittest", "is_error": False}],
        "worker_tool_executions": [{"command": "python3 -m unittest", "output": "ran 1 test"}],
        "independent_tests": {"passed": status == "passed", "stdout": stdout, "stderr": ""},
        "scope": {"within_allowed_paths": True, "allowed_paths": ["a.py"], "out_of_scope_paths": []},
        "tokens": {"generated": 3},
    }


class CaptureStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        if capture_store._enclosing_work_tree(self.root / "x") is not None:
            self.skipTest("temporary directory is inside a Git work tree")
        self.store_path = self.root / "store"
        init_store(self.store_path)
        self.store = Store.open(self.store_path)

    def tearDown(self):
        self.temporary.cleanup()

    def capture(self, repo, record=None, task="Make x equal 2.", **overrides):
        options = {
            "repo": repo, "task": task, "plan": None, "allowed_paths": ("a.py",),
            "test_command": ("python3", "-m", "unittest"), "timeout_seconds": 60,
            "record": record or delegate_record(), "started_at": "2026-12-09T12:00:00Z",
            "probe": lambda _url: True,
        }
        options.update(overrides)
        return record_delegate_run(self.store, **options)

    def tracked(self):
        return git(self.store_path, "ls-files").splitlines()

    def commits(self):
        return int(git(self.store_path, "rev-list", "--count", "HEAD"))

    def test_init_creates_marked_private_store_without_remote(self):
        config = json.loads((self.store_path / "config" / "store.json").read_text())
        self.assertEqual(config["training"], "excluded")
        self.assertTrue(config["canary"].startswith("localgauge-capture-"))
        self.assertIn("NOT FOR TRAINING", (self.store_path / "NOT-FOR-TRAINING").read_text())
        self.assertEqual(git(self.store_path, "remote"), "")
        self.assertEqual(self.commits(), 1)
        ignored = (self.store_path / ".gitignore").read_text()
        self.assertIn("/transcripts/", ignored)
        self.assertIn("/quarantine/", ignored)
        self.assertEqual(stat.S_IMODE(self.store_path.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.store_path / "config" / "store.json").stat().st_mode), 0o600)

    def test_init_refuses_a_non_empty_directory(self):
        with self.assertRaises(CaptureError):
            init_store(self.store_path)

    def test_refuses_store_inside_another_checkout(self):
        checkout = self.root / "checkout"
        make_repo(checkout)
        with self.assertRaisesRegex(CaptureError, "inside another Git work tree"):
            init_store(checkout / "capture")
        with self.assertRaisesRegex(CaptureError, "inside another Git work tree"):
            init_store(checkout / "deeper" / "capture")
        # A store moved into a checkout after init is refused on open, too.
        moved = checkout / "moved"
        self.store_path.rename(moved)
        with self.assertRaisesRegex(CaptureError, "inside another Git work tree"):
            Store.open(moved)

    def test_open_rejects_unknown_store_schema(self):
        path = self.store_path / "config" / "store.json"
        config = json.loads(path.read_text())
        path.write_text(json.dumps({**config, "schema_version": 99}))
        with self.assertRaisesRegex(CaptureError, "schema_version"):
            Store.open(self.store_path)

    def test_normalizes_only_credential_free_https(self):
        self.assertEqual(normalize_https_remote("https://GitHub.com/example/project.git/"), PUBLIC_URL)
        self.assertIsNone(normalize_https_remote("git@github.com:example/project.git"))
        self.assertIsNone(normalize_https_remote("ssh://git@github.com/example/project.git"))
        self.assertIsNone(normalize_https_remote("https://user:pw@github.com/example/project"))
        self.assertIsNone(normalize_https_remote("http://github.com/example/project"))

    def test_visibility_defaults_to_private(self):
        (self.store_path / "config" / "public-remotes.txt").write_text(f"# listed\n{PUBLIC_URL}.git\n")
        cases = {
            "no-remote": (None, True, "private"),
            "listed": (PUBLIC_URL + ".git", True, "public"),
            "listed-but-unreachable": (PUBLIC_URL, False, "private"),
            "unlisted": ("https://github.com/example/other", True, "private"),
            "ssh-only": ("git@github.com:example/project.git", True, "private"),
        }
        for name, (origin, reachable, expected) in cases.items():
            with self.subTest(name):
                repo = self.root / name
                make_repo(repo, origin)
                probes = []
                source = classify_source(self.store, repo, probe=lambda url: probes.append(url) or reachable)
                self.assertEqual(source.visibility, expected)
                if expected == "public":
                    self.assertEqual(source.label, PUBLIC_URL)
                    self.assertEqual(probes, [PUBLIC_URL])
                else:
                    self.assertTrue(source.label.startswith("private:"))
                    self.assertNotIn("/", source.label.partition(":")[2])

    def test_private_label_map_names_local_repo_without_storing_path(self):
        repo = self.root / "secret-name"
        make_repo(repo)
        (self.store_path / "config" / "private-repos.json").write_text(json.dumps({"tools": str(repo)}))
        self.assertEqual(classify_source(self.store, repo).label, "private:tools")
        self.assertNotIn("config/private-repos.json", self.tracked())

    def test_url_repository_uses_the_url_for_visibility(self):
        (self.store_path / "config" / "public-remotes.txt").write_text(PUBLIC_URL + "\n")
        self.assertEqual(classify_source(self.store, PUBLIC_URL + ".git", probe=lambda _: True).visibility, "public")
        source = classify_source(self.store, "https://github.com/example/unlisted", probe=lambda _: True)
        self.assertEqual(source.visibility, "private")

    def test_writes_candidate_task_and_run_without_diff_or_host_path(self):
        repo = self.root / "project"
        ref = make_repo(repo, PUBLIC_URL)
        (self.store_path / "config" / "public-remotes.txt").write_text(PUBLIC_URL + "\n")
        before = self.commits()

        result = self.capture(repo, delegate_record(ref=ref))

        self.assertEqual(result.visibility, "public")
        self.assertEqual(self.commits(), before + 1)
        task_dir = self.store_path / "tasks" / "public" / result.task_id
        task = json.loads((task_dir / "capture.json").read_text())
        self.assertEqual(task["state"], "candidate")
        self.assertEqual(task["schema_version"], 1)
        self.assertEqual(task["training"], "excluded")
        self.assertEqual(task["canary"], self.store.canary)
        self.assertEqual(task["repo"], PUBLIC_URL)
        self.assertEqual(task["request"]["start_commit"], ref)
        self.assertEqual(task["delegate_run"], "delegate-0001")
        self.assertEqual((task_dir / "TASK.md").read_text(), "Make x equal 2.\n")

        run = json.loads((self.store_path / "runs" / "2026" / "W50" / "delegate-0001.json").read_text())
        self.assertEqual(run["outcome"], "pending")
        self.assertEqual(run["repo"], PUBLIC_URL)
        self.assertEqual(run["training"], "excluded")
        self.assertEqual(run["canary"], self.store.canary)
        self.assertEqual(run["endpoint_class"], "local")
        self.assertEqual(run["task_id"], result.task_id)
        self.assertEqual(len(run["diff_sha256"]), 64)
        for dropped in ("diff", "diff_encoding", "worker_tool_executions"):
            self.assertNotIn(dropped, run)
        self.assertNotIn("stdout", run["independent_tests"])

        transcript = json.loads((self.store_path / "transcripts" / "delegate-0001.json").read_text())
        self.assertEqual(transcript["canary"], self.store.canary)
        self.assertEqual(transcript["diff"], "+x = 2\n")
        self.assertEqual(transcript["independent_test_output"]["stdout"], "ok")
        tracked = self.tracked()
        self.assertNotIn("transcripts/delegate-0001.json", tracked)
        self.assertIn("runs/2026/W50/delegate-0001.json", tracked)
        self.assertEqual(git(self.store_path, "log", "-1", "--format=%s"), "capture: run delegate-0001")
        self.assertEqual(stat.S_IMODE((task_dir / "capture.json").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(task_dir.stat().st_mode), 0o700)
        grep = subprocess.run(["git", "grep", "-nI", "-e", "/" + "home/", "-e", "ghp_"], cwd=self.store_path,
                              capture_output=True, text=True, env=capture_store._git_environment())
        self.assertEqual(grep.stdout, "")

    def test_same_request_adds_a_run_to_the_same_task(self):
        repo = self.root / "local"
        make_repo(repo)
        first = self.capture(repo, delegate_record("delegate-0001"))
        second = self.capture(repo, delegate_record("delegate-0002", status="failed"))
        self.assertEqual(first.task_id, second.task_id)
        self.assertTrue(first.new_task)
        self.assertFalse(second.new_task)
        self.assertEqual(list_tasks(self.store)[0]["runs"], 2)

    def test_planted_token_in_test_output_is_quarantined(self):
        repo = self.root / "local"
        make_repo(repo)
        before = self.commits()
        with self.assertRaisesRegex(CaptureRefused, "key-prefix") as refused:
            self.capture(repo, delegate_record(stdout=f"debug token {FAKE_TOKEN}\n"))
        self.assertNotIn(FAKE_TOKEN, str(refused.exception))
        self.assertEqual(self.commits(), before)
        self.assertEqual(list((self.store_path / "runs").rglob("*.json")), [])
        self.assertEqual(list((self.store_path / "transcripts").iterdir()), [])
        self.assertEqual(list((self.store_path / "tasks").rglob("*.json")), [])
        quarantined = list((self.store_path / "quarantine").iterdir())
        self.assertEqual(len(quarantined), 1)
        reason = json.loads((quarantined[0] / "REASON.json").read_text())
        self.assertEqual(reason["findings"], {"transcripts/delegate-0001.json": ["key-prefix"]})
        self.assertNotIn(FAKE_TOKEN, (quarantined[0] / "REASON.json").read_text())
        self.assertIn(FAKE_TOKEN, (quarantined[0] / "transcripts" / "delegate-0001.json").read_text())
        self.assertEqual(git(self.store_path, "status", "--porcelain"), "")

    def test_home_path_and_private_term_are_refused(self):
        repo = self.root / "public"
        make_repo(repo, PUBLIC_URL)
        (self.store_path / "config" / "public-remotes.txt").write_text(PUBLIC_URL + "\n")
        with self.assertRaisesRegex(CaptureRefused, "home-path"):
            self.capture(repo, task=f"Read {HOST_HOME}/notes.txt and fix x.")
        denylist = self.root / "denylist.txt"
        denylist.write_text("# comment\nZanzibar Project\n")
        with self.assertRaisesRegex(CaptureRefused, "private-term"):
            self.capture(repo, task="Fix x for the zanzibar project.", denylist=denylist)
        self.assertEqual(len(list((self.store_path / "quarantine").iterdir())), 2)
        self.assertEqual(list((self.store_path / "runs").rglob("*.json")), [])
        tracked = "\n".join(path.read_text() for path in self.store_path.rglob("*") if path.is_file() and ".git" not in path.parts and "quarantine" not in path.parts)
        self.assertNotIn("anzibar", tracked)

    def test_private_capture_skips_only_the_denylist_scan(self):
        repo = self.root / "local"
        make_repo(repo)
        denylist = self.root / "denylist.txt"
        denylist.write_text("Zanzibar Project\n")
        result = self.capture(repo, task="Fix x for the zanzibar project.", denylist=denylist)
        self.assertEqual(result.visibility, "private")
        self.assertIn("zanzibar", (self.store_path / "tasks" / "private" / result.task_id / "TASK.md").read_text())
        with self.assertRaisesRegex(CaptureRefused, "home-path"):
            self.capture(repo, delegate_record("delegate-0002"), task=f"Read {HOST_HOME}/notes.txt.", denylist=denylist)
        with self.assertRaisesRegex(CaptureRefused, "key-prefix"):
            self.capture(repo, delegate_record("delegate-0003", stdout=FAKE_TOKEN), denylist=denylist)

    def test_start_commit_fallback_keeps_a_setup_error_on_the_retry_task(self):
        repo = self.root / "local"
        ref = make_repo(repo)
        failed = self.capture(repo, delegate_record("delegate-0001", ref=None, status="error"), start_commit=ref)
        retried = self.capture(repo, delegate_record("delegate-0002", ref=ref))
        self.assertEqual(failed.task_id, retried.task_id)
        self.assertEqual(list_tasks(self.store)[0]["runs"], 2)

    def test_commit_holds_only_the_capture_files(self):
        repo = self.root / "local"
        make_repo(repo)
        (self.store_path / "stray.txt").write_text(FAKE_TOKEN)
        git(self.store_path, "add", "stray.txt")
        self.capture(repo)
        committed = git(self.store_path, "show", "--name-only", "--format=", "HEAD").splitlines()
        self.assertNotIn("stray.txt", committed)
        self.assertTrue(all(name.startswith(("tasks/", "runs/")) for name in committed), committed)

    def test_refuses_symlink_inside_the_store(self):
        repo = self.root / "local"
        make_repo(repo)
        outside = self.root / "outside.txt"
        outside.write_text("keep\n")
        (self.store_path / "transcripts" / "delegate-0001.json").symlink_to(outside)
        with self.assertRaisesRegex(CaptureError, "symlink"):
            self.capture(repo)
        self.assertEqual(outside.read_text(), "keep\n")
        self.assertEqual(list((self.store_path / "runs").rglob("*.json")), [])
        (self.store_path / "transcripts" / "delegate-0001.json").unlink()
        (self.store_path / "runs" / "2026").symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(CaptureError, "symlink"):
            self.capture(repo)
        self.assertFalse((self.root / "W50").exists())

    def test_failed_commit_leaves_no_partial_capture(self):
        repo = self.root / "local"
        make_repo(repo)
        with mock.patch("evals.capture_store._commit", side_effect=CaptureError("git commit failed")):
            with self.assertRaises(CaptureError):
                self.capture(repo)
        self.assertEqual(list((self.store_path / "runs").rglob("*.json")), [])
        self.assertEqual(list((self.store_path / "transcripts").iterdir()), [])
        self.assertEqual(list((self.store_path / "tasks").rglob("*.json")), [])
        self.capture(repo)
        self.assertEqual(count_runs(self.store)[0]["runs"], 1)

    def test_base64_diff_is_decoded_before_scanning(self):
        import base64
        repo = self.root / "local"
        make_repo(repo)
        payload = b"\xff\xfe binary\n+key = " + FAKE_TOKEN.encode() + b"\n"
        diff = "localgauge-diff-base64-v1:" + base64.b64encode(payload).decode()
        with self.assertRaisesRegex(CaptureRefused, "key-prefix"):
            self.capture(repo, delegate_record(diff=diff))

    def test_write_rechecks_that_the_store_is_outside_checkouts(self):
        repo = self.root / "local"
        make_repo(repo)
        git(self.root, "init", "-q", "--template=")
        with self.assertRaisesRegex(CaptureError, "inside another Git work tree"):
            self.capture(repo)

    def test_anonymous_probe_runs_outside_any_repository(self):
        with mock.patch("evals.capture_store.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0)
            self.assertTrue(capture_store.anonymous_ls_remote(PUBLIC_URL))
        options = run.call_args.kwargs
        self.assertIsNone(capture_store._enclosing_work_tree(Path(options["cwd"]) / "x"))
        self.assertIn("credential.helper=", run.call_args.args[0])
        self.assertIn("http.extraHeader=", run.call_args.args[0])

    def test_count_groups_runs_by_iso_week_and_verdict(self):
        repo = self.root / "local"
        make_repo(repo)
        self.capture(repo, delegate_record("delegate-1"), started_at="2026-12-07T00:00:00Z")
        self.capture(repo, delegate_record("delegate-2", status="failed"), started_at="2026-12-13T23:59:59Z")
        self.capture(repo, delegate_record("delegate-3", status="error"), task="Other task.", started_at="2026-12-14T00:00:00Z")
        rows = count_runs(self.store)
        self.assertEqual([row["week"] for row in rows], ["2026-W50", "2026-W51"])
        self.assertEqual(rows[0]["runs"], 2)
        self.assertEqual(rows[0]["verdict"], {"passed": 1, "unverified": 0, "failed": 1, "error": 0})
        self.assertEqual(rows[0]["outcome"]["pending"], 2)
        self.assertEqual(rows[1]["verdict"]["error"], 1)
        self.assertEqual([row["week"] for row in count_runs(self.store, "2026-W51")], ["2026-W51"])

    def test_capped_run_keeps_its_cap_without_the_diff_and_counts_like_any_run(self):
        repo = self.root / "local"
        make_repo(repo)
        capped = {**delegate_record("delegate-1"), "capped": "time", "local_caps": {"seconds": 450, "tokens": 1_000_000}}
        capped["attempts"] = [{"attempt": 1, "pass": True, "capped": "time"}]
        self.capture(repo, capped)
        run = json.loads(next((self.store_path / "runs").rglob("delegate-1.json")).read_text())
        self.assertEqual(run["capped"], "time")
        self.assertEqual(run["local_caps"], {"seconds": 450, "tokens": 1_000_000})
        self.assertEqual(run["attempts"][0]["capped"], "time")
        self.assertNotIn("diff", run)
        # A record written before caps existed counts the same way.
        self.capture(repo, delegate_record("delegate-2"), started_at="2026-12-09T12:05:00Z")
        [row] = count_runs(self.store)
        self.assertEqual(row["verdict"], {"passed": 2, "unverified": 0, "failed": 0, "error": 0})
        self.assertEqual(row["endpoint"], {"local": 2, "hosted": 0})

    def test_count_shows_the_weekly_route_mix_and_hosted_requests(self):
        repo = self.root / "local"
        make_repo(repo)

        def escalated(run_id, status, route, escalation_status, requests, reason=None):
            return {**delegate_record(run_id, status=status), "route": route,
                    "attempts": [{"route_step": "local"}] + ([{"route_step": "escalation"}] if requests else []),
                    "escalation": {"status": escalation_status, "reason": reason, "requests": requests}}

        records = [
            # Written before escalation existed: counted by profile and verdict.
            delegate_record("delegate-old-pass"),
            delegate_record("delegate-old-fail", status="failed"),
            {**delegate_record("delegate-old-hosted"), "profile": "pi-hosted-executor", "tokens": {"requests": 2}},
            escalated("delegate-local-pass", "passed", "local", "skipped", 0, reason="local_passed"),
            escalated("delegate-escalated-pass", "passed", "local_then_hosted", "passed", 3),
            escalated("delegate-escalated-fail", "failed", "local_then_hosted", "failed", 4),
            escalated("delegate-unavailable", "failed", "local_only_hosted_unavailable", "unavailable", 0,
                      reason="preflight"),
            # Stopped by the budget after it had sent requests: still unavailable, and the requests count.
            escalated("delegate-stopped", "failed", "local_only_hosted_unavailable", "unavailable", 2,
                      reason="budget"),
            escalated("delegate-no-check", "unverified", "local", "skipped", 0, reason="no_check"),
            # Malformed counts add nothing.
            escalated("delegate-negative", "failed", "local_then_hosted", "failed", -5),
            {**escalated("delegate-bool", "failed", "local_then_hosted", "failed", 1),
             "escalation": {"status": "failed", "requests": True}},
        ]
        for record in records:
            self.capture(repo, record)
        [row] = count_runs(self.store)
        self.assertEqual(row["route_mix"], {
            "solved_locally": 2, "solved_after_escalation": 1, "escalation_failed": 3,
            "escalation_skipped_or_unavailable": 3, "hosted": 1, "local_unsolved": 1,
        })
        self.assertEqual(sum(row["route_mix"].values()), row["runs"])
        self.assertEqual(row["hosted_requests"], 11)
        # Existing keys keep their meaning.
        self.assertEqual(row["endpoint"], {"local": 5, "hosted": 6})
        self.assertEqual(row["verdict"], {"passed": 4, "unverified": 1, "failed": 6, "error": 0})
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(capture_store.main(["--store", str(self.store_path), "count"]), 0)
        self.assertIn("| solved locally 2  after escalation 1  escalation failed 3  skipped or unavailable 3"
                      "  hosted 1  local unsolved 1  | hosted requests 11", output.getvalue())

    def test_task_text_strips_task_and_appends_plan_under_heading(self):
        self.assertEqual(capture_store.task_text("  Fix x.  ", None), "Fix x.\n")
        self.assertEqual(capture_store.task_text("\n\nFix x.\n\n", "   \t \n"), "Fix x.\n")
        self.assertEqual(
            capture_store.task_text("  Fix x.  ", "  Step one\nStep two\n\n"),
            "Fix x.\n\n## Plan\n\nStep one\nStep two\n",
        )

    def test_count_groups_runs_by_iso_week_across_the_year_boundary(self):
        repo = self.root / "local"
        make_repo(repo)
        self.capture(repo, delegate_record("delegate-1"), started_at="2026-12-31T00:00:00Z")
        self.capture(repo, delegate_record("delegate-2"), started_at="2027-01-01T00:00:00Z")
        self.capture(repo, delegate_record("delegate-3"), started_at="2027-01-04T00:00:00Z")
        rows = count_runs(self.store)
        self.assertEqual([row["week"] for row in rows], ["2026-W53", "2027-W01"])
        self.assertEqual(rows[0]["runs"], 2)
        self.assertEqual(rows[1]["runs"], 1)
        self.assertEqual([row["week"] for row in count_runs(self.store, "2026-W53")], ["2026-W53"])

    def test_readers_reject_unknown_capture_schema(self):
        repo = self.root / "local"
        make_repo(repo)
        self.capture(repo)
        run_path = next((self.store_path / "runs").rglob("*.json"))
        run_path.write_text(json.dumps({**json.loads(run_path.read_text()), "capture_schema_version": 2}))
        with self.assertRaisesRegex(CaptureError, "capture_schema_version"):
            count_runs(self.store)

    def test_cli_list_and_count(self):
        repo = self.root / "local"
        make_repo(repo)
        self.capture(repo)
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(capture_store.main(["--store", str(self.store_path), "list"]), 0)
            self.assertEqual(capture_store.main(["--store", str(self.store_path), "count"]), 0)
        text = output.getvalue()
        self.assertIn("private  candidate  runs 1", text)
        self.assertIn("2026-W50  runs 1  | passed 1 unverified 0 failed 0 error 0  | kept 0 reworked 0 rejected 0 pending 1", text)

    def test_cli_reports_missing_store(self):
        errors = io.StringIO()
        with redirect_stderr(errors):
            self.assertEqual(capture_store.main(["--store", str(self.root / "missing"), "count"]), 2)
        self.assertIn("capture init", errors.getvalue())


class SecretScanTests(unittest.TestCase):
    def test_flags_common_secret_shapes_without_values(self):
        samples = {
            "key-prefix": f"token={FAKE_TOKEN}",
            "bearer-token": "Bearer " + "abcDEF123456" * 2,
            "authorization-header": "Authorization: Basic " + "QWxhZGRpbjpvcGVu",
            "private-key": "-----BEGIN OPENSSH " + "PRIVATE KEY-----",
            "env-assignment": "+export API_" + "TOKEN='" + "abcdef0123456789abcdef'",
        }
        for kind, text in samples.items():
            with self.subTest(kind):
                self.assertIn(kind, secret_findings(text))

    def test_flags_high_entropy_string_only_on_added_diff_lines(self):
        word = "Zq8rT2vLm9XwP4kN7bYc3HdJ6fGs1QaE"
        self.assertEqual(secret_findings(f"+value = '{word}'\n"), ["high-entropy-diff-line"])
        self.assertEqual(secret_findings(f" value = '{word}'\n"), [])

    def test_ignores_ordinary_code_and_hashes(self):
        text = (
            "+commit 0123456789abcdef0123456789abcdef01234567\n"
            "+digest = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'\n"
            "+def compute_the_total_of_every_invoice_line_item():\n"
            "token_count = 12\n"
            "api_token = load_token_from_environment(name)\n"
            "+API_KEY_ENV = 'LOCALGAUGE_API_KEY_VARIABLE'\n"
            "self.authorization = authorization_header_value\n"
        )
        self.assertEqual(secret_findings(text), [])

    def test_scan_walks_keys_and_values(self):
        self.assertEqual(scan_content({HOST_HOME: "x"}, ()), ["home-path"])
        self.assertEqual(scan_content({"a": ["fine", "Secret Word"]}, ("secret word",)), ["private-term"])


class DelegateCaptureTests(unittest.TestCase):
    def setUp(self):
        self.helper = test_delegate.DelegateTests("test_returns_trusted_success_json_for_allowed_fix")
        self.helper.setUp()
        self.root = self.helper.root.resolve()
        if capture_store._enclosing_work_tree(self.root / "x") is not None:
            self.helper.tearDown()
            self.skipTest("temporary directory is inside a Git work tree")
        self.store_path = self.root / "store"

    def tearDown(self):
        self.helper.tearDown()

    def run_main(self, *extra, environment=None):
        def act(attempt):
            (attempt / "calc.py").write_text("def answer():\n    return 2\n")

        arguments = [
            "--repo", str(self.helper.repo), "--task", "Fix answer() to return 2.",
            "--allowed-path", "calc.py", "--test-command", "python3 -m unittest",
            "--scratch-dir", str(self.root / "scratch"), *extra,
        ]
        output, errors = io.StringIO(), io.StringIO()
        clean = {key: value for key, value in os.environ.items() if key not in {capture_store.STORE_ENV, capture_store.DENYLIST_ENV}}
        # A missing settings file and no server, so the endpoint is the built-in one.
        clean["LOCALGAUGE_CONFIG"] = str(self.root / "no-config.json")
        with mock.patch.dict(os.environ, {**clean, **(environment or {})}, clear=True), \
                mock.patch("evals.settings.get_json", side_effect=OSError("no server")), \
                mock.patch("evals.delegate._run_local_worker", self.helper.worker_with(act)), \
                mock.patch("evals.delegate._independent_tests", return_value={"passed": True, "stdout": "OK", "stderr": ""}), \
                redirect_stdout(output), redirect_stderr(errors):
            code = delegate_main(arguments)
        return code, output.getvalue(), errors.getvalue()

    def test_capture_flag_records_the_run_and_keeps_stdout(self):
        init_store(self.store_path)
        code, output, errors = self.run_main("--capture", str(self.store_path))
        self.assertEqual(code, 0, errors)
        document = json.loads(output)
        self.assertIn("diff --git", document["diff"])
        self.assertIn(f"capture: run {document['run_id']}", errors)
        store = Store.open(self.store_path)
        [row] = list_tasks(store)
        self.assertEqual((row["visibility"], row["state"], row["runs"]), ("private", "candidate", 1))
        self.assertEqual(row["repo"], "private:repo")

    def test_environment_variable_enables_capture(self):
        init_store(self.store_path)
        code, _output, errors = self.run_main(environment={capture_store.STORE_ENV: str(self.store_path)})
        self.assertEqual(code, 0, errors)
        self.assertEqual(count_runs(Store.open(self.store_path))[0]["runs"], 1)

    def test_missing_store_fails_before_the_worker_runs(self):
        with mock.patch("evals.delegate.delegate") as run:
            code, output, errors = self.run_main("--capture", str(self.store_path))
        run.assert_not_called()
        self.assertEqual((code, output), (2, ""))
        self.assertIn("capture init", errors)

    def test_hosted_profile_is_refused_for_a_private_repo_before_the_run(self):
        init_store(self.store_path)
        with mock.patch("evals.delegate.delegate") as run:
            code, output, errors = self.run_main("--capture", str(self.store_path), "--profile", "pi-hosted-executor")
        run.assert_not_called()
        self.assertEqual((code, output), (2, ""))
        self.assertIn("refusing to give a private task to the hosted profile", errors)

    def test_setup_error_records_the_start_commit_resolved_before_the_run(self):
        init_store(self.store_path)
        failure = {"run_id": "delegate-setup", "status": "error", "error": "RuntimeError: pytest missing",
                   "files_changed": [], "diff": "", "independent_tests": {"passed": False}}
        with mock.patch("evals.delegate.delegate", return_value=failure):
            code, _output, errors = self.run_main("--capture", str(self.store_path))
        self.assertEqual(code, 1, errors)
        [task] = capture_store.load_tasks(Store.open(self.store_path))
        head = git(self.helper.repo, "rev-parse", "HEAD")
        self.assertEqual(task["request"]["start_commit"], head)

    def test_refused_capture_exits_3_after_printing_the_result(self):
        init_store(self.store_path)
        code, output, errors = self.run_main(
            "--capture", str(self.store_path), "--plan", f"Notes are in {HOST_HOME}/notes.txt.",
        )
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(output)["status"], "passed")
        self.assertIn("capture refused", errors)


if __name__ == "__main__":
    unittest.main()
