import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bench.remote_tunnel import (
    EndpointGenerationChanged,
    RemoteEndpoint,
    build_tunnel_argv,
    endpoint_fingerprint,
    start_endpoint,
    timed_operation,
    read_private_key,
    write_private_key,
)
from bench.serving import EndpointFingerprint, LlamaCppAdapter


class RemoteTunnelTests(unittest.TestCase):
    def test_records_timed_noop_latency_statistics(self):
        clock = iter((0.0, 0.10, 1.0, 1.20, 2.0, 2.30)).__next__
        with mock.patch("bench.remote_tunnel.time.perf_counter", side_effect=clock):
            stats = timed_operation(lambda: None, repetitions=3)

        self.assertEqual(stats["count"], 3)
        self.assertEqual(stats["median_ms"], 200.0)
        self.assertEqual(stats["samples_ms"], [100.0, 200.0, 300.0])

    def test_writes_random_0600_key_and_never_accepts_bad_mode(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "api-key"
            key = write_private_key(path, token="random-key-value")

            self.assertEqual(key, "random-key-value")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(read_private_key(path), "random-key-value")
            path.chmod(0o640)
            with self.assertRaisesRegex(RuntimeError, "0600"):
                read_private_key(path)

    def test_tunnel_is_loopback_only_and_does_not_contain_secret(self):
        command = build_tunnel_argv(
            "opaque-host",
            local_port=18080,
            remote_port=8080,
            local_address="127.0.0.1",
        )

        self.assertEqual(command[-4:], ["-N", "-L", "127.0.0.1:18080:127.0.0.1:8080", "opaque-host"])
        self.assertIn("ExitOnForwardFailure=yes", command)
        self.assertNotIn("secret", " ".join(command))
        with self.assertRaisesRegex(ValueError, "host"):
            build_tunnel_argv("bad host", local_port=18080, remote_port=8080)
        with self.assertRaisesRegex(ValueError, "loopback"):
            build_tunnel_argv("opaque-host", local_port=18080, remote_port=8080, local_address="0.0.0.0")

    def test_endpoint_fingerprint_is_stable_and_changes_with_slot_or_model(self):
        props = {
            "build_info": "b13034-abcd",
            "model_path": "/private/models/model.gguf",
            "model_alias": "portable-model",
            "total_slots": 2,
            "n_ctx": 65536,
        }
        first = endpoint_fingerprint(props)
        self.assertEqual(first, endpoint_fingerprint(dict(props)))
        self.assertNotIn("/private", json.dumps(first, sort_keys=True))
        changed = dict(props, total_slots=1)
        self.assertNotEqual(first["sha256"], endpoint_fingerprint(changed)["sha256"])

    def test_adapter_fingerprint_is_copied_before_endpoint_handoff(self):
        fingerprint: EndpointFingerprint = {"sha256": "a" * 64, "identity": {"model": "portable"}}

        class Adapter(LlamaCppAdapter):
            def health(self, base_url, model=None, api_key=None):
                return {"status": "ok"}

            def props(self, base_url, model=None, api_key=None):
                return {}

            def fingerprint(self, props) -> EndpointFingerprint:
                return fingerprint

        process = mock.Mock()
        process.poll.return_value = None
        with tempfile.TemporaryDirectory() as temporary, mock.patch(
            "bench.remote_tunnel.subprocess.Popen",
            return_value=process,
        ):
            endpoint = start_endpoint(
                host_ref="opaque-host",
                local_port=18080,
                remote_port=8080,
                model="portable-model",
                api_key="secret",
                log_path=Path(temporary) / "tunnel.log",
                adapter=Adapter(),
            )

        fingerprint["sha256"] = "b" * 64
        with self.assertRaisesRegex(EndpointGenerationChanged, "generation"):
            endpoint.assert_unchanged()

    def test_rejects_missing_adapter_digest_and_reaps_tunnel(self):
        class Adapter(LlamaCppAdapter):
            def health(self, base_url, model=None, api_key=None):
                return {"status": "ok"}

            def props(self, base_url, model=None, api_key=None):
                return {}

            def fingerprint(self, props):  # type: ignore[override]
                return {"revision": "missing-digest"}

        process = mock.Mock()
        process.poll.return_value = None
        with tempfile.TemporaryDirectory() as temporary, mock.patch(
            "bench.remote_tunnel.subprocess.Popen",
            return_value=process,
        ):
            with self.assertRaisesRegex(EndpointGenerationChanged, "digest"):
                start_endpoint(
                    host_ref="opaque-host",
                    local_port=18080,
                    remote_port=8080,
                    model="portable-model",
                    api_key="secret",
                    log_path=Path(temporary) / "tunnel.log",
                    adapter=Adapter(),
                )

        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=5)

    def test_reaps_tunnel_when_injected_adapter_raises(self):
        class Adapter(LlamaCppAdapter):
            def health(self, base_url, model=None, api_key=None):
                raise RuntimeError("adapter failed")

        process = mock.Mock()
        process.poll.return_value = None
        with tempfile.TemporaryDirectory() as temporary, mock.patch(
            "bench.remote_tunnel.subprocess.Popen",
            return_value=process,
        ):
            with self.assertRaisesRegex(RuntimeError, "adapter failed"):
                start_endpoint(
                    host_ref="opaque-host",
                    local_port=18080,
                    remote_port=8080,
                    model="portable-model",
                    api_key="secret",
                    log_path=Path(temporary) / "tunnel.log",
                    adapter=Adapter(),
                )

        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=5)

    def test_asserts_generation_before_and_during_a_run(self):
        process = mock.Mock()
        process.poll.return_value = None
        endpoint = RemoteEndpoint(
            process=process,
            base_url="http://127.0.0.1:18080/v1",
            model="portable-model",
            api_key="secret",
            fingerprint={"sha256": "a" * 64, "identity": {}},
            probe=lambda: {"sha256": "a" * 64, "identity": {}},
        )

        endpoint.assert_unchanged()
        endpoint.probe = lambda: {"sha256": "b" * 64, "identity": {}}
        with self.assertRaisesRegex(EndpointGenerationChanged, "generation"):
            endpoint.assert_unchanged()
        process.poll.return_value = 7
        with self.assertRaisesRegex(EndpointGenerationChanged, "tunnel"):
            endpoint.assert_unchanged()

    def test_close_terminates_then_reaps_without_a_key_in_command(self):
        process = mock.Mock()
        process.poll.return_value = None
        process.wait.return_value = 0
        endpoint = RemoteEndpoint(
            process=process,
            base_url="http://127.0.0.1:18080/v1",
            model="portable-model",
            api_key="secret",
            fingerprint={"sha256": "a" * 64, "identity": {}},
        )

        endpoint.close()

        process.terminate.assert_called_once_with()
        process.wait.assert_called_once()


if __name__ == "__main__":
    unittest.main()
