import io
import json
import unittest
from unittest import mock

from bench.capture import parse_capture
from bench.metrics import extract_metrics
from bench.remote_tunnel import endpoint_fingerprint
from bench.serving import EndpointIdentity, LlamaCppAdapter
from evals.run_task import ensure_slot_available, server_metadata, wait_for_slot_idle


class FakeServingAdapter:
    engine = "fake"

    def __init__(self):
        self.calls = []

    def health(self, base_url, model=None, api_key=None):
        self.calls.append(("health", base_url, model, api_key))
        return {"status": "ok"}

    def props(self, base_url, model=None, api_key=None):
        self.calls.append(("props", base_url, model, api_key))
        return {"model": "fake"}

    def inspect_identity(self, props):
        self.calls.append(("inspect_identity", props))
        identity = self.fingerprint(props)
        return EndpointIdentity(
            execution={"engine": "fake"},
            lifecycle=identity["identity"],
            observations={},
            legacy_fingerprint=identity,
        )

    def fingerprint(self, props):
        self.calls.append(("fingerprint", props))
        return {"sha256": "f" * 64, "identity": {"engine": "fake"}}

    def server_metadata(self, base_url, context_window, model=None, api_key=None):
        self.calls.append(("server_metadata", base_url, context_window, model, api_key))
        return {"n_ctx": 123, "engine": "fake"}

    def ensure_capacity(
        self,
        base_url,
        model=None,
        *,
        required_slots,
        allowed_busy_slots,
        fail_closed,
        api_key=None,
    ):
        self.calls.append((
            "ensure_capacity",
            base_url,
            model,
            required_slots,
            allowed_busy_slots,
            fail_closed,
            api_key,
        ))

    def wait_for_capacity(
        self,
        base_url,
        *,
        model=None,
        timeout_seconds,
        poll_interval,
        allowed_busy_slots,
        monotonic,
        sleep,
        api_key=None,
    ):
        self.calls.append((
            "wait_for_capacity",
            base_url,
            model,
            timeout_seconds,
            poll_interval,
            allowed_busy_slots,
            api_key,
        ))
        return 0.25

    def normalize_metrics(self, payload, *, wall_seconds=None, ttft_seconds=None):
        self.calls.append(("normalize_metrics", payload, wall_seconds, ttft_seconds))
        return {"engine": "fake", "generated_tokens": 7}

    def aggregate_payloads(self, payloads):
        self.calls.append(("aggregate_payloads", payloads))
        return {"usage": {"prompt_tokens": 10, "completion_tokens": 1}}


class LlamaCppCompatibilityGoldenTests(unittest.TestCase):
    def test_fingerprint_is_byte_for_byte_compatible(self):
        props = {
            "build_info": "b13034-abcd",
            "model_path": "/private/models/model.gguf",
            "model_alias": "portable-model",
            "total_slots": 2,
            "n_ctx": 65536,
            "cache_type_k": "q8_0",
            "cache_type_v": "q8_0",
            "n_cpu_moe": 16,
            "gpu_layers": 40,
            "batch_size": 2048,
            "ubatch_size": 64,
            "flash_attention": True,
        }

        self.assertEqual(
            LlamaCppAdapter().fingerprint(props),
            {
                "sha256": "305e0f3e83f2c7468667ffbf6bd7b63912509932211dc158f2d8b7a5172b10c7",
                "identity": {
                    "batch_size": 2048,
                    "build_info": "b13034-abcd",
                    "cache_type_k": "q8_0",
                    "cache_type_v": "q8_0",
                    "flash_attention": True,
                    "gpu_layers": 40,
                    "model_alias": "portable-model",
                    "model_file": "model.gguf",
                    "n_cpu_moe": 16,
                    "n_ctx": 65536,
                    "total_slots": 2,
                    "ubatch_size": 64,
                },
            },
        )

    def test_identity_separates_stable_execution_lifecycle_and_observations_without_changing_legacy_hash(self):
        props = {
            "build_info": "b13034-abcd",
            "model_path": "/private/models/model.gguf",
            "model_alias": "portable-model",
            "total_slots": 2,
            "n_ctx": 65536,
            "batch_size": 2048,
            "request_observation": "transient",
        }

        inspected = LlamaCppAdapter().inspect_identity(props)

        self.assertEqual(inspected.execution, {
            "build_info": "b13034-abcd",
            "model_alias": "portable-model",
            "model_file": "model.gguf",
        })
        self.assertEqual(inspected.lifecycle["total_slots"], 2)
        self.assertEqual(inspected.lifecycle["n_ctx"], 65536)
        self.assertNotIn("request_observation", inspected.lifecycle)
        inspected.lifecycle["n_ctx"] = 1
        self.assertEqual(inspected.legacy_fingerprint["identity"]["n_ctx"], 65536)
        self.assertNotIn("execution", LlamaCppAdapter().fingerprint(props))
        self.assertEqual(
            inspected.legacy_fingerprint["sha256"],
            LlamaCppAdapter().fingerprint(props)["sha256"],
        )

    def test_metrics_shape_is_byte_for_byte_compatible(self):
        payload = {
            "usage": {"prompt_tokens": 125, "completion_tokens": 17},
            "timings": {
                "cache_n": 120,
                "prompt_n": 5,
                "prompt_ms": 24.0,
                "prompt_per_second": 208.333333,
                "predicted_n": 17,
                "predicted_ms": 900.0,
                "predicted_per_second": 18.888889,
            },
        }

        self.assertEqual(
            LlamaCppAdapter().normalize_metrics(
                payload,
                wall_seconds=1.25,
                ttft_seconds=0.03,
            ),
            {
                "input_tokens": 125,
                "cached_tokens": 120,
                "new_tokens": 5,
                "generated_tokens": 17,
                "prefill_tokens_per_second": 208.333333,
                "generation_tokens_per_second": 18.888889,
                "wall_seconds": 1.25,
                "time_to_first_token_seconds": 0.03,
            },
        )

    def test_payload_aggregation_is_owned_by_the_timing_adapter(self):
        payloads = [
            {
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                "timings": {
                    "cache_n": 8,
                    "prompt_n": 2,
                    "prompt_ms": 100,
                    "predicted_n": 2,
                    "predicted_ms": 500,
                },
            },
            {
                "usage": {"prompt_tokens": 12, "completion_tokens": 3},
                "timings": {
                    "cache_n": 9,
                    "prompt_n": 3,
                    "prompt_ms": 200,
                    "predicted_n": 3,
                    "predicted_ms": 750,
                },
            },
        ]

        self.assertEqual(
            LlamaCppAdapter().aggregate_payloads(payloads),
            {
                "usage": {"prompt_tokens": 22, "completion_tokens": 5},
                "timings": {
                    "cache_n": 17,
                    "prompt_n": 5,
                    "prompt_ms": 300,
                    "predicted_n": 5,
                    "predicted_ms": 1250,
                    "prompt_per_second": 16.666666666666664,
                    "predicted_per_second": 4.0,
                },
            },
        )

    def test_absent_timing_remains_unavailable(self):
        metrics = LlamaCppAdapter().normalize_metrics({
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        })

        self.assertIsNone(metrics["prefill_tokens_per_second"])
        self.assertIsNone(metrics["generation_tokens_per_second"])
        self.assertIsNone(metrics["time_to_first_token_seconds"])


class AdapterInjectionTests(unittest.TestCase):
    def test_public_wrappers_delegate_backend_semantics_to_fake_adapter(self):
        adapter = FakeServingAdapter()

        metadata = server_metadata(
            "http://127.0.0.1:8080/v1",
            4096,
            "model",
            api_key="secret",
            adapter=adapter,
        )
        ensure_slot_available(
            "http://127.0.0.1:8080/v1",
            model="model",
            required_slots=2,
            allowed_busy_slots=1,
            fail_closed=True,
            api_key="secret",
            adapter=adapter,
        )
        waited = wait_for_slot_idle(
            "http://127.0.0.1:8080/v1",
            model="model",
            allowed_busy_slots=1,
            api_key="secret",
            adapter=adapter,
        )
        fingerprint = endpoint_fingerprint({"raw": "props"}, adapter=adapter)
        metrics = extract_metrics(
            {"usage": {"completion_tokens": 7}},
            wall_seconds=1.0,
            ttft_seconds=0.1,
            adapter=adapter,
        )

        self.assertEqual(metadata, {"n_ctx": 123, "engine": "fake"})
        self.assertEqual(waited, 0.25)
        self.assertEqual(fingerprint["identity"], {"engine": "fake"})
        self.assertEqual(metrics, {"engine": "fake", "generated_tokens": 7})
        self.assertEqual(
            adapter.calls,
            [
                (
                    "server_metadata",
                    "http://127.0.0.1:8080/v1",
                    4096,
                    "model",
                    "secret",
                ),
                (
                    "ensure_capacity",
                    "http://127.0.0.1:8080/v1",
                    "model",
                    2,
                    1,
                    True,
                    "secret",
                ),
                (
                    "wait_for_capacity",
                    "http://127.0.0.1:8080/v1",
                    "model",
                    120,
                    0.5,
                    1,
                    "secret",
                ),
                ("fingerprint", {"raw": "props"}),
                (
                    "normalize_metrics",
                    {"usage": {"completion_tokens": 7}},
                    1.0,
                    0.1,
                ),
            ],
        )

    def test_capture_aggregation_uses_the_selected_adapter(self):
        adapter = FakeServingAdapter()
        stream = io.StringIO(json.dumps({
            "response_status": 200,
            "started_at": "2026-12-06T00:00:00+00:00",
            "response_text": 'data: {"usage":{"prompt_tokens":10,"completion_tokens":1},"timings":{}}\n\n',
            "wall_milliseconds": 100,
            "time_to_first_token_milliseconds": 10,
        }) + "\n")

        capture = parse_capture(stream, adapter=adapter)

        self.assertEqual(capture["payload"]["usage"]["completion_tokens"], 1)
        self.assertEqual(adapter.calls[0][0], "aggregate_payloads")

    def test_fake_adapter_does_not_reach_the_llama_http_dependency(self):
        adapter = FakeServingAdapter()

        with mock.patch("evals.run_task.get_json", side_effect=AssertionError("HTTP used")):
            server_metadata("http://127.0.0.1:8080/v1", 4096, adapter=adapter)
            ensure_slot_available("http://127.0.0.1:8080/v1", adapter=adapter)


if __name__ == "__main__":
    unittest.main()
