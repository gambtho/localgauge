"""`localgauge route`: a first routing policy from the user's own verified suite runs."""

import contextlib
import io
import json
import os
import shlex
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals import route, run_suite
from evals.schema2 import task_version
from evals.task_sets import STANDALONE_REAL_TASKS

REPO = Path(__file__).resolve().parents[1]
REFERENCE = REPO / "results" / "reference"
REAL_10 = REFERENCE / "20261209T000000Z-qwen4-35b-a3b-iq3-xxs-real-repo-10-suite.json"
POLYGLOT_10 = REFERENCE / "20261208T192558Z-qwen4-35b-a3b-gsq-rco-iq3-xxs-polyglot-suite.json"
MACHINE = "personal-4060ti"
OLD_VERSION = "0" * 64


def language_of(fixture):
    manifest = REPO / fixture / "task.json"
    if manifest.is_file():
        return json.loads(manifest.read_text())["runtime"]["language"]
    return json.loads((REPO / fixture / "acceptance.json").read_text())["language"]


def unreachable(_url, **_kwargs):
    raise OSError("no server in tests")


class RouteTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.results = Path(self._tmp.name) / "results"
        self.runs = self.results / "runs"
        self.runs.mkdir(parents=True)
        self.config = Path(self._tmp.name) / "config.json"
        self.config.write_text(json.dumps({"schema_version": 1, "machine_id": MACHINE}))
        self.environ = {"LOCALGAUGE_CONFIG": str(self.config)}

    def tearDown(self):
        self._tmp.cleanup()

    def add_reference_run(self, source: Path, run_id: str, *, versions=None, machine_id=MACHINE):
        """Copy a committed suite summary in as if it were the user's own run, with its task results."""
        summary = json.loads(source.read_text())
        summary["run_id"] = run_id
        summary["machine_id"] = machine_id
        self._write_run(run_id, summary, versions or {})
        return summary

    def add_run(self, run_id: str, rows, *, setup=None, versions=None, machine_id=MACHINE):
        """A run built from (fixture, passes, attempts[, failure categories]) rows."""
        base = json.loads(REAL_10.read_text())
        tasks = []
        for row in rows:
            fixture, passes, attempts = row[:3]
            name = fixture.rstrip("/").split("/")[-1]
            tasks.append({
                "task": name,
                "fixture": fixture,
                "language": language_of(fixture),
                "passes": passes,
                "attempts": attempts,
                "failure_categories": row[3] if len(row) > 3 else ({} if passes == attempts else {"wrong_fix": attempts - passes}),
                "mean_wall_seconds": 60.0,
                "result": f"{run_id}-{name}.json",
            })
        summary = {**base, "run_id": run_id, "machine_id": machine_id, "tasks": tasks}
        if setup is not None:
            summary["setup"] = {**base["setup"], "id": setup}
        self._write_run(run_id, summary, versions or {})
        return summary

    def _write_run(self, run_id, summary, versions):
        folder = self.runs / "bench" / run_id
        folder.mkdir(parents=True)
        (folder / "summary.json").write_text(json.dumps(summary))
        for row in summary["tasks"]:
            version = versions.get(row["task"], task_version(row["fixture"], REPO))
            if version is None:
                continue
            (folder / row["result"]).write_text(json.dumps({
                "record_type": "task_run",
                "task": row["task"],
                "fixture": row["fixture"],
                "task_set": {"id": "real-tasks", "version": version},
            }))

    def policy(self, **kwargs):
        return route.build_policy(
            results_root=self.runs,
            repo_root=REPO,
            machine_id=kwargs.pop("machine_id", MACHINE),
            get_json=kwargs.pop("get_json", unreachable),
            **kwargs,
        )

    def main(self, *arguments, get_json=unreachable):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = route.main(list(arguments), repo_root=REPO, results_dir=self.results,
                              environ=self.environ, get_json=get_json)
        return code, stdout.getvalue(), stderr.getvalue()


def table(document):
    """Each group as the design's worked-example row."""
    return [
        (
            route._kind_cell(group),
            f"{group['tasks']['passed']}/{group['tasks']['total']}",
            f"{group['attempts']['passed']}/{group['attempts']['total']}",
            route.interval_text(group["interval"]),
            route.CALL_TEXT[group["call"]],
            route._first_try_text(group),
        )
        for group in [*document["groups"], document["overall"]]
    ]


class WorkedExampleTests(RouteTestCase):
    def test_real_repo_10_at_21_of_30(self):
        self.add_reference_run(REAL_10, "real-10")

        document = self.policy()

        self.assertEqual(document["status"], "ok")
        self.assertEqual(table(document), [
            ("small-bugfix", "2/2", "6/6", "34–100%", "too few tasks", "local, verify"),
            ("multi-file-feature", "1/1", "3/3", "21–100%", "too few tasks", "local, verify"),
            ("code-review", "1/1", "3/3", "21–100%", "too few tasks", "local, verify"),
            ("plan-following", "1/1", "3/3", "21–100%", "too few tasks", "local, verify"),
            ("unit-test-generation", "1/1", "3/3", "21–100%", "too few tasks", "local, verify"),
            ("behavior-preserving-refactor", "1/2", "3/6", "9–91%", "too few tasks", "local, verify"),
            ("diagnose-failing-ci", "0/1", "0/3", "0–79%", "too few tasks", "frontier"),
            ("tool-call-recovery", "0/1", "0/3", "0–79%", "too few tasks", "frontier"),
            ("all", "7/10", "21/30", "40–89%", "too close to call", "local, verify"),
        ])
        failed = {task["task"]: task["failure_categories"]
                  for group in document["groups"] for task in group["failed_tasks"]}
        self.assertEqual(failed, {
            "refactor-shared-helpers": {"out_of_scope": 3},
            "ci-paths-filter": {"out_of_tokens": 3},
            "recover-migration-index": {"out_of_scope": 3},
        })
        self.assertEqual(document["reading"], (
            "Nothing is settled yet. 7 of 10 tasks passed (40–89%). "
            "Try local first, with verification, for bug fixes, features, reviews, plans, tests and refactors. "
            "Send CI diagnosis and tool-failure recovery to a frontier model for now. "
            "Running all 42 real tasks once could settle bug fixes and features; it adds 6 bug fixes and 26 features."
        ))
        bugfix = document["groups"][0]
        self.assertEqual(bugfix["to_settle"], "3 more passing tasks")
        self.assertEqual(document["sources"], ["real-10"])
        self.assertEqual(document["not_counted"], [])

    def test_attempts_would_overclaim_but_tasks_do_not(self):
        # 6/6 attempts on two tasks would be "local" if attempts were the unit.
        self.add_reference_run(REAL_10, "real-10")
        bugfix = self.policy()["groups"][0]
        self.assertEqual(bugfix["attempts"], {"passed": 6, "total": 6})
        self.assertEqual(bugfix["call"], "too_few_tasks")
        self.assertFalse(bugfix["settled"])

    def test_polyglot_at_25_of_30(self):
        self.add_reference_run(POLYGLOT_10, "polyglot-10")

        document = self.policy()

        self.assertEqual(table(document), [
            ("exercise · python", "5/5", "14/15", "57–100%", "local", "local, verify"),
            ("exercise · go", "4/5", "11/15", "38–96%", "too close to call", "local, verify"),
            ("all", "9/10", "25/30", "60–98%", "local", "local, verify"),
        ])
        python, go = document["groups"]
        self.assertTrue(python["settled"])
        self.assertIsNone(python["to_settle"])
        self.assertEqual(go["to_settle"], "3 more passing tasks; the task corpus has 0 more")
        self.assertEqual(document["reading"], (
            "Settled: local for Python exercises. 9 of 10 tasks passed (60–98%). "
            "Try local first, with verification, for Go exercises."
        ))


class PoolingTests(RouteTestCase):
    def test_whole_real_folder_run_excludes_standalone_fixtures(self):
        real = sorted((REPO / "evals/tasks/real").glob("*/task.json"))
        self.add_run("whole-folder", [(path.parent.relative_to(REPO).as_posix(), 1, 1) for path in real])

        document = self.policy()

        self.assertEqual(document["overall"]["tasks"], {"passed": 42, "total": 42})
        self.assertEqual(document["overall"]["attempts"], {"passed": 42, "total": 42})
        self.assertEqual(document["overall"]["remaining_in_corpus"], 10)  # Only the exercises remain.
        self.assertEqual([item["reason"] for item in document["not_counted"]], ["standalone"] * 5)

    def test_a_10_task_run_and_a_whole_real_folder_run_pool_by_task(self):
        real = sorted(path.parent.name for path in (REPO / "evals/tasks/real").glob("*/task.json"))
        first_ten = [row["task"] for row in json.loads(REAL_10.read_text())["tasks"]]
        self.add_run("a-route-10", [(f"evals/tasks/real/{name}", 1, 1) for name in first_ten])
        # The later full run fails every task the first run passed.
        self.add_run("b-real-all", [(f"evals/tasks/real/{name}", 0, 1) for name in real])

        document = self.policy()

        self.assertEqual(document["sources"], ["a-route-10", "b-real-all"])
        self.assertEqual(document["overall"]["tasks"], {"passed": 0, "total": 42})
        self.assertEqual(document["overall"]["attempts"], {"passed": 10, "total": 52})
        bugfix = next(group for group in document["groups"]
                      if group["kind"] == "small-bugfix" and group["language"] == "go")
        # Two pooled tasks at 1/2 attempts are ties, so they failed.
        self.assertEqual(bugfix["attempts"], {"passed": 2, "total": 7})
        self.assertEqual(bugfix["tasks"], {"passed": 0, "total": 5})
        self.assertEqual(bugfix["call"], "frontier")

    def test_results_for_an_old_task_version_are_listed_not_counted(self):
        self.add_run("a", [
            ("evals/tasks/real/bugfix-dhlisting-json", 1, 1),
            ("evals/tasks/real/bugfix-intelligence-json", 1, 1),
            ("evals/tasks/real/ci-paths-filter", 0, 1),
        ], versions={"bugfix-intelligence-json": OLD_VERSION})

        document = self.policy()

        self.assertEqual(document["overall"]["tasks"], {"passed": 1, "total": 2})
        self.assertEqual(document["not_counted"], [{
            "run_id": "a", "task": "bugfix-intelligence-json", "reason": "task_changed",
            "text": "the task changed since the run",
        }])
        text = route.render_text(document)
        self.assertIn("Not counted: 1 task result (1 because the task changed since the run).", text)

    def test_committed_reference_results_are_not_pooled(self):
        # Only results/runs is read; results/reference stays out even with the same setup.
        self.add_run("mine", [("evals/tasks/real/bugfix-dhlisting-json", 1, 1),
                              ("evals/tasks/real/ci-paths-filter", 1, 1)])
        self.assertEqual(self.policy()["overall"]["tasks"]["total"], 2)

    def test_other_machines_runs_are_not_pooled(self):
        self.add_run("mine", [("evals/tasks/real/bugfix-dhlisting-json", 1, 1),
                              ("evals/tasks/real/ci-paths-filter", 1, 1)])
        self.add_run("theirs", [("evals/tasks/real/plan-dh-cert-resolution", 1, 1)], machine_id="other-box")
        self.assertEqual(self.policy()["sources"], ["mine"])


class MalformedRunTests(RouteTestCase):
    def test_malformed_rows_and_fields_are_skipped_not_fatal(self):
        summary = self.add_run("a", [("evals/tasks/real/bugfix-dhlisting-json", 1, 1),
                                     ("evals/tasks/real/ci-paths-filter", 0, 1)])
        summary["tasks"].append(None)
        summary["tasks"][1]["failure_categories"] = ["wrong_fix"]
        (self.runs / "bench" / "a" / "summary.json").write_text(json.dumps(summary))
        result = self.runs / "bench" / "a" / summary["tasks"][0]["result"]
        result.write_text(json.dumps({"task_set": ["partial"]}))

        document = self.policy()

        self.assertEqual(document["status"], "one_task")
        self.assertEqual(document["not_counted"][0]["reason"], "no_task_version")

    def test_a_result_outside_the_run_folder_is_not_read(self):
        summary = self.add_run("a", [("evals/tasks/real/bugfix-dhlisting-json", 1, 1),
                                     ("evals/tasks/real/ci-paths-filter", 1, 1)])
        outside = self.results / "elsewhere.json"
        outside.write_text((self.runs / "bench" / "a" / summary["tasks"][0]["result"]).read_text())
        summary["tasks"][0]["result"] = "../../../elsewhere.json"
        (self.runs / "bench" / "a" / "summary.json").write_text(json.dumps(summary))

        document = self.policy()

        self.assertEqual([item["reason"] for item in document["not_counted"]], ["result_missing"])

    def test_an_older_summary_keeps_its_own_machine_label(self):
        summary = self.add_run("old", [("evals/tasks/real/bugfix-dhlisting-json", 1, 1),
                                       ("evals/tasks/real/ci-paths-filter", 1, 1)], machine_id="other-box")
        summary["schema_version"] = 1
        (self.runs / "bench" / "old" / "summary.json").write_text(json.dumps(summary))

        self.assertEqual(self.policy(machine_id="personal-4060ti")["status"], "other_setup")


class RuleTests(RouteTestCase):
    def test_a_tie_counts_as_failed(self):
        self.add_run("a", [
            ("evals/tasks/real/bugfix-dhlisting-json", 1, 2),
            ("evals/tasks/real/bugfix-intelligence-json", 2, 4),
            ("evals/tasks/real/ci-paths-filter", 2, 3),
        ])
        tasks, _skipped, _sources = route.pool_tasks(route.load_suites(self.runs, REPO), REPO)
        self.assertEqual({name: entry["passed"] for name, entry in tasks.items()}, {
            "bugfix-dhlisting-json": False,
            "bugfix-intelligence-json": False,
            "ci-paths-filter": True,
        })

    def test_first_try_at_exactly_half_is_local(self):
        self.assertEqual(route.first_try_for("too_few_tasks", 1, 2), "local")
        self.assertEqual(route.first_try_for("too_close_to_call", 5, 10), "local")
        self.assertEqual(route.first_try_for("too_close_to_call", 4, 10), "frontier")
        self.assertEqual(route.call_for(5, 10)[0], "too_close_to_call")

    def test_calls_against_the_fixed_bar_with_a_five_task_floor(self):
        self.assertEqual(route.call_for(4, 4)[0], "too_few_tasks")
        self.assertEqual(route.call_for(0, 4)[0], "too_few_tasks")
        self.assertEqual(route.call_for(5, 5)[0], "local")
        self.assertEqual(route.call_for(0, 5)[0], "frontier")
        self.assertEqual(route.call_for(4, 5)[0], "too_close_to_call")


class SmallSampleTests(RouteTestCase):
    def test_too_few_tasks(self):
        self.add_run("a", [
            ("evals/tasks/real/bugfix-dhlisting-json", 1, 1),
            ("evals/tasks/real/bugfix-intelligence-json", 1, 1),
            ("evals/tasks/real/ci-paths-filter", 0, 1),
        ])
        code, stdout, _stderr = self.main()

        self.assertEqual(code, 0)
        self.assertIn("small-bugfix", stdout)
        self.assertIn("too few tasks", stdout)
        self.assertIn("A call needs 5 tasks in a group.", stdout)
        self.assertIn("Nothing is settled yet. 2 of 3 tasks passed", stdout)

    def test_smoke_only(self):
        self.add_run("smoke", [("evals/tasks/polyglot/go-octal", 1, 1)])
        code, stdout, _stderr = self.main()

        self.assertEqual(code, 1)
        self.assertIn("1 of 1 task passed (go-octal). That's one task, not a policy.", stdout)
        self.assertIn("Run the Route 10 preset from the Bench page (about 10 minutes at the pace of your earlier runs)",
                      stdout)
        self.assertNotIn("first try", stdout)

    def test_no_runs(self):
        code, stdout, _stderr = self.main()

        self.assertEqual(code, 1)
        self.assertIn("No suite runs in", stdout)
        self.assertIn("Route 10 preset from the Bench page", stdout)

    def test_runs_only_from_another_setup(self):
        self.add_run("a", [("evals/tasks/real/bugfix-dhlisting-json", 1, 1)], setup="a" * 64)
        self.add_run("b", [("evals/tasks/real/ci-paths-filter", 1, 1)], setup="b" * 64)

        def props(_url, **_kwargs):
            return {"model_alias": "someone/else:Q4", "n_ctx": 65536, "total_slots": 1}

        code, stdout, _stderr = self.main(get_json=props)

        self.assertEqual(code, 1)
        self.assertIn(f"None of your runs on {MACHINE} used the setup running now (someone/else:Q4).", stdout)
        self.assertIn("aaaaaaaaaaaa", stdout)
        self.assertIn("bbbbbbbbbbbb", stdout)
        self.assertIn("Pick one with ./localgauge route --setup ID.", stdout)

    def test_setup_flag_picks_one_by_prefix(self):
        self.add_run("a", [("evals/tasks/real/bugfix-dhlisting-json", 1, 1),
                           ("evals/tasks/real/ci-paths-filter", 1, 1)], setup="a" * 64)
        self.add_run("b", [("evals/tasks/real/ci-paths-filter", 0, 1)], setup="b" * 64)

        document = self.policy(setup="aaaaaa")

        self.assertEqual(document["setup"]["id"], "a" * 64)
        self.assertEqual(document["sources"], ["a"])

    def test_server_down_with_one_setup_uses_it_and_says_so(self):
        self.add_run("a", [("evals/tasks/real/bugfix-dhlisting-json", 1, 1),
                           ("evals/tasks/real/ci-paths-filter", 1, 1)])
        code, stdout, _stderr = self.main()
        self.assertEqual(code, 0)
        self.assertIn("didn't answer; using the only setup in your runs.", stdout)


class OutputTests(RouteTestCase):
    def test_json_is_one_document_in_the_design_shape(self):
        self.add_reference_run(REAL_10, "real-10")
        code, stdout, stderr = self.main("--json")

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        document = json.loads(stdout)
        for key in ("record_type", "schema_version", "setup", "machine_id", "bar", "min_tasks",
                    "sources", "not_counted", "groups", "overall"):
            self.assertIn(key, document)
        self.assertEqual(document["record_type"], "routing_policy")
        self.assertEqual(document["schema_version"], 1)
        self.assertEqual(document["bar"], 0.5)
        self.assertEqual(document["min_tasks"], 5)
        self.assertEqual(document["machine_id"], MACHINE)
        group = document["groups"][0]
        self.assertEqual(group["kind"], "small-bugfix")
        self.assertIsNone(group["language"])
        self.assertEqual(group["tasks"], {"passed": 2, "total": 2})
        self.assertEqual(group["attempts"], {"passed": 6, "total": 6})
        self.assertEqual(group["interval"]["method"], "wilson-95-tasks")
        self.assertAlmostEqual(group["interval"]["low"], 0.342, places=3)
        self.assertEqual(group["interval"]["high"], 1.0)
        self.assertEqual(group["call"], "too_few_tasks")
        self.assertEqual(group["first_try"], "local")
        self.assertIs(group["settled"], False)
        self.assertEqual(group["failed_tasks"], [])
        self.assertEqual(group["to_settle"], "3 more passing tasks")

    def test_printed_real_followup_selects_only_counted_tasks(self):
        self.add_reference_run(REAL_10, "real-10")
        corpus = route._corpus(REPO)
        expected = [Path("evals/tasks/real") / name for kind, tasks in corpus.items()
                    if kind != route.EXERCISE for name, _language in tasks]

        code, stdout, _stderr = self.main()

        self.assertEqual(code, 0)
        label = f"all {len(expected)} real tasks:"
        self.assertIn(label, stdout)
        command = stdout.split(label, 1)[1].lstrip().replace("\\\n", "").splitlines()[0]
        argv = shlex.split(command)
        self.assertEqual(argv[:3], ["python3", "-m", "evals.run_suite"])
        args = run_suite.parser().parse_args(argv[3:])
        self.assertEqual(args.attempts, 1)
        self.assertCountEqual(args.fixtures, expected)
        self.assertTrue(STANDALONE_REAL_TASKS.isdisjoint(path.name for path in args.fixtures))

    def test_json_on_no_runs_is_still_one_document(self):
        code, stdout, _stderr = self.main("--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(stdout)["status"], "no_runs")

    def test_write_saves_atomically_to_the_ignored_path(self):
        self.add_reference_run(REAL_10, "real-10")
        target = self.results / "routing-policy.json"
        moves = []
        real_replace = os.replace

        def replace(source, destination):
            moves.append((Path(source), Path(destination)))
            return real_replace(source, destination)

        with mock.patch("evals.route.os.replace", side_effect=replace):
            code, stdout, _stderr = self.main("--write")

        self.assertEqual(code, 0)
        self.assertIn(f"Saved {target}", stdout)
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0][1], target)
        self.assertEqual(moves[0][0].parent, target.parent)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        self.assertEqual(json.loads(target.read_text())["record_type"], "routing_policy")
        self.assertEqual([path.name for path in self.results.iterdir() if path.name.startswith(".")], [])

    def test_the_saved_path_is_ignored_by_git(self):
        self.assertEqual(route.POLICY_PATH, Path("results/routing-policy.json"))
        checked = subprocess.run(["git", "check-ignore", "-q", str(route.POLICY_PATH)], cwd=REPO, check=False)
        self.assertEqual(checked.returncode, 0)

    def test_write_saves_nothing_without_a_policy(self):
        self.add_run("smoke", [("evals/tasks/polyglot/go-octal", 1, 1)])
        code, stdout, _stderr = self.main("--write")
        self.assertEqual(code, 1)
        self.assertIn("Nothing was saved.", stdout)
        self.assertFalse((self.results / "routing-policy.json").exists())

    def test_the_launcher_runs_route(self):
        completed = subprocess.run([str(REPO / "localgauge"), "route", "--help"], cwd=REPO,
                                   capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 0)
        self.assertIn("usage: localgauge route", completed.stdout)


if __name__ == "__main__":
    unittest.main()
