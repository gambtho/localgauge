"""The comparison report: made-up records in, score, interval, verdicts and refusals out."""

import contextlib
import io
import json
import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from evals import compare
from evals.catalogue import load_claim_set

ROOT = Path(__file__).resolve().parents[1]
LOCAL, FRONTIER = "example/local", "example/frontier"
PRIVATE_SET = "ab" * 32


def entry(repo, number, **changes):
    return {"repo": f"example/{repo}", "change": f"{number:040x}", "license": "MIT", "held_out": False,
            "tags": ["long"], "solution_public": {"date": "2026-11-01", "proxy": False}, **changes}


def request(prompt, **extra):
    return {"payload": {"usage": {"prompt_tokens": prompt, "completion_tokens": 10}}, **extra}


def attempt(passed, **changes):
    return {"pass": passed, "timed_out": False, "limit_stop": "none", "prepared_sha256": "files-1",
            "elapsed_wall_seconds": 100.0, "needed_intervention": False, "request_errors": [],
            "verification": {"ignored_files": {"rule": "remove_new"}},
            "metrics": {"generated_tokens": 1000, "failed_requests": 0, "server_requests": [request(1000)]}, **changes}


class CompareTestCase(unittest.TestCase):
    """Builds a catalogue, a claim set and two folders of records, then runs the command."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.public, self.private = {}, {}
        self.saved = 0

    def tasks(self, count, *, prefix="task", private=False, per_repo=2, **changes):
        """Add made-up tasks, ``per_repo`` to a repository, and return their names."""
        names = [f"{prefix}-{number:02d}" for number in range(count)]
        for number, name in enumerate(names):
            target = self.private if private else self.public
            target[name] = entry(f"{prefix}-{number // per_repo}", number, held_out=private, **changes)
        return names

    def save(self, side, name, passes, *, attempts=None, **changes):
        """Save one task record; ``passes`` is how many of its three attempts passed."""
        self.saved += 1
        rows = attempts if attempts is not None else [attempt(number < passes) for number in range(3)]
        model = LOCAL if side == "local" else FRONTIER
        private = name in self.private
        record = {
            "schema_version": 2, "record_type": "task_run", "run_id": f"run-{self.saved:04d}-{name}", "task": name,
            "held_out": private, **({"private_set_sha256": PRIVATE_SET} if private else {}),
            "started_at": f"2026-12-01T00:{self.saved // 60:02d}:{self.saved % 60:02d}+00:00", "aborted": None,
            "model": model, "setup": {"id": f"setup-{side}", "model": model},
            "task_set": {"id": "t", "version": f"version-{name}"},
            "comparison": {"profile": "compare-1", "eligible": True, "ineligible_reasons": [],
                           "endpoint": "local" if side == "local" else "hosted-chat"},
            "attempts": [{"attempt": number, **row} for number, row in enumerate(rows, 1)], **changes,
        }
        folder = self.root / side
        folder.mkdir(exist_ok=True)
        path = folder / f"{record['run_id']}.json"
        path.write_text(json.dumps(record))
        return path

    def write(self, name, document):
        path = self.root / name
        path.write_text(json.dumps({"schema_version": 1, **document}))
        return path

    def claim(self):
        catalogues = [self.write("catalogue.json", {"private_set_sha256": None, "tasks": self.public})] if self.public else []
        if self.private:
            catalogues.append(self.write("private.json", {"private_set_sha256": PRIVATE_SET, "tasks": self.private}))
        path = self.write("claim.json", {
            "id": "made-up", "tasks": list(self.public),
            "private_sets": [{"sha256": PRIVATE_SET}] if self.private else [],
        })
        return path, catalogues

    def command(self, *arguments):
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            code = compare.main([str(argument) for argument in arguments])
        return code, printed.getvalue()

    def inputs(self):
        path, catalogues = self.claim()
        return ["--claim-set", path, *(item for catalogue in catalogues for item in ("--catalogue", catalogue))]

    def label_easy(self, *, easy=()):
        """Freeze easy labels from a third, weaker local model that passes only the ``easy`` tasks."""
        for name in (*self.public, *self.private):
            path = self.save("labeller", name, 3 if name in easy else 0)
            record = json.loads(path.read_text())
            record["comparison"]["endpoint"] = "local"
            path.write_text(json.dumps(record))
        output = self.root / "easy.json"
        code, text = self.command("label-easy", *self.inputs(), "--local", self.root / "labeller", "--output", output)
        self.assertEqual(code, 0, text)
        return output

    def report(self, *extra):
        code, text = self.command("report", *self.inputs(), "--local", self.root / "local",
                                  "--frontier", self.root / "frontier", "--json", *extra)
        self.assertEqual(code, 0, text)
        self.text = self.command("report", *self.inputs(), "--local", self.root / "local",
                                 "--frontier", self.root / "frontier", *extra)[1]
        return json.loads(text)

    def both(self, names, local, frontier=3):
        for name in names:
            self.save("local", name, local)
            self.save("frontier", name, frontier)


class ScoreTests(CompareTestCase):
    def test_relative_success_is_a_ratio_of_means_shown_with_both_rates(self):
        first, second = self.tasks(2, per_repo=1)
        self.both([first], local=3, frontier=1)
        self.both([second], local=0, frontier=3)

        overall = self.report()["overall"]

        # Means are 1/2 and 2/3. An average of the two ratios would be 1.5.
        self.assertAlmostEqual(overall["r"], 0.75)
        self.assertAlmostEqual(overall["local_rate"], 1 / 2)
        self.assertAlmostEqual(overall["frontier_rate"], 2 / 3)
        self.assertEqual((overall["tasks"], overall["repositories"]), (2, 2))
        self.assertIn("50.0%", self.text)
        self.assertIn("66.7%", self.text)

    def test_a_local_model_can_score_above_one(self):
        self.both(self.tasks(2), local=3, frontier=2)
        self.assertAlmostEqual(self.report()["overall"]["r"], 1.5)

    def test_no_score_when_the_frontier_model_passes_under_half(self):
        names = self.tasks(4)
        self.both(names[:2], local=3, frontier=3)
        self.both(names[2:], local=0, frontier=0)
        self.assertIsNotNone(self.report()["overall"]["r"])

        self.save("frontier", self.tasks(1, prefix="extra")[0], 0)
        self.save("local", "extra-00", 0)
        report = self.report()
        self.assertIsNone(report["overall"]["r"])
        self.assertIn("frontier model passed under 50%", report["overall"]["refusal"])
        for tier in report["tiers"]:
            self.assertEqual(tier["verdict"], "not shown")
            self.assertTrue(any("under 50%" in reason for reason in tier["reasons"]))

    def test_the_interval_resamples_whole_repositories(self):
        # One repository passes everything and one nothing: every draw is one of three mixes.
        self.assertEqual(compare.bootstrap_interval([(6, 6), (0, 6)]), (0.0, 1.0))
        # The same twelve results in twelve repositories give a narrower interval.
        low, high = compare.bootstrap_interval([(3, 3), (0, 3)] * 6)
        self.assertGreater(low, 0.1)
        self.assertLess(high, 0.9)

    def test_the_interval_is_the_same_every_time(self):
        groups = [(2, 3), (1, 3), (5, 6), (0, 3)]
        self.assertEqual(compare.bootstrap_interval(groups), compare.bootstrap_interval(groups))

    def test_draws_where_the_frontier_passed_nothing_count_as_infinite(self):
        low, high = compare.bootstrap_interval([(3, 3), (3, 0)])
        self.assertEqual((low, high), (1.0, math.inf))
        # Nothing over nothing is still such a draw.
        self.assertEqual(compare.bootstrap_interval([(0, 0), (0, 0)]), (math.inf, math.inf))

    def test_an_unbounded_interval_is_printed_as_one(self):
        first, second = self.tasks(2, per_repo=1)
        self.both([first], local=3, frontier=3)
        self.both([second], local=3, frontier=0)
        self.assertEqual(self.report()["overall"]["interval"], {"low": 1.0, "high": None})
        self.assertIn("no upper limit", self.text)


class PairingTests(CompareTestCase):
    def setUp(self):
        super().setUp()
        self.names = self.tasks(3)
        self.both(self.names[1:], local=3)

    def refused(self, text):
        report = self.report()
        self.assertIsNone(report["overall"]["r"])
        self.assertIn("1 of 3 tasks", report["overall"]["refusal"])
        (problem,) = report["incomplete_tasks"]
        self.assertEqual(problem["task"], self.names[0])
        self.assertIn(text, problem["reason"])
        for tier in report["tiers"]:
            self.assertEqual(tier["verdict"], "not shown")
        self.assertIn(text, self.text)

    def test_a_missing_task_blocks_the_score(self):
        self.save("local", self.names[0], 3)
        self.refused("frontier-only has no attempts")

    def test_fewer_than_three_attempts_block_the_score(self):
        self.save("local", self.names[0], 3)
        self.save("frontier", self.names[0], 2, attempts=[attempt(True)] * 2)
        self.refused("frontier-only has 2 of 3 attempts")

    def test_running_a_task_again_never_replaces_its_first_three_attempts(self):
        self.save("local", self.names[0], 0)
        self.save("local", self.names[0], 3)
        self.save("frontier", self.names[0], 3)
        report = self.report()
        self.assertAlmostEqual(report["overall"]["r"], 2 / 3)
        self.assertEqual(report["extra_attempts"], [{"row": "local-only", "task": self.names[0], "attempts": 3}])
        self.assertIn(f"local-only, {self.names[0]}: 3 later attempts", self.text)

    def test_different_task_versions_are_not_paired(self):
        self.save("local", self.names[0], 3)
        self.save("frontier", self.names[0], 3, task_set={"id": "t", "version": "changed"})
        self.refused("different task_version")

    def test_different_prepared_files_are_not_paired(self):
        self.save("local", self.names[0], 3)
        self.save("frontier", self.names[0], 3, attempts=[attempt(True, prepared_sha256="files-2")] * 3)
        self.refused("different prepared_sha256")

    def test_different_scoring_rules_are_not_paired(self):
        self.save("local", self.names[0], 3)
        self.save("frontier", self.names[0], 3, attempts=[attempt(True, verification={})] * 3)
        self.refused("different scoring rule")

    def test_attempts_from_different_sandboxes_are_not_paired(self):
        self.save("local", self.names[0], 3, sandbox={"os": "macos", "backend": "seatbelt"})
        self.save("frontier", self.names[0], 3)
        self.refused("different sandbox")

    def test_one_side_with_mixed_files_is_not_scored(self):
        self.save("local", self.names[0], 3, attempts=[attempt(True), attempt(True), attempt(True, prepared_sha256="x")])
        self.save("frontier", self.names[0], 3)
        self.refused("local-only attempts used different prepared_sha256")

    def test_records_that_cannot_be_compared_are_listed_with_the_reason(self):
        self.save("frontier", self.names[0], 3)
        cases = {
            "no prepared_sha256": {"attempts": [attempt(True, prepared_sha256=None)] * 3},
            "no task version": {"task_set": {"id": "t", "version": None}},
            "not a compare-1 run": {"comparison": None},
            "Pi 1.8.0 ran": {"comparison": {"profile": "compare-1", "eligible": False, "endpoint": "local",
                                            "ineligible_reasons": ["Pi 1.8.0 ran"]}},
            "more than one model": {"setup": {"id": "s", "model": LOCAL, "roles": {"executor": {}}}},
        }
        for reason, changes in cases.items():
            with self.subTest(reason=reason):
                path = self.save("local", self.names[0], 3, **changes)
                self.refused("local-only has no attempts")
                self.assertIn(reason, self.report()["refused_records"][0]["reason"])
                path.unlink()

    def test_two_setups_on_one_side_are_an_error(self):
        self.save("local", self.names[0], 3, setup={"id": "other", "model": LOCAL})
        code, text = self.command("report", *self.inputs(), "--local", self.root / "local",
                                  "--frontier", self.root / "frontier")
        self.assertEqual(code, 2)
        self.assertIn("local-only records come from 2 setups", text)


class InfrastructureStopTests(CompareTestCase):
    def setUp(self):
        super().setUp()
        (self.name,) = self.tasks(1)
        self.save("frontier", self.name, 3)

    def test_provider_failures_are_listed_and_a_rerun_completes_the_task(self):
        failed = {"started_at": "s", "response_status": 429, "error": "slow down"}
        stopped = attempt(False, limit_stop=None, metrics=None, request_errors=[failed])
        self.save("local", self.name, 2, attempts=[attempt(True), stopped, attempt(True)])
        self.save("local", self.name, 0, attempts=[attempt(False)])

        report = self.report()

        self.assertAlmostEqual(report["overall"]["local_rate"], 2 / 3)
        (stop,) = report["infrastructure_stops"]
        self.assertEqual((stop["row"], stop["task"], stop["reason"]),
                         ("local-only", self.name, "the last request failed (429)"))
        self.assertIn("the last request failed (429)", self.text)

    def test_a_recovered_failure_and_limits_are_scored(self):
        failed = {"started_at": "s", "response_status": 503, "error": "busy"}
        cut_off = {"started_at": "s", "response_status": None, "error": "aborted"}
        recovered = attempt(False, request_errors=[failed], metrics={"generated_tokens": 1, "server_requests": [
            request(1000, error="busy"), request(1000)]})
        out_of_time = attempt(False, timed_out=True, limit_stop="time_limit", metrics=None, request_errors=[cut_off])
        out_of_tokens = attempt(False, limit_stop="token_limit")
        self.save("local", self.name, 0, attempts=[recovered, out_of_time, out_of_tokens])

        report = self.report()

        self.assertEqual(report["infrastructure_stops"], [])
        self.assertEqual(report["overall"]["local_rate"], 0)

    def test_retrying_a_provider_error_until_time_runs_out_is_a_stop(self):
        failed = {"started_at": "s", "response_status": 429, "error": "slow down"}
        self.save("local", self.name, 0, attempts=[
            attempt(False, timed_out=True, limit_stop="time_limit", metrics=None, request_errors=[failed])])
        self.assertEqual(len(self.report()["infrastructure_stops"]), 1)

    def test_a_connection_that_keeps_failing_until_time_runs_out_is_a_stop(self):
        lost = {"started_at": "s", "response_status": None, "error": "connection refused"}
        self.save("local", self.name, 0, attempts=[
            attempt(False, timed_out=True, limit_stop="time_limit", metrics=None, request_errors=[lost, lost])])
        self.assertEqual(len(self.report()["infrastructure_stops"]), 1)

    def timed_out(self, *last, ends=1798.0):
        """A timed-out attempt: a good request at 0 s, then the ``last`` requests a minute apart, the final one
        ending ``ends`` seconds after the first began."""
        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        requests = [{"started_at": start.isoformat(), "response_status": 200, "wall_seconds": 50.0}]
        for number, changes in enumerate(last, 1):
            requests.append({"started_at": (start + timedelta(minutes=number)).isoformat(), "response_status": 200,
                             "wall_seconds": 50.0, **changes})
        requests[-1]["wall_seconds"] = ends - 60 * len(last)
        return attempt(False, timed_out=True, limit_stop="time_limit", timeout_seconds=1800,
                       elapsed_wall_seconds=1800.5, metrics={"generated_tokens": 1, "server_requests": requests},
                       request_errors=[{key: request[key] for key in ("started_at", "response_status", "error")}
                                       for request in requests if "error" in request])

    def test_a_request_cut_off_by_the_time_limit_is_a_failure_whatever_status_the_proxy_logged(self):
        disconnected = {"error": "proxy client disconnected"}
        read_failed = {"response_status": 502, "error": "IncompleteRead(0 bytes read)"}
        self.save("local", self.name, 0, attempts=[
            self.timed_out(disconnected), self.timed_out(read_failed), self.timed_out({}, read_failed)])

        report = self.report()

        self.assertEqual(report["infrastructure_stops"], [])
        self.assertEqual(report["overall"]["local_rate"], 0)

    def test_a_provider_failure_well_before_the_time_limit_is_still_a_stop(self):
        busy, slow = {"response_status": 503, "error": "busy"}, {"response_status": 429, "error": "slow down"}
        lost = {"error": "connection reset"}
        self.save("local", self.name, 0, attempts=[self.timed_out(failed, ends=1000.0) for failed in (busy, slow, lost)])
        self.assertEqual([stop["reason"] for stop in self.report()["infrastructure_stops"]],
                         ["the last request failed (503)", "the last request failed (429)",
                          "the last request failed (connection or stream error)"])

    def test_two_failed_requests_in_a_row_at_the_time_limit_stay_a_stop(self):
        read_failed = {"response_status": 502, "error": "IncompleteRead(0 bytes read)"}
        busy, empty_busy = {"response_status": 503, "error": "busy"}, {"response_status": 503}
        self.save("local", self.name, 0, attempts=[self.timed_out(failed, read_failed) for failed in (busy, empty_busy)])
        self.assertEqual(len(self.report()["infrastructure_stops"]), 2)

    def test_an_attempt_with_no_request_at_all_is_a_setup_stop(self):
        self.save("local", self.name, 0, attempts=[attempt(False, limit_stop=None, metrics=None)])
        self.assertEqual(self.report()["infrastructure_stops"][0]["reason"], "no request reached the model")

    def test_attempts_finished_before_a_run_stopped_early_still_count(self):
        self.save("local", self.name, 0, attempts=[attempt(False)] * 2, aborted="RuntimeError: server went away")
        self.save("local", self.name, 3)

        report = self.report()

        self.assertAlmostEqual(report["overall"]["local_rate"], 1 / 3)
        self.assertEqual(report["infrastructure_stops"][0]["reason"], "the run stopped early (RuntimeError)")

    def test_a_failed_status_without_error_text_is_a_stop(self):
        requests = [request(1000), {"response_status": 503}]
        self.save("local", self.name, 0, attempts=[
            attempt(False, metrics={"generated_tokens": 1, "server_requests": requests})])
        self.assertEqual(self.report()["infrastructure_stops"][0]["reason"], "the last request failed (503)")


class TierTests(CompareTestCase):
    def full(self, local_passes=3, public=20, held_out=20, easy=0, frontier=3):
        names = self.tasks(public) + self.tasks(held_out, prefix="held", private=True)
        self.both(names, local=local_passes, frontier=frontier)
        return self.label_easy(easy=names[:easy])

    def verdicts(self, report):
        return {tier["name"]: tier["verdict"] for tier in report["tiers"]}

    def test_forty_tasks_reach_every_tier_but_the_one_that_needs_sixty(self):
        report = self.report("--easy-labels", self.full())

        self.assertEqual(self.verdicts(report), {
            "50% supplemental": "confirmed", "70% selective replacement": "confirmed",
            "85% daily-use alternative": "confirmed", "95% potential default": "not shown",
        })
        self.assertEqual(report["tiers"][3]["reasons"], ["40 tasks; this tier needs 60"])
        self.assertIn("95% potential default: not shown", self.text)

    def test_supported_needs_the_ratio_and_the_low_end(self):
        # R is 2/3 with no spread at all: over 50%, under 70%.
        report = self.report("--easy-labels", self.full(local_passes=2))
        self.assertEqual(self.verdicts(report)["50% supplemental"], "confirmed")
        self.assertEqual(report["tiers"][1]["reasons"], ["R is 66.7%; this tier needs 70%"])

    def test_supported_without_confirmed_and_a_low_end_that_is_too_low(self):
        def verdict(r, low):
            score = {"tasks": 60, "r": r, "interval": {"low": low, "high": 1.0}, "refusal": None}
            return compare.tier_verdicts(score, score, score, [])[1]

        self.assertEqual(verdict(0.70, 0.50)["verdict"], "supported")
        self.assertEqual(verdict(0.90, 0.70)["verdict"], "confirmed")
        self.assertEqual(verdict(0.90, 0.49)["reasons"], ["the interval's low end is 49.0%; this tier needs 50%"])

    def test_no_verdict_without_enough_held_out_tasks(self):
        report = self.report("--easy-labels", self.full(public=22, held_out=19))
        for tier in report["tiers"]:
            self.assertIn("19 held-out tasks; a tier needs 20", tier["reasons"])

    def test_no_verdict_without_enough_tasks_that_are_not_easy(self):
        report = self.report("--easy-labels", self.full(easy=21))
        for tier in report["tiers"]:
            self.assertIn("19 non-easy tasks; a tier needs 20", tier["reasons"])

    def test_the_held_out_and_non_easy_tasks_must_reach_the_tier_below(self):
        public, held = self.tasks(24), self.tasks(20, prefix="held", private=True)
        self.both(public, local=3)
        self.both(held, local=1)
        report = self.report("--easy-labels", self.label_easy(easy=public))
        # Overall R is 70%, held-out R is 33%.
        self.assertIn("R on held-out tasks is 33.3%; this tier needs 35%", report["tiers"][0]["reasons"])
        self.assertIn("R on non-easy tasks is 33.3%; this tier needs 50%", report["tiers"][1]["reasons"])

    def test_no_verdict_without_easy_labels_or_with_labels_for_other_files(self):
        labels = self.full()
        self.assertIn("40 tasks have no easy label", self.report()["tiers"][0]["reasons"])
        document = json.loads(labels.read_text())
        next(iter(document["tasks"].values()))["prepared_sha256"] = "other"
        labels.write_text(json.dumps(document))
        self.assertIn("1 task has no easy label", self.report("--easy-labels", labels)["tiers"][0]["reasons"])

    def test_the_model_that_set_the_labels_gets_no_verdict(self):
        labels = self.full()
        document = json.loads(labels.read_text())
        labels.write_text(json.dumps({**document, "model": LOCAL}))
        report = self.report("--easy-labels", labels)
        self.assertIn("this model set the easy labels", report["tiers"][0]["reasons"])


class EasyLabelTests(CompareTestCase):
    def test_two_of_three_passes_is_easy(self):
        names = self.tasks(2)
        for name, passes in zip(names, (2, 1)):
            self.save("local", name, passes)
        output = self.root / "labels.json"
        arguments = ("label-easy", *self.inputs(), "--local", self.root / "local", "--output", output)

        code, text = self.command(*arguments)

        self.assertEqual(code, 0, text)
        labels = json.loads(output.read_text())
        self.assertEqual({name: row["easy"] for name, row in labels["tasks"].items()}, dict(zip(names, (True, False))))
        self.assertEqual(labels["model"], LOCAL)
        # Labels are set once.
        frozen = output.read_bytes()
        code, text = self.command(*arguments)
        self.assertEqual(code, 2)
        self.assertIn("already exists", text)
        self.assertEqual(output.read_bytes(), frozen)

    def test_an_incomplete_or_hosted_run_freezes_nothing(self):
        names = self.tasks(2)
        self.save("local", names[0], 3)
        output = self.root / "labels.json"
        for side, reason in (("local", "1 task is incomplete"), ("frontier", "need a local run")):
            if side == "frontier":
                for name in names:
                    self.save(side, name, 3)
            code, text = self.command("label-easy", *self.inputs(), "--local", self.root / side, "--output", output)
            self.assertEqual(code, 2)
            self.assertIn(reason, text)
            self.assertFalse(output.exists())

    def test_labels_for_private_tasks_stay_out_of_git(self):
        (name,) = self.tasks(1, prefix="held", private=True)
        self.save("local", name, 3)
        (self.root / "tree" / ".git").mkdir(parents=True)
        code, text = self.command("label-easy", *self.inputs(), "--local", self.root / "local",
                                  "--output", self.root / "tree" / "labels.json")
        self.assertEqual(code, 2)
        self.assertIn("inside a Git work tree", text)


class GroupTests(CompareTestCase):
    def test_category_wording_follows_the_number_of_tasks(self):
        self.both(self.tasks(4, prefix="few", tags=["recovery"]), local=3)
        self.both(self.tasks(5, prefix="some", tags=["planning"]), local=3)
        self.both(self.tasks(20, prefix="many", tags=["multi-file"]), local=2)

        groups = {row["tag"]: row for row in self.report()["categories"]}

        self.assertEqual(groups["recovery"]["shows"], "tasks only")
        self.assertEqual(groups["recovery"]["task_names"], [f"few-{number:02d}" for number in range(4)])
        self.assertNotIn("local_rate", groups["recovery"])
        self.assertEqual(groups["planning"]["shows"], "direction only")
        self.assertNotIn("r", groups["planning"])
        self.assertEqual(groups["planning"]["interval"], {"low": 1.0, "high": 1.0})
        self.assertEqual(groups["multi-file"]["shows"], "looks viable")
        self.assertAlmostEqual(groups["multi-file"]["r"], 2 / 3)
        self.assertEqual(groups["exploration"]["tasks"], 0)

    def test_a_large_category_with_a_low_interval_does_not_look_viable(self):
        self.both(self.tasks(20), local=1)
        groups = {row["tag"]: row for row in self.report()["categories"]}
        self.assertEqual(groups["long"]["shows"], "R")

    def test_after_cutoff_keeps_only_tasks_dated_after_every_known_cutoff(self):
        def dated(date, proxy=False):
            return {"solution_public": {"date": date, "proxy": proxy}}

        names = [self.tasks(1, prefix=prefix, **dated(*when))[0] for prefix, when in {
            "old": ("2026-05-31",), "between": ("2026-07-31",), "new": ("2026-08-01",),
            "proxy": ("2026-09-01", True), "unknown": (None,)}.items()]
        self.both(names, local=3)
        cutoffs = {LOCAL: {"cutoff": "2026-05", "source": "https://example.invalid"},
                   FRONTIER: {"cutoff": "2026-07", "source": "https://example.invalid"}}

        group = self.report("--cutoffs", self.write("cutoffs.json", {"models": cutoffs}))["after_cutoff"]
        self.assertEqual((group["tasks"], group["proxy_dates"], group["r"]), (2, 1, 1.0))

        cutoffs[FRONTIER]["cutoff"] = None
        group = self.report("--cutoffs", self.write("cutoffs.json", {"models": cutoffs}))["after_cutoff"]
        self.assertEqual(group["tasks"], 0)
        self.assertIn(f"no training cutoff for {FRONTIER}", group["refusal"])

    def test_a_second_frontier_model_leaves_the_after_cutoff_group_alone(self):
        (name,) = self.tasks(1)
        self.both([name], local=3)
        second = self.save("second", name, 3)
        record = json.loads(second.read_text())
        record["setup"] = {"id": "setup-second", "model": "example/second"}
        second.write_text(json.dumps(record))
        cutoffs = self.write("cutoffs.json", {"models": {model: {"cutoff": "2026-05"} for model in (LOCAL, FRONTIER)}})
        self.assertEqual(self.report("--cutoffs", cutoffs, "--second-frontier", second)["after_cutoff"]["tasks"], 1)

    def test_the_score_is_repeated_without_tasks_a_compared_model_checked(self):
        self.both(self.tasks(2, prefix="clean"), local=0)
        self.both(self.tasks(2, prefix="seen", checked_by=[LOCAL]), local=3)
        group = self.report()["without_checked_tasks"]
        self.assertEqual((group["tasks"], group["r"]), (2, 0.0))


class RowTests(CompareTestCase):
    def test_the_three_rows_stay_apart(self):
        (name,) = self.tasks(1)
        self.both([name], local=3)
        rows = self.report()["rows"]
        self.assertEqual([row["row"] for row in rows], ["local-only", "frontier-only", "escalated"])
        self.assertEqual((rows[0]["model"], rows[1]["model"]), (LOCAL, FRONTIER))
        self.assertEqual(rows[2]["status"], "not available")
        self.assertIn("escalated", self.text)

    def test_a_second_frontier_model_is_scored_against_the_first(self):
        (name,) = self.tasks(1)
        self.both([name], local=3)
        path = self.save("second", name, 2)
        self.assertAlmostEqual(self.report("--second-frontier", path)["second_frontier"]["r"], 2 / 3)

    def test_measures_come_from_the_scored_attempts(self):
        first, second = self.tasks(2)
        big = {"generated_tokens": 4000, "failed_requests": 2, "server_requests": [request(10), request(70_000)]}
        self.save("local", first, 1, attempts=[
            attempt(False, metrics=big, needed_intervention=True), attempt(True), attempt(True)])
        self.save("local", second, 0)
        for name in (first, second):
            self.save("frontier", name, 3)

        row = self.report()["rows"][0]

        self.assertAlmostEqual(row["accepted_per_hour"], 2 * 3600 / 600)
        self.assertAlmostEqual(row["accepted_per_million_generated_tokens"], 2 / 9000 * 1e6)
        self.assertEqual(row["seconds_to_accepted_change"], {"median": 200.0, "not_reached": 1})
        self.assertEqual(row["attempts_before_first_pass"], 1)
        self.assertEqual(row["failed_requests"], 2)
        self.assertEqual(row["flagged_runs"], 1)
        self.assertEqual(row["pass_rate_by_largest_prompt"], {
            "under 32K": {"attempts": 5, "passes": 2}, "32K to 64K": {"attempts": 0, "passes": 0},
            "over 64K": {"attempts": 1, "passes": 0}, "unknown": {"attempts": 0, "passes": 0}})

    def test_a_missing_token_count_is_unknown_and_not_zero(self):
        (name,) = self.tasks(1)
        self.save("local", name, 3, attempts=[attempt(True), attempt(True), attempt(True, metrics=None)])
        self.save("frontier", name, 3)
        self.assertIsNone(self.report()["rows"][0]["accepted_per_million_generated_tokens"])


class ReportTests(CompareTestCase):
    def test_the_report_names_the_claim_set_and_catalogue_versions(self):
        self.both(self.tasks(1), local=3)
        report = self.report()
        path, catalogues = self.claim()
        claim = load_claim_set(path, catalogues)
        self.assertEqual(report["claim_set"], {"id": "made-up", "sha256": claim.sha256})
        self.assertEqual(report["catalogues"], list(claim.catalogues))
        self.assertIn(claim.sha256, self.text)
        self.assertIn(claim.catalogues[0], self.text)

    def test_two_different_records_with_one_run_id_are_an_error(self):
        (name,) = self.tasks(1)
        self.both([name], local=3)
        path = next((self.root / "local").iterdir())
        document = json.loads(path.read_text())
        document["attempts"][0]["pass"] = False
        (self.root / "local" / "copy").mkdir()
        (self.root / "local" / "copy" / path.name).write_text(json.dumps(document))
        code, text = self.command("report", *self.inputs(), "--local", self.root / "local",
                                  "--frontier", self.root / "frontier")
        self.assertEqual(code, 2)
        self.assertIn("two different records share one run id", text)

    def test_errors_about_private_tasks_do_not_name_them(self):
        self.tasks(2, prefix="hush", private=True)
        self.private["hush-01"]["tags"] = ["hard"]
        arguments = ("--local", self.root, "--frontier", self.root)
        code, text = self.command("report", *self.inputs(), *arguments)
        self.assertEqual(code, 2)
        self.assertIn("private-ababab-02 has tags other than", text)
        self.assertNotIn("hush", text)

        self.private["hush-01"]["tags"] = []
        inputs = self.inputs()
        self.write("claim.json", {"id": "x", "private_sets": [{"sha256": PRIVATE_SET, "tasks": ["hush-09"]}]})
        code, text = self.command("report", *inputs, *arguments)
        self.assertEqual(code, 2)
        self.assertIn("not in a catalogue", text)
        self.assertNotIn("hush", text)

    def test_private_task_names_are_never_printed(self):
        held = self.tasks(3, prefix="hush", private=True, tags=["recovery"])
        self.both(held[:1], local=3)
        self.save("local", held[1], 3, comparison=None)
        self.save("local", held[1], 3, aborted="RuntimeError: hush-01 broke")
        self.save("local", held[2], 0, attempts=[attempt(False, metrics=None)])

        report = self.report()

        self.assertEqual(len(report["incomplete_tasks"]), 2)
        self.assertTrue(report["refused_records"] and len(report["infrastructure_stops"]) == 2)
        for text in (json.dumps(report), self.text):
            self.assertNotIn("hush", text)
            self.assertIn("private-ababab-02", text)

    def test_a_private_task_from_another_version_of_the_set_does_not_count(self):
        (name,) = self.tasks(1, prefix="hush", private=True)
        self.save("local", name, 3, private_set_sha256="cd" * 32)
        self.save("frontier", name, 3)
        self.assertIsNone(self.report()["overall"]["r"])

    def test_a_public_task_and_a_private_one_with_the_same_name_stay_apart(self):
        self.tasks(1, prefix="same")
        self.tasks(1, prefix="same", private=True)
        self.private["same-00"]["repo"] = "example/elsewhere"
        for private, passes in ((True, 3), (False, 0)):
            identity = {"held_out": private, "private_set_sha256": PRIVATE_SET if private else None}
            self.save("local", "same-00", passes, **identity)
            self.save("frontier", "same-00", 3, **identity)
        self.assertAlmostEqual(self.report()["overall"]["r"], 0.5)

    def test_same_named_tasks_in_two_private_sets_stay_apart(self):
        other = "cd" * 32
        self.tasks(1, prefix="same", private=True)
        self.both(["same-00"], local=3)
        catalogues = [
            self.write("one.json", {"private_set_sha256": PRIVATE_SET, "tasks": self.private}),
            self.write("two.json", {"private_set_sha256": other, "tasks": {"same-00": entry("other", 7, held_out=True)}}),
        ]
        claim = self.write("claim.json", {"id": "x", "private_sets": [{"sha256": PRIVATE_SET}, {"sha256": other}]})
        arguments = ["report", "--claim-set", claim, "--catalogue", catalogues[0], "--catalogue", catalogues[1],
                     "--local", self.root / "local", "--frontier", self.root / "frontier", "--json"]
        code, text = self.command(*arguments)
        self.assertEqual(code, 0, text)
        self.assertIn("1 of 2 tasks can't be compared yet", text)

        for side, passes in (("local", 0), ("frontier", 3)):
            self.save(side, "same-00", passes, private_set_sha256=other)
        code, text = self.command(*arguments)
        self.assertEqual(json.loads(text)["overall"]["r"], 0.5)

    def test_errors_about_saved_results_do_not_show_their_path(self):
        self.tasks(1, prefix="hush", private=True)
        missing = self.root / "hush-00.json"
        dangling = self.root / "results"
        dangling.mkdir()
        (dangling / "run-hush-00.json").symlink_to(missing)
        for path in (missing, dangling):
            with self.subTest(path=path.name):
                code, text = self.command("report", *self.inputs(), "--local", path, "--frontier", path)
                self.assertEqual(code, 2)
                self.assertIn("saved result", text)
                self.assertNotIn("hush", text)

    def test_a_record_given_twice_counts_once(self):
        (name,) = self.tasks(1)
        self.both([name], local=3)
        path = next((self.root / "local").iterdir())
        (self.root / "local" / "copy").mkdir()
        (self.root / "local" / "copy" / path.name).write_bytes(path.read_bytes())
        self.assertEqual(self.report()["overall"]["r"], 1.0)


class ClaimSetTests(CompareTestCase):
    def refused(self, reason):
        path, catalogues = self.claim()
        with self.assertRaisesRegex(ValueError, reason):
            load_claim_set(path, catalogues)

    def test_one_task_per_upstream_change(self):
        first, second = self.tasks(2)
        self.public[second]["change"] = self.public[first]["change"]
        self.refused("one task per upstream change")

    def test_at_most_three_tasks_per_repository_counting_private_ones(self):
        self.tasks(3, per_repo=3)
        load_claim_set(*self.claim())
        self.tasks(1, prefix="held", private=True)
        self.private["held-00"] |= {"repo": "Example/Task-0", "change": "f" * 40}
        self.refused("at most 3 tasks per repository")

    def test_a_task_without_a_catalogue_entry_is_refused(self):
        self.tasks(1)
        path, catalogues = self.claim()
        path.write_text(json.dumps({"schema_version": 1, "id": "x", "tasks": ["go-octal"]}))
        with self.assertRaisesRegex(ValueError, "not in a catalogue: go-octal"):
            load_claim_set(path, catalogues)

    def test_a_private_set_needs_its_own_catalogue(self):
        self.tasks(1, prefix="held", private=True)
        path, _catalogues = self.claim()
        with self.assertRaisesRegex(ValueError, "no catalogue describes private set"):
            load_claim_set(path, [])

    def test_a_public_catalogue_cannot_hold_held_out_tasks_or_unknown_tags(self):
        self.tasks(1)
        self.public["task-00"]["held_out"] = True
        self.refused("held out")
        self.public["task-00"] |= {"held_out": False, "tags": ["hard"]}
        self.refused("tags other than")

    def test_the_committed_catalogue_covers_every_real_task_and_matches_it(self):
        tasks = json.loads((ROOT / "evals/catalogue.json").read_text())["tasks"]
        manifests = {path.parent.name: json.loads(path.read_text()) for path in ROOT.glob("evals/tasks/real/*/task.json")}
        self.assertEqual(set(tasks), set(manifests))
        for name, manifest in manifests.items():
            source = manifest["source"]
            self.assertEqual((tasks[name]["repo"], tasks[name]["change"], tasks[name]["license"]), (
                source["url"].removeprefix("https://github.com/").removesuffix(".git"),
                source["reference_commit"], source["license"]), name)

    def test_the_committed_claim_set_follows_the_rules_and_has_no_terse_copies(self):
        claim = load_claim_set(ROOT / "evals/claim-sets/public-1.json", [ROOT / "evals/catalogue.json"])
        self.assertFalse([task.key for task in claim.tasks if task.key.endswith("-terse")])
        self.assertEqual(claim.private_sets, set())


if __name__ == "__main__":
    unittest.main()
