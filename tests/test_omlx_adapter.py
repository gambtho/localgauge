import unittest
from typing import Any
from unittest import mock

from bench.serving import OmlxAdapter, serving_adapter


class OmlxAdapterTests(unittest.TestCase):
    def setUp(self):
        self.documents: dict[str, Any] = {
            "/health": {"status": "healthy", "pid": 123},
            "/v1/models": {
                "object": "list",
                "data": [{
                    "id": "Qwen3-8B-4bit",
                    "model_type": "llm",
                    "max_model_len": 32768,
                }],
            },
            "/v1/models/status": {
                "models": [{
                    "id": "Qwen3-8B-4bit",
                    "loaded": False,
                    "actual_size": 5100000000,
                    "max_context_window": 32768,
                    "engine_type": "batched",
                    "config_model_type": "qwen3",
                }],
            },
            "/api/status": {
                "status": "ok",
                "version": "0.8.5",
                "models_discovered": 1,
                "models_loaded": 0,
                "loaded_models": [],
                "active_requests": 0,
                "waiting_requests": 0,
                "model_memory_used": 0,
                "custom_kernels": {
                    "attention": {"available": True},
                    "lowbit": {"available": True},
                    "quant_matmul": {"available": True},
                },
            },
        }

    def get_json(self, url, **kwargs):
        path = url.split("127.0.0.1:18080", 1)[-1]
        path = path.split("?", 1)[0]
        return self.documents[path]

    def test_observes_sanitized_c1_identity_without_faking_llama_slots(self):
        adapter = OmlxAdapter(
            get_json=self.get_json,
            expected_model="Qwen3-8B-4bit",
            expected_version="0.8.5",
            expected_capacity=1,
        )

        props = adapter.props("http://127.0.0.1:18080/v1", "Qwen3-8B-4bit", "secret")
        identity = adapter.fingerprint(props)
        metadata = adapter.server_metadata(
            "http://127.0.0.1:18080/v1", 32768, "Qwen3-8B-4bit", "secret"
        )

        self.assertEqual(props["engine"], "omlx")
        self.assertEqual(props["build_info"], "omlx-0.8.5")
        self.assertEqual(props["n_ctx"], 32768)
        self.assertEqual(props["capacity_model"], "continuous_batch")
        self.assertEqual(props["max_active_requests"], 1)
        self.assertNotIn("total_slots", props)
        self.assertNotIn("model_path", props)
        self.assertEqual(identity["identity"]["engine"], "omlx")
        self.assertEqual(metadata["n_ctx"], 32768)
        self.assertEqual(metadata["total_slots"], 1)
        self.assertEqual(metadata["capacity_model"], "continuous_batch")

    def test_fingerprint_is_stable_when_model_loads_or_status_totals_change(self):
        adapter = OmlxAdapter(
            get_json=self.get_json,
            expected_model="Qwen3-8B-4bit",
            expected_version="0.8.5",
            expected_capacity=1,
        )
        before = adapter.fingerprint(adapter.props(
            "http://127.0.0.1:18080/v1", "Qwen3-8B-4bit", "secret"
        ))
        self.documents["/v1/models/status"]["models"][0]["loaded"] = True
        self.documents["/api/status"].update({
            "models_loaded": 1,
            "loaded_models": ["Qwen3-8B-4bit"],
            "total_requests": 9,
            "model_memory_used": 5100000000,
        })
        after = adapter.fingerprint(adapter.props(
            "http://127.0.0.1:18080/v1", "Qwen3-8B-4bit", "secret"
        ))

        self.assertEqual(before, after)

    def test_waits_for_healthy_and_refuses_mixed_or_foreign_work(self):
        adapter = OmlxAdapter(
            get_json=self.get_json,
            expected_model="Qwen3-8B-4bit",
            expected_version="0.8.5",
            expected_capacity=1,
        )
        self.documents["/health"] = {"status": "loading"}
        with self.assertRaisesRegex(TimeoutError, "loading"):
            adapter.health("http://127.0.0.1:18080/v1", "Qwen3-8B-4bit", "secret")
        self.documents["/health"] = {"status": "healthy"}

        self.documents["/api/status"]["active_requests"] = 1
        with self.assertRaisesRegex(RuntimeError, "active=1"):
            adapter.ensure_capacity(
                "http://127.0.0.1:18080/v1",
                "Qwen3-8B-4bit",
                required_slots=1,
                allowed_busy_slots=0,
                fail_closed=True,
                api_key="secret",
            )
        with self.assertRaisesRegex(RuntimeError, "active=1"):
            adapter.ensure_capacity(
                "http://127.0.0.1:18080/v1",
                "Qwen3-8B-4bit",
                required_slots=1,
                allowed_busy_slots=0,
                fail_closed=False,
                api_key="secret",
            )
        self.documents["/api/status"]["active_requests"] = 0

        self.documents["/v1/models"]["data"].append({
            "id": "other", "model_type": "llm", "max_model_len": 32768,
        })
        with self.assertRaisesRegex(RuntimeError, "exactly one"):
            adapter.props("http://127.0.0.1:18080/v1", "Qwen3-8B-4bit", "secret")

    def test_refuses_unavailable_required_native_kernels(self):
        adapter = OmlxAdapter(
            get_json=self.get_json,
            expected_model="Qwen3-8B-4bit",
            expected_version="0.8.5",
            expected_capacity=1,
        )
        self.documents["/api/status"]["custom_kernels"]["lowbit"] = {
            "available": False,
            "import_error": "kernel import failed",
        }

        with self.assertRaisesRegex(RuntimeError, "native kernels"):
            adapter.props("http://127.0.0.1:18080/v1", "Qwen3-8B-4bit", "secret")

    def test_refuses_c2_in_slice_two(self):
        adapter = OmlxAdapter(
            get_json=self.get_json,
            expected_model="Qwen3-8B-4bit",
            expected_version="0.8.5",
            expected_capacity=1,
        )

        with self.assertRaisesRegex(RuntimeError, "C1"):
            adapter.ensure_capacity(
                "http://127.0.0.1:18080/v1",
                required_slots=2,
                allowed_busy_slots=0,
                fail_closed=True,
            )

    def test_normalizes_and_aggregates_omlx_usage_without_llama_timings(self):
        adapter = OmlxAdapter(
            get_json=self.get_json,
            expected_model="Qwen3-8B-4bit",
            expected_version="0.8.5",
            expected_capacity=1,
        )
        payloads = [{
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "prompt_tokens_details": {"cached_tokens": 80},
                "time_to_first_token": 0.25,
                "time_to_first_visible_token": 0.30,
                "prompt_eval_duration": 0.20,
                "generation_duration": 0.50,
                "prompt_tokens_per_second": 100.0,
                "generation_tokens_per_second": 40.0,
            },
        }]

        metrics = adapter.normalize_metrics(
            payloads[0], wall_seconds=0.8, ttft_seconds=0.3
        )
        aggregate = adapter.aggregate_payloads(payloads * 2)

        self.assertEqual(metrics["input_tokens"], 100)
        self.assertEqual(metrics["cached_tokens"], 80)
        self.assertEqual(metrics["new_tokens"], 20)
        self.assertEqual(metrics["generated_tokens"], 20)
        self.assertEqual(metrics["prefill_tokens_per_second"], 100.0)
        self.assertEqual(metrics["generation_tokens_per_second"], 40.0)
        self.assertEqual(metrics["server_time_to_first_token_seconds"], 0.25)
        self.assertEqual(metrics["server_visible_time_to_first_token_seconds"], 0.30)
        self.assertEqual(aggregate["usage"]["prompt_tokens"], 200)
        self.assertEqual(aggregate["usage"]["completion_tokens"], 40)
        self.assertEqual(aggregate["usage"]["prompt_tokens_details"]["cached_tokens"], 160)
        self.assertEqual(aggregate["usage"]["prompt_eval_duration"], 0.4)
        self.assertEqual(aggregate["usage"]["generation_duration"], 1.0)
        self.assertEqual(aggregate["usage"]["prompt_tokens_per_second"], 100.0)
        self.assertEqual(aggregate["usage"]["generation_tokens_per_second"], 40.0)
        self.assertNotIn("timings", aggregate)

        incomplete = adapter.aggregate_payloads([
            payloads[0],
            {"usage": {"generation_duration": 0.5}},
        ])
        self.assertNotIn("prompt_tokens_per_second", incomplete.get("usage", {}))
        self.assertNotIn("generation_tokens_per_second", incomplete.get("usage", {}))

    def test_factory_selects_adapter_from_environment_without_engine_inference(self):
        with mock.patch.dict("os.environ", {"LOCALGAUGE_SERVING_ADAPTER": "omlx-v1"}, clear=False):
            adapter = serving_adapter(
                get_json=self.get_json,
                model="Qwen3-8B-4bit",
                version="0.8.5",
                capacity=1,
            )
        self.assertIsInstance(adapter, OmlxAdapter)


if __name__ == "__main__":
    unittest.main()
