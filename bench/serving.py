"""Backend adapters for serving endpoint observations and measurements."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypedDict
from urllib.error import HTTPError, URLError

from bench.http import get_json as http_get_json
from bench.http import model_url


class EndpointFingerprint(TypedDict):
    """Portable generation fingerprint required by endpoint consumers."""

    sha256: str
    identity: dict[str, Any]


class ServingAdapter(Protocol):
    """Backend boundary for observations consumed by Localgauge."""

    engine: str

    def health(self, base_url: str, model: str | None = None, api_key: str | None = None) -> Any: ...

    def props(self, base_url: str, model: str | None = None, api_key: str | None = None) -> dict[str, Any]: ...

    def fingerprint(self, props: dict[str, Any]) -> EndpointFingerprint: ...

    def inspect_identity(self, props: dict[str, Any]) -> EndpointIdentity: ...

    def server_metadata(
        self,
        base_url: str,
        context_window: int | None,
        model: str | None = None,
        api_key: str | None = None,
    ) -> dict[str, Any]: ...

    def ensure_capacity(
        self,
        base_url: str,
        model: str | None = None,
        *,
        required_slots: int,
        allowed_busy_slots: int,
        fail_closed: bool,
        api_key: str | None = None,
    ) -> None: ...

    def wait_for_capacity(
        self,
        base_url: str,
        *,
        model: str | None = None,
        timeout_seconds: float,
        poll_interval: float,
        allowed_busy_slots: int,
        monotonic: Callable[[], float],
        sleep: Callable[[float], None],
        api_key: str | None = None,
    ) -> float: ...

    def normalize_metrics(
        self,
        payload: dict[str, Any],
        *,
        wall_seconds: float | None = None,
        ttft_seconds: float | None = None,
    ) -> dict[str, int | float | None]: ...

    def aggregate_payloads(self, payloads: list[dict[str, Any]]) -> dict[str, Any]: ...


@dataclass(frozen=True)
class EndpointIdentity:
    """Separate immutable, lifecycle and transient endpoint observations.

    Only ``legacy_fingerprint`` is persisted by current llama.cpp callers.
    New adapters can carry stronger execution and lifecycle identities without
    changing the current llama checkpoint shape.
    """

    execution: dict[str, Any]
    lifecycle: dict[str, Any]
    observations: dict[str, Any]
    legacy_fingerprint: EndpointFingerprint


class LlamaCppAdapter:
    """Preserve llama.cpp's existing serving contract exactly."""

    engine = "llama.cpp"

    def __init__(
        self,
        *,
        get_json: Callable[..., Any] = http_get_json,
    ) -> None:
        self._get_json = get_json

    @staticmethod
    def _number(payload: dict[str, Any], key: str) -> int | float | None:
        value = payload.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return None
        return value if math.isfinite(value) else None

    @staticmethod
    def _key_kwargs(api_key: str | None) -> dict[str, str]:
        return {"api_key": api_key} if api_key else {}

    def inspect_identity(self, props: dict[str, Any]) -> EndpointIdentity:
        model_path = props.get("model_path")
        lifecycle = {
            "build_info": props.get("build_info"),
            "model_alias": props.get("model_alias"),
            "model_file": Path(model_path).name if isinstance(model_path, str) else None,
            "total_slots": props.get("total_slots"),
            "n_ctx": props.get("n_ctx") or (props.get("default_generation_settings") or {}).get("n_ctx"),
            "cache_type_k": props.get("cache_type_k"),
            "cache_type_v": props.get("cache_type_v"),
            "n_cpu_moe": props.get("n_cpu_moe"),
            "gpu_layers": props.get("gpu_layers"),
            "batch_size": props.get("batch_size"),
            "ubatch_size": props.get("ubatch_size"),
            "flash_attention": props.get("flash_attention"),
        }
        execution = {
            "build_info": lifecycle["build_info"],
            "model_alias": lifecycle["model_alias"],
            "model_file": lifecycle["model_file"],
        }
        encoded = json.dumps(
            lifecycle,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
        legacy_fingerprint: EndpointFingerprint = {
            "sha256": hashlib.sha256(encoded).hexdigest(),
            "identity": dict(lifecycle),
        }
        observations = {
            "capacity": {
                "total_slots": lifecycle["total_slots"],
                "n_ctx": lifecycle["n_ctx"],
            },
        }
        return EndpointIdentity(
            execution=execution,
            lifecycle=lifecycle,
            observations=observations,
            legacy_fingerprint=legacy_fingerprint,
        )

    def fingerprint(self, props: dict[str, Any]) -> EndpointFingerprint:
        return self.inspect_identity(props).legacy_fingerprint

    def health(self, base_url: str, model: str | None = None, api_key: str | None = None) -> Any:
        return self._get_json(
            model_url(base_url, "/health", model),
            **self._key_kwargs(api_key),
        )

    def props(self, base_url: str, model: str | None = None, api_key: str | None = None) -> dict[str, Any]:
        value = self._get_json(
            model_url(base_url, "/props", model),
            **self._key_kwargs(api_key),
        )
        return value

    def server_metadata(
        self,
        base_url: str,
        context_window: int | None,
        model: str | None = None,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        try:
            self.health(base_url, None, api_key)
            props = self.props(base_url, model, api_key)
        except (HTTPError, URLError, OSError, TimeoutError, ValueError, json.JSONDecodeError) as error:
            if isinstance(error, HTTPError):
                error.close()
            if context_window is not None:
                return {"n_ctx": context_window}
            raise
        generation = props.get("default_generation_settings") or {}
        observed_context = generation.get("n_ctx", props.get("n_ctx"))
        n_ctx = context_window if context_window is not None else observed_context
        if not isinstance(n_ctx, int) or isinstance(n_ctx, bool) or n_ctx < 1:
            raise RuntimeError("server /props did not provide a positive n_ctx")
        metadata = {
            "n_ctx": n_ctx,
            "build_info": props.get("build_info"),
            "model_alias": props.get("model_alias"),
            "total_slots": props.get("total_slots"),
        }
        for key in (
            "cache_type_k",
            "cache_type_v",
            "n_cpu_moe",
            "gpu_layers",
            "batch_size",
            "ubatch_size",
            "flash_attention",
            "draft",
            "mtp",
            "reasoning_budget",
        ):
            if props.get(key) is not None:
                metadata[key] = props[key]
        return metadata

    def ensure_capacity(
        self,
        base_url: str,
        model: str | None = None,
        *,
        required_slots: int,
        allowed_busy_slots: int,
        fail_closed: bool,
        api_key: str | None = None,
    ) -> None:
        key_kwargs = self._key_kwargs(api_key)
        try:
            slots = self._get_json(model_url(base_url, "/slots", model), **key_kwargs)
        except (HTTPError, URLError, OSError, TimeoutError, ValueError, json.JSONDecodeError) as error:
            if fail_closed:
                raise RuntimeError(f"could not inspect server slots: {error}") from error
            return
        if not isinstance(slots, list):
            if fail_closed:
                raise RuntimeError("could not inspect server slots: endpoint did not return a list")
            return
        if len(slots) < required_slots:
            raise RuntimeError(
                f"server needs at least {required_slots} slots, but only {len(slots)} are available"
            )
        busy_count = sum(
            bool(slot.get("is_processing"))
            for slot in slots
            if isinstance(slot, dict)
        )
        if busy_count > allowed_busy_slots:
            if allowed_busy_slots == 0:
                raise RuntimeError("server slot is already processing; stop measuring and report the blocker")
            raise RuntimeError(
                f"foreign busy slot budget exceeded: {busy_count} busy slots, "
                f"but this run owns only {allowed_busy_slots} in-flight slots"
            )

    def wait_for_capacity(
        self,
        base_url: str,
        *,
        model: str | None = None,
        timeout_seconds: float,
        poll_interval: float,
        allowed_busy_slots: int,
        monotonic: Callable[[], float],
        sleep: Callable[[float], None],
        api_key: str | None = None,
    ) -> float:
        started = monotonic()
        last_error: Exception | None = None
        while True:
            try:
                slots = self._get_json(
                    model_url(base_url, "/slots", model),
                    **self._key_kwargs(api_key),
                )
                last_error = None
                busy_count = sum(
                    bool(slot.get("is_processing"))
                    for slot in slots
                    if isinstance(slot, dict)
                ) if isinstance(slots, list) else allowed_busy_slots + 1
            except (HTTPError, URLError, OSError, TimeoutError, ValueError, json.JSONDecodeError) as error:
                last_error = error
                busy_count = allowed_busy_slots + 1
            elapsed = monotonic() - started
            if busy_count <= allowed_busy_slots:
                return elapsed
            if elapsed >= timeout_seconds:
                detail = f"; last /slots error: {last_error}" if last_error else ""
                raise RuntimeError(
                    f"server slot is still processing after {timeout_seconds:g} seconds{detail}"
                )
            sleep(poll_interval)

    @staticmethod
    def _sum_field(
        values: list[dict[str, Any]],
        section: str,
        field: str,
    ) -> int | float | None:
        present: list[int | float] = []
        for value in values:
            item = (value.get(section) or {}).get(field)
            if not isinstance(item, (int, float)) or isinstance(item, bool):
                return None
            present.append(item)
        return sum(present) if present else None

    @staticmethod
    def _aggregate_rate(
        payloads: list[dict[str, Any]],
        *,
        count_field: str,
        milliseconds_field: str,
        rate_field: str,
    ) -> float | None:
        total_tokens: int | float = 0
        total_seconds = 0.0
        for payload in payloads:
            timings = payload.get("timings") or {}
            tokens = timings.get(count_field)
            if not isinstance(tokens, (int, float)) or isinstance(tokens, bool):
                return None
            milliseconds = timings.get(milliseconds_field)
            rate = timings.get(rate_field)
            if isinstance(rate, (int, float)) and not isinstance(rate, bool) and rate > 0:
                seconds = tokens / rate
            elif isinstance(milliseconds, (int, float)) and not isinstance(milliseconds, bool) and milliseconds >= 0:
                seconds = milliseconds / 1000
            else:
                return None
            total_tokens += tokens
            total_seconds += seconds
        return total_tokens / total_seconds if total_seconds > 0 else None

    def normalize_metrics(
        self,
        payload: dict[str, Any],
        *,
        wall_seconds: float | None = None,
        ttft_seconds: float | None = None,
    ) -> dict[str, int | float | None]:
        usage = payload.get("usage") or {}
        timings = payload.get("timings") or {}
        input_tokens = self._number(usage, "prompt_tokens")
        generated_tokens = self._number(usage, "completion_tokens")
        cached_tokens = self._number(timings, "cache_n")
        new_tokens = self._number(timings, "prompt_n")
        estimated_ttft_seconds = None
        if ttft_seconds is None:
            prompt_ms = self._number(timings, "prompt_ms")
            generated_token_ms = self._number(timings, "predicted_per_token_ms")
            if prompt_ms is not None and generated_token_ms is not None:
                estimated_ttft_seconds = (prompt_ms + generated_token_ms) / 1000
        if new_tokens is None and input_tokens is not None and cached_tokens is not None:
            new_tokens = max(0, input_tokens - cached_tokens)

        server_generation_rate = self._number(timings, "predicted_per_second")
        estimated_generation_rate = None
        if (
            server_generation_rate is None
            and generated_tokens is not None
            and wall_seconds is not None
            and ttft_seconds is not None
            and wall_seconds > ttft_seconds
        ):
            estimated_generation_rate = generated_tokens / (wall_seconds - ttft_seconds)
        metrics: dict[str, int | float | None] = {
            "input_tokens": input_tokens,
            "cached_tokens": cached_tokens,
            "new_tokens": new_tokens,
            "generated_tokens": generated_tokens if generated_tokens is not None else self._number(timings, "predicted_n"),
            "prefill_tokens_per_second": self._number(timings, "prompt_per_second"),
            "generation_tokens_per_second": server_generation_rate,
            "wall_seconds": wall_seconds,
            "time_to_first_token_seconds": ttft_seconds,
        }
        if estimated_ttft_seconds is not None:
            metrics["estimated_time_to_first_token_seconds"] = estimated_ttft_seconds
        if estimated_generation_rate is not None:
            metrics["estimated_generation_tokens_per_second"] = estimated_generation_rate
        return metrics

    def aggregate_payloads(self, payloads: list[dict[str, Any]]) -> dict[str, Any]:
        aggregate: dict[str, Any] = {}
        usage: dict[str, Any] = {}
        for field in ("prompt_tokens", "completion_tokens"):
            values: list[int | float] = []
            for payload in payloads:
                metrics = self.normalize_metrics(payload)
                metric_name = "input_tokens" if field == "prompt_tokens" else "generated_tokens"
                value = metrics.get(metric_name)
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    values = []
                    break
                values.append(value)
            if values:
                usage[field] = sum(values)
        if usage:
            aggregate["usage"] = usage

        timings: dict[str, Any] = {}
        for field in ("cache_n", "prompt_n", "prompt_ms", "predicted_n", "predicted_ms"):
            value = self._sum_field(payloads, "timings", field)
            if value is not None:
                timings[field] = value
        prompt_rate = self._aggregate_rate(
            payloads,
            count_field="prompt_n",
            milliseconds_field="prompt_ms",
            rate_field="prompt_per_second",
        )
        generation_rate = self._aggregate_rate(
            payloads,
            count_field="predicted_n",
            milliseconds_field="predicted_ms",
            rate_field="predicted_per_second",
        )
        if prompt_rate is not None:
            timings["prompt_per_second"] = prompt_rate
        if generation_rate is not None:
            timings["predicted_per_second"] = generation_rate
        if timings:
            aggregate["timings"] = timings
        return aggregate


def llama_adapter(*, get_json: Callable[..., Any] = http_get_json) -> LlamaCppAdapter:
    """Build the default adapter without inferring an engine from the endpoint."""
    return LlamaCppAdapter(get_json=get_json)
