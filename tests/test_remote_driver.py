import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bench.remote import prepare_run
from bench.remote_cli import _reuse_completed_coding_smoke, stop_owned_endpoint
from bench.remote_driver import (
    bind_output_generation,
    collect_idle_residency_baseline,
    collect_private_run,
    load_or_save_paging_start,
    paging_delta_from_timestamps,
    record_cost,
    residency_probe,
    run_coding_smoke,
    run_coding_step,
    run_speed_step,
    runner_environment,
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

    def test_cleanup_attempts_remote_server_when_tunnel_close_fails(self):
        endpoint = mock.Mock()
        endpoint.close.side_effect = RuntimeError("tunnel cleanup failed")
        stop = mock.Mock()

        with self.assertRaisesRegex(RuntimeError, "tunnel cleanup failed"):
            stop_owned_endpoint(self.run, endpoint, True, stop_remote=stop)

        stop.assert_called_once_with(self.run)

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

    def test_resume_reuses_original_paging_start(self):
        output = self.run.run_dir / "coding" / "c1"
        first = load_or_save_paging_start(output, {"platform": "linux", "process_id": 100, "pageins": 10})
        second = load_or_save_paging_start(output, {"platform": "linux", "process_id": 100, "pageins": 20})

        self.assertEqual(first, {"platform": "linux", "process_id": 100, "pageins": 10})
        self.assertEqual(second, first)
        with self.assertRaisesRegex(RuntimeError, "different server process"):
            load_or_save_paging_start(output, {"platform": "linux", "process_id": 101, "pageins": 1})

    def test_collection_reuses_pre_deletion_scan_only_for_unchanged_artifacts(self):
        from bench.remote import confirm_teardown

        artifact = self.run.run_dir / "speed.json"
        artifact.write_text('{"record_type":"speed_probe"}')
        first = collect_private_run(self.run)
        self.run.key_path.unlink()
        for item in ("instance", "volumes", "keys"):
            confirm_teardown(self.run, item, receipt="private operator evidence", at="2026-12-07T00:00:00+00:00")

        self.assertEqual(collect_private_run(self.run)["files"], first["files"])
        artifact.write_text('{"record_type":"changed"}')
        with self.assertRaisesRegex(RuntimeError, "changed since"):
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

    def test_coding_output_refuses_a_different_endpoint_generation(self):
        output = self.run.run_dir / "coding" / "c2"
        bind_output_generation(output, {"sha256": "a" * 64})
        with self.assertRaisesRegex(RuntimeError, "generation"):
            bind_output_generation(output, {"sha256": "b" * 64})

    def test_completed_suite_refuses_idle_resume_for_paging_evidence(self):
        endpoint = mock.Mock()
        endpoint.fingerprint = {"sha256": "a" * 64}
        endpoint.base_url = "http://127.0.0.1:18080/v1"
        endpoint.assert_unchanged = mock.Mock()
        output = self.run.run_dir / "coding-smoke" / "suite"
        output.mkdir(parents=True)
        (output / "suite-run.json").write_text(json.dumps({
            "fixtures": ["a", "b"],
            "completed_results": {"a": "a.json", "b": "b.json"},
        }))

        with self.assertRaisesRegex(RuntimeError, "already complete"):
            run_coding_smoke(self.run, endpoint, repo_root=self.repo, context_window=65536)

    def test_omlx_coding_scratch_stays_inside_the_private_run_directory(self):
        self.run.plan.document["runtime"]["engine"] = "omlx"
        self.run.plan.document["runtime"]["build"] = "0.8.5"
        environment = runner_environment(self.run, require_writable_runtime=True)

        self.assertEqual(
            Path(environment["XDG_RUNTIME_DIR"]),
            self.run.run_dir / "coding-scratch",
        )
        self.assertTrue(Path(environment["XDG_RUNTIME_DIR"]).is_dir())
        self.assertEqual(environment["LOCALGAUGE_SERVING_ADAPTER"], "omlx-v1")
        self.assertEqual(environment["LOCALGAUGE_SERVING_CAPACITY"], "1")
        self.assertEqual(
            json.loads(environment["PI_LOCAL_SAMPLING_PARAMS"]),
            {"enable_thinking": False},
        )

    def test_omlx_coding_runs_pass_the_private_scratch_folder_to_the_suite(self):
        self.run.plan.document["runtime"]["engine"] = "omlx"
        self.run.plan.document["runtime"]["build"] = "0.8.5"
        endpoint = mock.Mock()
        endpoint.base_url = "http://127.0.0.1:18080/v1"
        endpoint.fingerprint = {"sha256": "a" * 64}
        endpoint.assert_unchanged = mock.Mock()
        for step in (
            lambda: run_coding_smoke(self.run, endpoint, repo_root=self.repo, context_window=65536),
            lambda: run_coding_step(self.run, endpoint, repo_root=self.repo, concurrency=1, context_window=65536),
        ):
            with mock.patch("bench.remote_driver.subprocess.run") as process:
                process.return_value = mock.Mock(returncode=0, stdout="", stderr="")
                step()
            argv = process.call_args.args[0]
            self.assertEqual(Path(argv[argv.index("--scratch-dir") + 1]), self.run.run_dir / "coding-scratch")

    def test_llama_runner_clears_ambient_pi_sampling_params(self):
        with mock.patch.dict(
            os.environ,
            {"PI_LOCAL_SAMPLING_PARAMS": '{"enable_thinking":false}'},
        ):
            environment = runner_environment(self.run)

        self.assertNotIn("PI_LOCAL_SAMPLING_PARAMS", environment)

    def test_metal_runner_refuses_missing_writable_runtime_directory(self):
        self.run.plan.document["machine"]["backend"] = "metal"
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch("bench.remote_driver.os.access", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "writable local runtime"):
                runner_environment(self.run, require_writable_runtime=True)

    def test_coding_smoke_runs_all_eight_tasks_once(self):
        self.run.plan.document["machine"]["backend"] = "metal"
        endpoint = mock.Mock()
        endpoint.base_url = "http://127.0.0.1:18080/v1"
        endpoint.fingerprint = {"sha256": "a" * 64}
        endpoint.assert_unchanged = mock.Mock()
        inherited_runtime = self.temporary.name
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": inherited_runtime}), \
                mock.patch("bench.remote_driver.subprocess.run") as process:
            process.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            run_coding_smoke(self.run, endpoint, repo_root=self.repo, context_window=65536)

        argv = process.call_args.args[0]
        fixture_indexes = [i for i, item in enumerate(argv) if item.startswith("evals/tasks/polyglot/")]
        self.assertEqual(len(fixture_indexes), 8)
        self.assertEqual(argv[argv.index("--attempts") + 1], "1")
        self.assertEqual(argv[argv.index("--concurrency") + 1], "1")
        self.assertEqual(Path(argv[argv.index("--output-dir") + 1]).name, "suite")
        self.assertNotIn("--scratch-dir", argv)
        self.assertEqual(process.call_args.kwargs["env"]["XDG_RUNTIME_DIR"], inherited_runtime)
        self.assertNotIn(self.run.key_path.read_text(), " ".join(argv))

    def test_coding_paging_delta_uses_snapshot_timestamps(self):
        start = {
            "platform": "mac", "pageins": 100, "pageouts": 0, "compressor_pages": 0,
            "swap_used_bytes": 0, "page_size_bytes": 16384,
            "captured_at": "2026-12-08T00:00:00+00:00",
        }
        end = dict(start, pageins=1600, captured_at="2026-12-08T00:10:00+00:00")

        delta = paging_delta_from_timestamps(start, end)

        self.assertEqual(delta["duration_seconds"], 600)
        self.assertEqual(delta["pageins_delta"], 1500)

    def test_reuses_completed_smoke_only_for_matching_generation_and_context(self):
        generation = {"concurrency": 1, "context_tokens": 32768, "fit_id": "1x32k"}
        metadata = self.run.run_dir / "coding-smoke"
        suite = metadata / "suite"
        suite.mkdir(parents=True)
        fingerprint = {"sha256": "a" * 64, "identity": {"n_ctx": 32768}}
        (metadata / "endpoint-generation.json").write_text(json.dumps(fingerprint))
        summary = {"overall": {"passes": 4, "attempts": 8}, "server": {"n_ctx": 32768}}
        (suite / "summary.json").write_text(json.dumps(summary))
        (suite / "suite-run.json").write_text(json.dumps({
            "fixtures": [f"fixture-{index}" for index in range(8)],
            "completed_results": {f"fixture-{index}": f"{index}.json" for index in range(8)},
        }))

        self.assertEqual(
            _reuse_completed_coding_smoke(self.run, generation, fingerprint),
            summary,
        )
        (metadata / ".endpoint-invalid").write_text("endpoint changed\n")
        with self.assertRaisesRegex(RuntimeError, "invalidated"):
            _reuse_completed_coding_smoke(self.run, generation, fingerprint)
        (metadata / ".endpoint-invalid").unlink()
        with self.assertRaisesRegex(RuntimeError, "generation"):
            _reuse_completed_coding_smoke(self.run, generation, {"sha256": "b" * 64, "identity": {"n_ctx": 32768}})
        with self.assertRaisesRegex(RuntimeError, "context"):
            _reuse_completed_coding_smoke(
                self.run,
                dict(generation, context_tokens=65536),
                {"sha256": "a" * 64, "identity": {"n_ctx": 65536}},
            )

    def test_idle_baseline_uses_three_warm_repeat_durations(self):
        requests = [
            {"phase": "warm_repeat_1", "paging": {"duration_seconds": 2.0}},
            {"phase": "warm_repeat_2", "paging": {"duration_seconds": 3.0}},
            {"phase": "warm_repeat_3", "paging": {"duration_seconds": 4.0}},
        ]
        snapshots = [
            {"platform": "mac", "pageins": value, "pageouts": 0,
             "swap_used_bytes": 0, "compressor_pages": 1,
             "process_physical_footprint_bytes": 8 * 1024 ** 3,
             "page_size_bytes": 16384, "captured_at": captured_at}
            for value, captured_at in zip(
                (100, 110, 120, 130),
                (
                    "2026-12-08T00:00:00+00:00",
                    "2026-12-08T00:00:02+00:00",
                    "2026-12-08T00:00:05+00:00",
                    "2026-12-08T00:00:09+00:00",
                ),
            )
        ]
        sleeps = []
        clock = [0.0]

        def take_snapshot():
            value = snapshots.pop(0)
            clock[0] += 0.5
            return value

        def wait(seconds):
            sleeps.append(seconds)
            clock[0] += seconds

        baseline = collect_idle_residency_baseline(
            requests,
            snapshot=take_snapshot,
            sleep=wait,
            monotonic=lambda: clock[0],
        )

        self.assertEqual(sleeps, [1.5, 2.5, 3.5])
        self.assertEqual([item["phase"] for item in baseline], [
            "idle_baseline_1", "idle_baseline_2", "idle_baseline_3",
        ])
        self.assertEqual([item["paging"]["target_duration_seconds"] for item in baseline], [2.0, 3.0, 4.0])
        self.assertEqual([item["paging"]["pageins_delta"] for item in baseline], [10, 10, 10])
        self.assertEqual([item["paging"]["duration_seconds"] for item in baseline], [2.0, 3.0, 4.0])
        self.assertEqual(snapshots, [])

    def test_residency_probe_runs_one_cold_one_warm_and_three_warm_repeats(self):
        cache_modes = []
        snapshots = [
            {"platform": "mac", "pageins": value, "pageouts": 0, "compressor_pages": 1,
             "swap_used_bytes": 0, "process_physical_footprint_bytes": 8 * 1024 ** 3,
             "page_size_bytes": 16384,
             "captured_at": f"2026-12-08T00:00:{second:02d}+00:00"}
            for value, second in zip((100, 110, 115, 116, 117, 118), range(0, 12, 2))
        ]

        def operation(cache_prompt):
            cache_modes.append(cache_prompt)
            return {
                "payload": {
                    "usage": {"prompt_tokens": 5000, "completion_tokens": 2},
                    "timings": {"cache_n": 4990 if cache_prompt else 0, "prompt_n": 10,
                                "predicted_per_second": 20.0, "predicted_n": 2},
                },
                "wall_seconds": 1.0,
                "ttft_seconds": 0.2,
            }

        result = residency_probe(operation, snapshot=lambda: snapshots.pop(0))

        self.assertEqual(cache_modes, [False, True, True, True, True])
        self.assertEqual([item["phase"] for item in result], [
            "cold", "warm", "warm_repeat_1", "warm_repeat_2", "warm_repeat_3",
        ])
        self.assertEqual([item["paging"]["pageins_delta"] for item in result], [10, 5, 1, 1, 1])
        self.assertEqual([item["metrics"]["cached_tokens"] for item in result], [0, 4990, 4990, 4990, 4990])
        self.assertEqual(snapshots, [])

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
