import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bench.remote import RemotePlanError, load_run, prepare_run
from bench.remote_driver import (
    collect_private_run,
    record_cost,
    runner_environment,
    run_coding_smoke,
    run_speed_step,
)
from tests.test_remote_benchmark import plan_document


class RemoteDriverTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(__file__).resolve().parents[1]
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        path = root / "plan.json"
        path.write_text(json.dumps(plan_document()))
        self.run = prepare_run(
            path,
            output_root=root / "runs",
            host_ref="opaque-host",
            remote_root="/private/remote/run",
            repo_root=self.repo,
        )

    def tearDown(self):
        self.temporary.cleanup()

    def test_runner_environment_uses_host_key_only_and_never_persists_name_in_plan(self):
        environment = runner_environment(self.run)

        self.assertEqual(environment["LOCALGAUGE_REMOTE_API_KEY"], self.run.key_path.read_text())
        self.assertNotIn("api_key_env", self.run.plan.document)

    def test_collection_refuses_any_private_key_copy_and_records_portable_hashes(self):
        (self.run.run_dir / "speed.json").write_text('{"record_type":"speed_probe"}')
        manifest = collect_private_run(self.run)
        names = {item["path"] for item in manifest["files"]}
        self.assertIn("speed.json", names)
        self.assertNotIn("api-key", names)

        (self.run.run_dir / "leak.txt").write_text(self.run.key_path.read_text())
        with self.assertRaisesRegex(RuntimeError, "API key"):
            collect_private_run(self.run)

    def test_records_operator_entered_cost_times_without_provider_automation(self):
        record_cost(
            self.run,
            paid_start="2026-12-06T20:00:00+00:00",
            paid_stop="2026-12-06T23:00:00+00:00",
            note="operator-entered receipt; no provider API",
        )

        ledger = self.run.load_state()["cost"]
        self.assertEqual(ledger["paid_start"], "2026-12-06T20:00:00+00:00")
        self.assertEqual(ledger["paid_stop"], "2026-12-06T23:00:00+00:00")
        self.assertEqual(len(ledger["notes"]), 1)

    def test_coding_smoke_limits_plan_to_two_tasks_one_attempt(self):
        endpoint = mock.Mock()
        endpoint.base_url = "http://127.0.0.1:18080/v1"
        endpoint.assert_unchanged = mock.Mock()
        with mock.patch("bench.remote_driver.subprocess.run") as process:
            process.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            run_coding_smoke(self.run, endpoint, repo_root=self.repo, context_window=65536)

        argv = process.call_args.args[0]
        fixture_indexes = [i for i, item in enumerate(argv) if item.startswith("evals/tasks/polyglot/")]
        self.assertEqual(len(fixture_indexes), 2)
        self.assertEqual(argv[argv.index("--attempts") + 1], "1")
        self.assertEqual(argv[argv.index("--concurrency") + 1], "1")
        self.assertNotIn(self.run.key_path.read_text(), " ".join(argv))

    def test_speed_step_creates_nested_fit_output_directory(self):
        endpoint = mock.Mock()
        endpoint.base_url = "http://127.0.0.1:18080/v1"
        endpoint.assert_unchanged = mock.Mock()
        output = self.run.run_dir / "fit" / "1x32k"
        with mock.patch("bench.remote_driver.subprocess.run", return_value=mock.Mock(returncode=0, stdout="", stderr="")):
            run_speed_step(
                self.run,
                endpoint,
                repo_root=self.repo,
                prompt_token_targets=[5000],
                repetitions=1,
                output_dir=output,
                step_name="fit-1x32k",
            )

        self.assertTrue(output.is_dir())

    def test_speed_step_keeps_secret_out_of_argv_and_checks_generation(self):
        endpoint = mock.Mock()
        endpoint.base_url = "http://127.0.0.1:18080/v1"
        endpoint.fingerprint = {"sha256": "a" * 64}
        endpoint.assert_unchanged = mock.Mock()
        with mock.patch("bench.remote_driver.subprocess.run") as process:
            process.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            run_speed_step(self.run, endpoint, repo_root=self.repo)

        argv = process.call_args.args[0]
        self.assertNotIn(self.run.key_path.read_text(), " ".join(argv))
        self.assertIn("--api-key-env", argv)
        endpoint.assert_unchanged.assert_called()


if __name__ == "__main__":
    unittest.main()
