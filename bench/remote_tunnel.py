"""Loopback SSH tunnel and endpoint-generation lifecycle for remote runs."""

from __future__ import annotations

import copy
import json
import os
import secrets
import stat
import statistics
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bench.http import get_json, validate_api_key, validate_endpoint_transport
from bench.serving import EndpointFingerprint, ServingAdapter, serving_adapter


class EndpointGenerationChanged(RuntimeError):
    """A tunnel or model endpoint changed underneath an active measurement row."""


_HOST_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")


def _validate_host_ref(host_ref: str) -> str:
    if (
        not isinstance(host_ref, str)
        or not host_ref
        or host_ref.startswith("-")
        or len(host_ref) > 128
        or any(character not in _HOST_CHARACTERS for character in host_ref)
    ):
        raise ValueError("SSH host ref must be one opaque alias")
    return host_ref


def _validate_port(value: int, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1024 or value > 65535:
        raise ValueError(f"{label} port must be between 1024 and 65535")
    return value


def build_tunnel_argv(
    host_ref: str,
    *,
    local_port: int,
    remote_port: int,
    local_address: str = "127.0.0.1",
) -> list[str]:
    """Build one forward with failure and keepalive controls, never a remote shell."""
    host_ref = _validate_host_ref(host_ref)
    if local_address != "127.0.0.1":
        raise ValueError("tunnel local bind must be loopback")
    local_port = _validate_port(local_port, "local")
    remote_port = _validate_port(remote_port, "remote")
    port = os.environ.get("LOCALGAUGE_REMOTE_SSH_PORT")
    identity_file = os.environ.get("LOCALGAUGE_REMOTE_SSH_IDENTITY_FILE")
    if port is not None and (not port.isdigit() or not 1 <= int(port) <= 65535):
        raise ValueError("LOCALGAUGE_REMOTE_SSH_PORT must be a valid port")
    command = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=15",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ServerAliveInterval=10",
        "-o", "ServerAliveCountMax=3",
        "-o", "LogLevel=ERROR",
    ]
    if identity_file is not None:
        command.extend((
            "-F", "/dev/null",
            "-o", "IdentityAgent=none",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-i", identity_file,
        ))
    if port is not None:
        command.extend(("-p", port))
    command.extend([
        "-N",
        "-L", f"{local_address}:{local_port}:{local_address}:{remote_port}",
        host_ref,
    ])
    return command


def write_private_key(path: Path, *, token: str | None = None) -> str:
    """Create a 0600 per-run key file atomically and return the key."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    key = token or secrets.token_urlsafe(32)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(descriptor, key.encode("utf-8"))
    finally:
        os.close(descriptor)
    return key


def read_private_key(path: Path) -> str:
    """Read only an existing 0600 key, with control characters refused."""
    path = Path(path)
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode != 0o600:
        raise RuntimeError("API key file must have mode 0600")
    key = path.read_text(encoding="utf-8").strip()
    if not key or any(ord(character) < 32 or ord(character) == 127 for character in key):
        raise RuntimeError("API key file is empty or contains control characters")
    return key


def timed_operation(operation: Callable[[], Any], repetitions: int = 5) -> dict[str, Any]:
    """Measure repeated no-op wall time; report raw samples and their median."""
    if repetitions < 1:
        raise ValueError("latency repetitions must be positive")
    samples = []
    for _ in range(repetitions):
        started = time.perf_counter()
        operation()
        samples.append(round((time.perf_counter() - started) * 1000, 6))
    return {
        "count": repetitions,
        "samples_ms": samples,
        "median_ms": statistics.median(samples),
    }


def endpoint_fingerprint(
    props: dict[str, Any],
    *,
    adapter: ServingAdapter | None = None,
) -> EndpointFingerprint:
    """Hash portable model/server fields through the serving adapter."""
    selected = adapter if adapter is not None else serving_adapter()
    return selected.fingerprint(props)


def _validated_fingerprint(value: object) -> EndpointFingerprint:
    if not isinstance(value, Mapping):
        raise EndpointGenerationChanged("endpoint fingerprint must be an object with a sha256 digest")
    digest = value.get("sha256")
    if (
        not isinstance(digest, str)
        or len(digest) != 64
        or any(character not in "0123456789abcdef" for character in digest)
    ):
        raise EndpointGenerationChanged("endpoint fingerprint sha256 digest is missing or invalid")
    identity = value.get("identity")
    if not isinstance(identity, dict):
        raise EndpointGenerationChanged("endpoint fingerprint identity is missing or invalid")
    return {"sha256": digest, "identity": copy.deepcopy(identity)}


def _stop_process(process: Any) -> None:
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


@dataclass
class RemoteEndpoint:
    """One immutable tunnel generation owned by the current run."""

    process: Any
    base_url: str
    model: str
    api_key: str
    fingerprint: EndpointFingerprint
    probe: Callable[[], EndpointFingerprint] | None = None
    noop_latency_ms: dict[str, Any] | None = None

    def assert_unchanged(self) -> None:
        if self.process.poll() is not None:
            raise EndpointGenerationChanged("SSH tunnel stopped; endpoint generation is invalid")
        if self.probe is None:
            return
        expected = _validated_fingerprint(self.fingerprint)
        current = _validated_fingerprint(self.probe())
        if current["sha256"] != expected["sha256"]:
            raise EndpointGenerationChanged("remote endpoint generation changed; do not resume this row")

    def close(self) -> None:
        _stop_process(self.process)

    def __enter__(self) -> "RemoteEndpoint":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()


def start_endpoint(
    *,
    host_ref: str,
    local_port: int,
    remote_port: int,
    model: str,
    api_key: str,
    log_path: Path,
    timeout_seconds: float = 30,
    poll_interval: float = 0.1,
    adapter: ServingAdapter | None = None,
) -> RemoteEndpoint:
    """Start one SSH tunnel and prove authenticated health/identity before use."""
    key = validate_api_key(api_key)
    if key is None:
        raise ValueError("authenticated tunnel requires an API key")
    base_url = f"http://127.0.0.1:{local_port}/v1"
    validate_endpoint_transport(base_url, key)
    selected_adapter = adapter if adapter is not None else serving_adapter(get_json=get_json)
    command = build_tunnel_argv(host_ref, local_port=local_port, remote_port=remote_port)
    log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        process = subprocess.Popen(command, stdout=descriptor, stderr=subprocess.STDOUT, start_new_session=True)
    finally:
        os.close(descriptor)
    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    handed_off = False
    try:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise EndpointGenerationChanged("SSH tunnel exited before authenticated health succeeded")
            try:
                selected_adapter.health(base_url, model, key)
                props = selected_adapter.props(base_url, model, key)
                fingerprint = _validated_fingerprint(selected_adapter.fingerprint(props))
                noop_latency_ms = timed_operation(
                    lambda: selected_adapter.health(base_url, model, key),
                    repetitions=5,
                )
                endpoint = RemoteEndpoint(
                    process=process,
                    base_url=base_url,
                    model=model,
                    api_key=key,
                    fingerprint=fingerprint,
                    noop_latency_ms=noop_latency_ms,
                    probe=lambda: _validated_fingerprint(
                        selected_adapter.fingerprint(
                            selected_adapter.props(base_url, model, key)
                        )
                    ),
                )
                handed_off = True
                return endpoint
            except (OSError, TimeoutError, ValueError, json.JSONDecodeError) as error:
                last_error = error
                time.sleep(poll_interval)
        raise EndpointGenerationChanged(
            f"SSH tunnel did not expose an authenticated endpoint: {type(last_error).__name__}"
        )
    finally:
        if not handed_off:
            _stop_process(process)
