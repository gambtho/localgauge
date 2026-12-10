import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bench.run import direct_completion
from bench.speed_probe import (
    build_probe_prompt,
    direct_speed_plan,
    parser,
    portable_base_url,
    portable_server_command,
    probe,
    summarize_speed_runs,
    write_speed_summary,
)


class SpeedProbePlanTests(unittest.TestCase):
    def test_direct_completion_reads_incrementally_for_stream_ttft(self):
        frames = iter([
            b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n',
            (
                b'data: {"usage":{"prompt_tokens":2,"completion_tokens":1},'
                b'"timings":{"cache_n":0,"prompt_n":2,"predicted_n":1}}\n\n'
            ),
        ])

        class Response:
            def __init__(self):
                self.read_called = False
                self.read1_called = 0

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _size):
                self.read_called = True
                raise AssertionError("buffered read used")

            def read1(self, _size):
                self.read1_called += 1
                return next(frames, b"")

        response = Response()
        with mock.patch("bench.run.open_url", return_value=response):
            result = direct_completion(
                "http://127.0.0.1:8080/v1",
                "model",
                "hello",
                api_key=None,
                max_tokens=1,
                temperature=0,
                cache_prompt=False,
            )

        self.assertFalse(response.read_called)
        self.assertEqual(response.read1_called, 3)
        self.assertIsNotNone(result["ttft_seconds"])
        self.assertLess(result["ttft_seconds"], result["wall_seconds"])

    def test_redacts_secret_endpoint_and_paths_from_launch_command(self):
        command = (
            "llama-server --model /Volumes/Private/models/model.gguf "
            "--host 100.64.0.42 --api-key secret-value"
        )

        self.assertEqual(
            portable_server_command(
                command,
                "secret-value",
                "http://100.64.0.42:8080/v1",
            ),
            "llama-server --model model.gguf --host <endpoint-host> --api-key [REDACTED]",
        )
        self.assertIn(
            "--api-key [REDACTED]",
            portable_server_command(command, None, "http://127.0.0.1:8080/v1"),
        )

    def test_writes_schema2_record_with_machine_and_launch_provenance(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            args = parser().parse_args([
                "--base-url", "https://100.64.0.2:8080/v1",
                "--api-key-env", "TEST_BENCH_KEY",
                "--machine-id", "apple-m6-mac-mini-24gb",
                "--server-command",
                (
                    "llama-server --model Inkling-2-Mini-UD-Q3_K_XL.gguf "
                    "--ctx-size 65536 --parallel 1 --cache-type-k q8_0 "
                    "--cache-type-v q8_0 --batch-size 2048 --ubatch-size 64 "
                    "--gpu-layers 999 --flash-attn on --reasoning-budget 0 "
                    "--api-key secret-value"
                ),
                "--output-dir", temporary_dir,
                "--repetitions", "1",
                "--prompt-token-targets", "1000",
            ])
            props = {
                "build_info": "b12651-f5e6915c2",
                "model_alias": "unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL",
                "total_slots": 1,
                "model_path": "/external/models/Inkling.gguf",
                "default_generation_settings": {"n_ctx": 65536},
            }
            with (
                mock.patch.dict("os.environ", {"TEST_BENCH_KEY": "secret-value"}),
                mock.patch("bench.speed_probe.get_json", side_effect=[{}, props]),
                mock.patch("bench.speed_probe.direct_speed_plan"),
            ):
                self.assertEqual(probe(args), 0)

            output = next(Path(temporary_dir).glob("*.json"))
            document = json.loads(output.read_text())
            self.assertEqual(document["schema_version"], 2)
            self.assertEqual(document["record_type"], "speed_probe")
            self.assertEqual(document["machine_id"], "apple-m6-mac-mini-24gb")
            self.assertEqual(document["setup"]["profile"], "direct-http")
            self.assertEqual(document["server"]["launch"]["ubatch"], 64)
            self.assertIn("--ubatch-size 64", document["server"]["command"])
            self.assertNotIn("secret-value", json.dumps(document))
            self.assertEqual(document["base_url"], "https://<endpoint-host>:8080/v1")

    def test_router_model_selector_is_sent_with_health_and_props(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            args = parser().parse_args([
                "--model", "org/example:model",
                "--output-dir", temporary_dir,
                "--repetitions", "1",
                "--prompt-token-targets", "1000",
            ])
            props = {"default_generation_settings": {"n_ctx": 65536}}
            with (
                mock.patch("bench.speed_probe.get_json", side_effect=[{}, props]) as get_json,
                mock.patch("bench.speed_probe.direct_speed_plan"),
            ):
                self.assertEqual(probe(args), 0)

        self.assertEqual(
            [call.args[0] for call in get_json.call_args_list],
            [
                "http://127.0.0.1:8080/health?model=org%2Fexample%3Amodel",
                "http://127.0.0.1:8080/props?model=org%2Fexample%3Amodel",
            ],
        )

    def test_without_a_model_health_and_props_urls_stay_bare(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            args = parser().parse_args([
                "--model", "",
                "--output-dir", temporary_dir,
                "--repetitions", "1",
                "--prompt-token-targets", "1000",
            ])
            props = {"default_generation_settings": {"n_ctx": 65536}}
            with (
                mock.patch("bench.speed_probe.get_json", side_effect=[{}, props]) as get_json,
                mock.patch("bench.speed_probe.direct_speed_plan"),
            ):
                self.assertEqual(probe(args), 0)

        self.assertEqual(
            [call.args[0] for call in get_json.call_args_list],
            ["http://127.0.0.1:8080/health", "http://127.0.0.1:8080/props"],
        )

    def test_marks_cached_cold_samples_as_contaminated(self):
        def operation(_prompt, cache_prompt):
            return {
                "payload": {
                    "usage": {"prompt_tokens": 10, "completion_tokens": 1},
                    "timings": {"cache_n": 7, "prompt_n": 3, "predicted_n": 1},
                },
                "wall_seconds": 0.5,
                "ttft_seconds": 0.25,
            }

        runs = direct_speed_plan(operation, [1000], 1, nonce="stable")

        self.assertEqual(runs[0]["status"], "cold_cache_contaminated")
        self.assertNotIn("direct_cold", summarize_speed_runs(runs)["1000"])

    def test_marks_warm_cache_state_unknown_instead_of_confirmed(self):
        def operation(_prompt, _cache_prompt):
            return {
                "payload": {
                    "usage": {"prompt_tokens": 10, "completion_tokens": 1},
                    "timings": {"prompt_n": 10, "predicted_n": 1},
                },
                "wall_seconds": 0.5,
                "ttft_seconds": 0.25,
            }

        runs = direct_speed_plan(operation, [1000], 1, nonce="stable")

        self.assertEqual(runs[1]["status"], "warm_cache_unknown")

    def test_summary_marks_aborted_partial_measurements(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            path = Path(temporary_dir) / "summary.md"
            write_speed_summary(path, {
                "model": "model",
                "server": {"n_ctx": 65536},
                "repetitions": 3,
                "medians": {},
                "aborted": "warm request failed",
                "runs": [],
                "memory": {},
            })

            self.assertIn("Benchmark aborted: warm request failed", path.read_text())

    def test_marks_interrupts_and_uses_unique_output_identity(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            args = parser().parse_args([
                "--output-dir", temporary_dir,
                "--repetitions", "1",
                "--prompt-token-targets", "1000",
            ])
            props = {
                "build_info": "b12651-f5e6915c2",
                "model_alias": "example/model",
                "total_slots": 1,
                "default_generation_settings": {"n_ctx": 65536},
            }
            with (
                mock.patch("bench.speed_probe.get_json", side_effect=[{}, props]),
                mock.patch("bench.speed_probe.direct_speed_plan", side_effect=KeyboardInterrupt),
                self.assertRaises(KeyboardInterrupt),
            ):
                probe(args)

            output = next(Path(temporary_dir).glob("*.json"))
            document = json.loads(output.read_text())
            self.assertRegex(output.name, r"^\d{8}T\d{6}Z-[0-9a-f]{8}-speed-probe\.json$")
            self.assertEqual(document["aborted"], "benchmark interrupted")

    def test_does_not_inherit_reference_launch_without_mac_server_command(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            args = parser().parse_args([
                "--output-dir", temporary_dir,
                "--machine-id", "apple-m6-mac-mini-24gb",
                "--model", "unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL",
                "--repetitions", "1",
                "--prompt-token-targets", "1000",
            ])
            props = {
                "build_info": None,
                "model_alias": "unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL",
                "total_slots": 1,
                "default_generation_settings": {"n_ctx": 65536},
            }
            with (
                mock.patch("bench.speed_probe.get_json", side_effect=[{}, props]),
                mock.patch("bench.speed_probe.direct_speed_plan"),
            ):
                probe(args)

            document = json.loads(next(Path(temporary_dir).glob("*.json")).read_text())
            self.assertIsNone(document["server"]["launch"]["build"])
            self.assertIsNone(document["server"]["launch"]["ubatch"])
            self.assertEqual(
                document["settings"]["reasoning_control"],
                "server reasoning budget not specified",
            )
            self.assertIn("server.launch.build", document["unknown_reasons"])
            self.assertIn("server.launch.ubatch", document["unknown_reasons"])

    def test_defaults_server_reasoning_budget_to_unknown(self):
        args = parser().parse_args([])

        self.assertIsNone(args.server_reasoning_budget)

    def test_records_nonzero_server_reasoning_budget_as_provenance(self):
        args = parser().parse_args(["--server-reasoning-budget", "-1"])

        self.assertEqual(args.server_reasoning_budget, -1)

    def test_redacts_non_loopback_result_endpoint(self):
        self.assertEqual(
            portable_base_url("http://100.64.0.42:8080/v1"),
            "http://<endpoint-host>:8080/v1",
        )
        self.assertEqual(portable_base_url("http://127.0.0.1:8080/v1"),
                         "http://127.0.0.1:8080/v1")

    def test_builds_repeatable_prompt_at_requested_word_target(self):
        first = build_probe_prompt(1000, "run-a")
        second = build_probe_prompt(1000, "run-a")

        self.assertEqual(first, second)
        self.assertTrue(first.startswith("run-a "))
        self.assertIn("answer briefly", first.lower())
        self.assertGreaterEqual(len(first.split()), 1000)

    def test_direct_plan_pairs_cold_then_warm_for_each_size_and_repetition(self):
        seen = []

        def operation(prompt, cache_prompt):
            seen.append((prompt, cache_prompt))
            return {
                "payload": {"usage": {"prompt_tokens": 10, "completion_tokens": 1},
                            "timings": {"cache_n": 0 if not cache_prompt else 10,
                                        "prompt_n": 10 if not cache_prompt else 0,
                                        "prompt_per_second": 10 if not cache_prompt else 0,
                                        "predicted_n": 1,
                                        "predicted_per_second": 2}},
                "wall_seconds": 0.5,
                "ttft_seconds": 0.25,
            }

        runs = direct_speed_plan(operation, [1000, 5000], 2, nonce="stable")

        self.assertEqual([run["prompt_target_tokens"] for run in runs], [1000] * 4 + [5000] * 4)
        self.assertEqual(
            [run["configuration"] for run in runs],
            ["direct_cold", "direct_warm"] * 4,
        )
        self.assertEqual([cache for _, cache in seen], [False, True] * 4)
        self.assertTrue(all(run["status"] == "ok" for run in runs))

    def test_preserves_completed_runs_when_a_later_request_fails(self):
        completed = []
        attempts = 0

        def operation(_prompt, _cache_prompt):
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                raise RuntimeError("warm request failed")
            return {
                "payload": {
                    "usage": {"prompt_tokens": 10, "completion_tokens": 1},
                    "timings": {
                        "cache_n": 0,
                        "prompt_n": 10,
                        "prompt_per_second": 10,
                        "predicted_n": 1,
                        "predicted_per_second": 2,
                    },
                },
                "wall_seconds": 0.5,
                "ttft_seconds": 0.25,
            }

        with self.assertRaisesRegex(RuntimeError, "warm request failed"):
            direct_speed_plan(operation, [1000], 1, nonce="stable", completed=completed)

        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0]["configuration"], "direct_cold")

    def test_derives_ttft_from_server_timings_when_stream_has_no_visible_text(self):
        from bench.metrics import extract_metrics

        metrics = extract_metrics({
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            "timings": {
                "cache_n": 0,
                "prompt_n": 10,
                "prompt_ms": 250.0,
                "prompt_per_second": 40.0,
                "predicted_n": 2,
                "predicted_ms": 100.0,
                "predicted_per_token_ms": 50.0,
                "predicted_per_second": 20.0,
            },
        }, wall_seconds=0.4, ttft_seconds=None)

        self.assertIsNone(metrics["time_to_first_token_seconds"])
        self.assertEqual(metrics["estimated_time_to_first_token_seconds"], 0.3)

    def test_estimates_generation_rate_when_endpoint_only_reports_usage(self):
        from bench.metrics import extract_metrics

        metrics = extract_metrics(
            {"usage": {"prompt_tokens": 5000, "completion_tokens": 256}},
            wall_seconds=10,
            ttft_seconds=2,
        )

        self.assertEqual(metrics["generated_tokens"], 256)
        self.assertEqual(metrics["estimated_generation_tokens_per_second"], 32)
        self.assertIsNone(metrics["generation_tokens_per_second"])

    def test_summary_separates_prompt_sizes_and_configurations(self):
        runs = [
            {"prompt_target_tokens": 1000, "configuration": "direct_cold", "status": "ok",
             "metrics": {"wall_seconds": 4, "prefill_tokens_per_second": 2}},
            {"prompt_target_tokens": 1000, "configuration": "direct_cold", "status": "ok",
             "metrics": {"wall_seconds": 2, "prefill_tokens_per_second": 6}},
            {"prompt_target_tokens": 5000, "configuration": "direct_cold", "status": "ok",
             "metrics": {"wall_seconds": 10, "prefill_tokens_per_second": 1}},
        ]

        self.assertEqual(
            summarize_speed_runs(runs),
            {
                "1000": {"direct_cold": {"wall_seconds": 3.0,
                                             "prefill_tokens_per_second": 4.0}},
                "5000": {"direct_cold": {"wall_seconds": 10,
                                             "prefill_tokens_per_second": 1}},
            },
        )


if __name__ == "__main__":
    unittest.main()
