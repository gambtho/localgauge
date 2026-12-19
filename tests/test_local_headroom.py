import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from bench import remote_cli
from bench.remote import prepare_run
from bench.remote_driver import LOCAL_HEADROOM_CHECK, run_coding_smoke, run_coding_step
from evals import local_headroom
from evals.local_headroom import Sampler, Thresholds
from evals.run_suite import parser, run
from evals.summarize_suite import markdown
from tests.test_eval_run_record import REPO, RunRecordTestCase
from tests.test_remote_benchmark import plan_document

GIB = 1024 ** 3


def reading(load_per_cpu, available_gib, cpus=24):
    return {
        "load_1m": None if load_per_cpu is None else load_per_cpu * cpus,
        "logical_cpus": cpus,
        "load_per_cpu": load_per_cpu,
        "available_memory_bytes": None if available_gib is None else int(available_gib * GIB),
    }


class FakeMachine:
    """Readings and a clock that tests move by hand, so nothing waits."""

    def __init__(self, *readings):
        self.readings = list(readings)
        self.now = 0.0

    def read(self):
        return self.readings.pop(0) if len(self.readings) > 1 else self.readings[0]

    def clock(self):
        return self.now

    def sampler(self, **kwargs):
        return Sampler(read=self.read, clock=self.clock, **kwargs)


def validate(schema_name, record):
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        return  # CI uses only the standard library.
    Draft202012Validator(json.loads((REPO / "schemas" / schema_name).read_text())).validate(record)


class ReadingTests(unittest.TestCase):
    def test_reads_load_per_cpu_and_available_memory(self):
        with tempfile.TemporaryDirectory() as root:
            meminfo = Path(root) / "meminfo"
            meminfo.write_text("MemTotal:       98873448 kB\nMemAvailable:   81882548 kB\n")
            with mock.patch.object(local_headroom, "MEMINFO", meminfo), \
                    mock.patch("os.getloadavg", return_value=(6.0, 2.0, 1.0)), \
                    mock.patch("os.cpu_count", return_value=24):
                measured = local_headroom.read_headroom()

        self.assertEqual(measured, {
            "load_1m": 6.0,
            "logical_cpus": 24,
            "load_per_cpu": 0.25,
            "available_memory_bytes": 81882548 * 1024,
        })

    def test_a_machine_without_the_memory_counter_reads_null(self):
        with mock.patch.object(local_headroom, "MEMINFO", Path("/nonexistent/meminfo")):
            self.assertIsNone(local_headroom.read_headroom()["available_memory_bytes"])


class CheckTests(unittest.TestCase):
    def test_enough_headroom_is_ok(self):
        document = local_headroom.check(read=lambda: reading(0.29, 76))

        self.assertEqual(document["decision"], "ok")
        self.assertFalse(document["override_used"])
        self.assertIn("0.29 per CPU", local_headroom.describe(document))
        self.assertIn("76.0 GiB available", local_headroom.describe(document))

    def test_high_load_or_little_memory_is_refused(self):
        for measured, reasons in (
            (reading(0.51, 76), ["load_per_cpu"]),
            (reading(0.1, 15.9), ["available_memory"]),
            (reading(0.9, 2), ["load_per_cpu", "available_memory"]),
        ):
            with self.subTest(reasons=reasons):
                document = local_headroom.check(read=lambda: measured)
                self.assertEqual(document["decision"], "refused")
                self.assertEqual(document["low_reasons"], reasons)

    def test_a_reading_at_the_threshold_passes(self):
        self.assertEqual(local_headroom.check(read=lambda: reading(0.5, 16))["decision"], "ok")

    def test_a_value_that_cannot_be_measured_is_refused(self):
        document = local_headroom.check(read=lambda: reading(0.1, None))

        self.assertEqual(document["decision"], "refused")
        self.assertEqual(document["unmeasured"], ["available_memory"])

    def test_the_override_starts_the_run_and_says_it_was_used(self):
        document = local_headroom.check(read=lambda: reading(0.9, 76), allow_low=True)

        self.assertEqual(document["decision"], "overridden")
        self.assertTrue(document["override_used"])

    def test_an_override_that_was_not_needed_is_not_recorded_as_used(self):
        document = local_headroom.check(read=lambda: reading(0.1, 76), allow_low=True)

        self.assertEqual(document["decision"], "ok")
        self.assertFalse(document["override_used"])


class SamplingTests(unittest.TestCase):
    def test_a_window_summarizes_its_own_samples_and_both_ends(self):
        machine = FakeMachine(reading(0.1, 80))
        sampler = machine.sampler()
        sampler.sample()  # before the attempt: not part of its window
        machine.now = 10
        machine.readings = [reading(0.2, 70)]
        window = sampler.window()
        for at, load, memory in ((60, 0.3, 60), (120, 0.4, 50)):
            machine.now = at
            machine.readings = [reading(load, memory)]
            sampler.sample()
        machine.now = 130
        machine.readings = [reading(0.25, 40)]
        summary = window.close()
        machine.now = 180
        machine.readings = [reading(0.9, 1)]
        sampler.sample()  # after the attempt

        self.assertEqual(summary, {
            "samples": 4,
            "load_per_cpu": {"min": 0.2, "median": 0.275, "max": 0.4},
            "available_memory_bytes": {"min": 40 * GIB, "median": 55 * GIB, "max": 70 * GIB},
            "low": False,
            "low_reasons": [],
        })

    def test_one_sample_past_a_threshold_flags_the_window(self):
        machine = FakeMachine(reading(0.1, 80))
        sampler = machine.sampler()
        window = sampler.window()
        machine.now = 60
        machine.readings = [reading(0.7, 80)]
        sampler.sample()
        machine.readings = [reading(0.1, 80)]
        machine.now = 90
        summary = window.close()

        self.assertTrue(summary["low"])
        self.assertEqual(summary["low_reasons"], ["load_per_cpu"])
        self.assertEqual(summary["load_per_cpu"]["max"], 0.7)

    def test_unmeasured_values_summarize_as_null_without_a_flag(self):
        summary = local_headroom.summarize([reading(None, None)], Thresholds())

        self.assertIsNone(summary["load_per_cpu"])
        self.assertIsNone(summary["available_memory_bytes"])
        self.assertFalse(summary["low"])

    def test_the_background_sampler_takes_samples_until_stopped(self):
        machine = FakeMachine(reading(0.1, 80))
        sampler = machine.sampler(interval_seconds=0.001)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / local_headroom.SAMPLES_FILE
            sampler.start(path)
            while len(path.read_text().splitlines()) < 3:
                pass
            sampler.stop()
            lines = path.read_text().splitlines()

        self.assertEqual(json.loads(lines[0])["load_per_cpu"], 0.1)
        self.assertIn("at", json.loads(lines[0]))


class AttemptRecordTests(RunRecordTestCase):
    def run_with(self, machine):
        return self.run_task(headroom=machine.sampler())

    def test_each_attempt_records_the_headroom_it_ran_with(self):
        record = self.run_with(FakeMachine(reading(0.2, 70), reading(0.3, 60)))

        self.assertEqual(record["attempts"][0]["local_headroom"], {
            "samples": 2,
            "load_per_cpu": {"min": 0.2, "median": 0.25, "max": 0.3},
            "available_memory_bytes": {"min": 60 * GIB, "median": 65 * GIB, "max": 70 * GIB},
            "low": False,
            "low_reasons": [],
        })
        self.assertEqual(record["local_headroom"]["thresholds"], {
            "max_load_per_cpu": 0.5,
            "min_available_memory_bytes": 16 * GIB,
        })
        validate("task_run.schema.json", record)

    def test_low_headroom_flags_the_attempt_and_leaves_the_verdict_alone(self):
        usual = self.run_task()["attempts"][0]
        flagged = self.run_with(FakeMachine(reading(0.2, 70), reading(0.2, 3)))["attempts"][0]

        self.assertTrue(flagged["local_headroom"]["low"])
        self.assertEqual(flagged["local_headroom"]["low_reasons"], ["available_memory"])
        for field in ("pass", "failure_category", "failing_criteria", "limit_stop"):
            self.assertEqual(flagged[field], usual[field])
        self.assertTrue(flagged["pass"])

    def test_a_run_without_sampling_gains_no_fields(self):
        record = self.run_task()

        self.assertNotIn("local_headroom", record)
        self.assertNotIn("local_headroom", record["attempts"][0])


class SuiteRecordTests(unittest.TestCase):
    def args(self, output_dir, *extra):
        return parser().parse_args([
            "evals/tasks/polyglot/go-alphametics",
            "evals/tasks/polyglot/python-zipper",
            "--base-url", "http://127.0.0.1:9999/v1",
            "--model", "owner/model:Q4",
            "--attempts", "2",
            "--max-tokens", "8192",
            "--timeout-seconds", "321",
            "--context-window", "32768",
            "--output-dir", str(output_dir),
            *extra,
        ])

    @staticmethod
    def evaluator(low):
        """Write task results the way run_task does, taking each attempt's window from the sampler."""
        def evaluate(args):
            fixture = Path(args.fixture)
            attempts = []
            for number in range(1, args.attempts + 1):
                attempt = {"attempt": number, "pass": True, "elapsed_wall_seconds": 1.0}
                if args._headroom is not None:
                    window = args._headroom.window()
                    if (fixture.name, number) in low:
                        args._headroom.read = lambda: reading(0.8, 70)
                    attempt["local_headroom"] = window.close()
                    args._headroom.read = lambda: reading(0.2, 70)
                attempts.append(attempt)
            (Path(args.output_dir) / f"{fixture.name}.json").write_text(json.dumps({
                "task": fixture.name,
                "language": "go" if fixture.name.startswith("go-") else "python",
                "fixture": str(fixture),
                "base_url": args.base_url,
                "model": args.model,
                "server": {"n_ctx": args.context_window, "total_slots": 1, "command": None},
                "settings": {
                    "attempts": args.attempts,
                    "max_tokens": args.max_tokens,
                    "timeout_seconds": args.timeout_seconds,
                },
                "attempts": attempts,
                "aborted": None,
            }))
            return 0
        return evaluate

    def run_suite(self, output_dir, *extra, low=()):
        sampler = Sampler(
            override_used="--local-headroom-overridden" in extra,
            interval_seconds=3600,
            read=lambda: reading(0.2, 70),
        )
        code = run(self.args(output_dir, *extra), evaluator=self.evaluator(set(low)), headroom=sampler)
        self.assertEqual(code, 0)
        return json.loads((output_dir / "summary.json").read_text())

    def test_the_suite_summarizes_its_samples_and_lists_flagged_attempts_for_a_rerun(self):
        with tempfile.TemporaryDirectory() as root:
            output_dir = Path(root) / "run"
            summary = self.run_suite(output_dir, low=[("python-zipper", 2)])
            text = (output_dir / "summary.md").read_text()

        headroom = summary["local_headroom"]
        self.assertEqual(headroom["rerun_candidates"], [
            {"task": "python-zipper", "attempt": 2, "low_reasons": ["load_per_cpu"]},
        ])
        self.assertEqual(headroom["samples"], 1)
        self.assertEqual(headroom["load_per_cpu"], {"min": 0.2, "median": 0.2, "max": 0.2})
        self.assertEqual(headroom["available_memory_bytes"]["min"], 70 * GIB)
        self.assertEqual(headroom["thresholds"]["max_load_per_cpu"], 0.5)
        self.assertFalse(headroom["override_used"])
        self.assertEqual((summary["overall"]["passes"], summary["overall"]["attempts"]), (4, 4))
        self.assertIn("python-zipper attempt 2 (load_per_cpu)", text)
        self.assertIn("consider re-running", text)
        validate("suite_summary.schema.json", summary)

    def test_the_suite_record_says_when_the_check_was_overridden(self):
        with tempfile.TemporaryDirectory() as root:
            summary = self.run_suite(Path(root) / "run", "--local-headroom-overridden")

        self.assertTrue(summary["local_headroom"]["override_used"])
        self.assertEqual(summary["local_headroom"]["rerun_candidates"], [])
        self.assertIn("operator's override", markdown(summary))

    def test_a_resumed_suite_keeps_the_samples_from_before(self):
        with tempfile.TemporaryDirectory() as root:
            output_dir = Path(root) / "run"
            self.run_suite(output_dir)
            sampler = Sampler(interval_seconds=3600, read=lambda: reading(0.4, 50))
            args = self.args(output_dir)
            args.resume = True
            self.assertEqual(run(args, evaluator=self.evaluator(set()), headroom=sampler), 0)
            samples = (output_dir / local_headroom.SAMPLES_FILE).read_text().splitlines()

        self.assertEqual([json.loads(line)["load_per_cpu"] for line in samples], [0.2, 0.4])

    def resume(self, output_dir, sampler):
        args = self.args(output_dir)
        args.resume = True
        self.assertEqual(run(args, evaluator=self.evaluator(set()), headroom=sampler), 0)
        return json.loads((output_dir / "summary.json").read_text())

    def test_a_resume_that_needs_no_override_keeps_the_earlier_one_on_record(self):
        with tempfile.TemporaryDirectory() as root:
            output_dir = Path(root) / "run"
            self.run_suite(output_dir, "--local-headroom-overridden")
            summary = self.resume(output_dir, Sampler(interval_seconds=3600, read=lambda: reading(0.2, 70)))

        self.assertTrue(summary["local_headroom"]["override_used"])

    def test_a_resume_with_stricter_thresholds_lists_earlier_attempts_past_them(self):
        with tempfile.TemporaryDirectory() as root:
            output_dir = Path(root) / "run"
            first = self.run_suite(output_dir)
            strict = Sampler(Thresholds(max_load_per_cpu=0.1), interval_seconds=3600, read=lambda: reading(0.05, 70))
            summary = self.resume(output_dir, strict)

        self.assertEqual(first["local_headroom"]["rerun_candidates"], [])
        self.assertEqual(summary["local_headroom"]["thresholds"]["max_load_per_cpu"], 0.1)
        self.assertEqual(len(summary["local_headroom"]["rerun_candidates"]), 4)

    def test_attempts_from_before_sampling_are_counted_as_unsampled(self):
        with tempfile.TemporaryDirectory() as root:
            output_dir = Path(root) / "run"
            self.assertEqual(run(self.args(output_dir), evaluator=self.evaluator(set())), 0)
            summary = self.resume(output_dir, Sampler(interval_seconds=3600, read=lambda: reading(0.2, 70)))
            text = (output_dir / "summary.md").read_text()

        self.assertEqual(summary["local_headroom"]["attempts_sampled"], 0)
        self.assertIn("None of the 0 sampled attempts", text)

    def test_the_flag_turns_sampling_on_and_a_plain_suite_stays_as_it_was(self):
        self.assertIsNone(local_headroom.from_args(self.args("out")))
        sampler = local_headroom.from_args(self.args(
            "out", "--local-headroom", "--local-headroom-max-load-per-cpu", "0.75",
            "--local-headroom-min-available-gib", "8", "--local-headroom-overridden",
        ))

        self.assertEqual(sampler.thresholds, Thresholds(0.75, 8 * GIB))
        self.assertTrue(sampler.override_used)
        with tempfile.TemporaryDirectory() as root:
            output_dir = Path(root) / "run"
            self.assertEqual(run(self.args(output_dir), evaluator=self.evaluator(set())), 0)
            self.assertNotIn("local_headroom", json.loads((output_dir / "summary.json").read_text()))
            self.assertFalse((output_dir / local_headroom.SAMPLES_FILE).exists())


class RemoteCodingTests(unittest.TestCase):
    def setUp(self):
        self.repo = REPO
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / "plan.json").write_text(json.dumps(plan_document()))
        self.run = prepare_run(
            root / "plan.json",
            output_root=root / "runs",
            host_ref="opaque-host",
            remote_root="/private/remote/run",
            repo_root=self.repo,
        )

    def run_private(self, measured, **kwargs):
        manifest = {"disk_free_bytes": 500 * GIB, "remote_root_disk_free_bytes": 500 * GIB}
        stderr = io.StringIO()
        with mock.patch("bench.remote_cli._manifest", return_value=manifest) as self.manifest, \
                mock.patch("bench.remote_cli.shutil.disk_usage", return_value=mock.Mock(free=500 * GIB)), \
                mock.patch("evals.local_headroom.read_headroom", return_value=measured), \
                mock.patch("bench.remote_cli._run_coding_matrix") as matrix, \
                mock.patch("bench.remote_cli.collect_private_run"), \
                redirect_stderr(stderr):
            try:
                remote_cli.run_private(
                    run=self.run,
                    repo_root=self.repo,
                    server_binary="llama-server",
                    model_root="/private/models",
                    local_port=None,
                    steps=["coding"],
                    **kwargs,
                )
            finally:
                self.matrix = matrix
                self.stderr = stderr.getvalue()
        return json.loads((self.run.run_dir / LOCAL_HEADROOM_CHECK).read_text())

    def test_coding_starts_on_measured_headroom_without_any_flag(self):
        check = self.run_private(reading(0.29, 76))

        self.matrix.assert_called_once()
        self.assertEqual(check["decision"], "ok")
        self.assertIn("local headroom ok", self.stderr)
        self.assertIn("76.0 GiB available", self.stderr)

    def test_coding_is_refused_before_any_server_work_when_headroom_is_low(self):
        with self.assertRaisesRegex(RuntimeError, "local headroom is low.*--allow-low-local-headroom"):
            self.run_private(reading(0.8, 76))

        self.matrix.assert_not_called()
        self.manifest.assert_not_called()
        check = json.loads((self.run.run_dir / LOCAL_HEADROOM_CHECK).read_text())
        self.assertEqual((check["decision"], check["low_reasons"]), ("refused", ["load_per_cpu"]))
        self.assertIn("local headroom refused", self.stderr)

    def test_the_override_runs_coding_and_reaches_the_suite_records(self):
        check = self.run_private(reading(0.8, 76), allow_low_local_headroom=True)

        self.matrix.assert_called_once()
        self.assertTrue(check["override_used"])
        self.assertIn("--local-headroom-overridden", self.suite_arguments())

    def test_every_remote_coding_suite_samples_local_headroom(self):
        self.run_private(reading(0.1, 76))

        for argv in self.suite_arguments(both=True):
            self.assertIn("--local-headroom", argv)
            self.assertNotIn("--local-headroom-overridden", argv)

    def suite_arguments(self, both=False):
        endpoint = mock.Mock()
        endpoint.base_url = "http://127.0.0.1:18080/v1"
        endpoint.fingerprint = {"sha256": "a" * 64}
        endpoint.assert_unchanged = mock.Mock()
        calls = []
        for step in (
            lambda: run_coding_step(self.run, endpoint, repo_root=self.repo, concurrency=1, context_window=65536),
            lambda: run_coding_smoke(self.run, endpoint, repo_root=self.repo, context_window=65536),
        ):
            with mock.patch("bench.remote_driver.subprocess.run") as process:
                process.return_value = mock.Mock(returncode=0, stdout="", stderr="")
                step()
            calls.append(process.call_args.args[0])
        return calls if both else calls[0]

    def test_the_old_released_flag_is_accepted_ignored_and_does_not_bypass_the_check(self):
        stderr = io.StringIO()
        with mock.patch("bench.remote_cli.load_run", return_value=self.run), \
                mock.patch("bench.remote_cli.validate_requested_steps"), \
                mock.patch("bench.remote_cli.run_private") as run_private, \
                redirect_stderr(stderr):
            code = remote_cli.main([
                "run", "--run-dir", str(self.run.run_dir), "--server-binary", "llama-server",
                "--model-root", "/private/models", "--steps", "coding", "--coding-released",
            ])

        self.assertEqual(code, 0)
        self.assertFalse(run_private.call_args.kwargs["allow_low_local_headroom"])
        self.assertIn("--coding-released is deprecated and ignored", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
