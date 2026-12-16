"""Backend adapters for serving endpoint observations and measurements."""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypedDict
from urllib.error import HTTPError, URLError

from bench.http import get_json as http_get_json
from bench.http import model_url, root_url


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


class OmlxAdapter:
    """oMLX C1 capability adapter with no llama-slot emulation."""

    engine = "omlx"

    def __init__(
        self,
        *,
        get_json: Callable[..., Any] = http_get_json,
        expected_model: str,
        expected_version: str,
        expected_capacity: int = 1,
    ) -> None:
        self._get_json = get_json
        self._expected_model = expected_model
        self._expected_version = expected_version
        if expected_capacity != 1:
            raise ValueError("oMLX C2 is not implemented; C1 is the supported capacity")
        self._expected_capacity = expected_capacity

    @staticmethod
    def _key_kwargs(api_key: str | None) -> dict[str, str]:
        return {"api_key": api_key} if api_key else {}

    @staticmethod
    def _number(value: Any) -> int | float | None:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return None
        return value if math.isfinite(value) else None

    def _get(self, base_url: str, path: str, api_key: str | None) -> dict[str, Any]:
        value = self._get_json(root_url(base_url, path), **self._key_kwargs(api_key))
        if not isinstance(value, dict):
            raise TypeError(f"oMLX {path} did not return an object")
        return value

    def health(self, base_url: str, model: str | None = None, api_key: str | None = None) -> Any:
        try:
            observed = self._get(base_url, "/health", api_key)
        except HTTPError as error:
            if error.code == 503:
                error.close()
                raise TimeoutError("oMLX is loading a pinned model") from error
            raise
        status = observed.get("status")
        if status == "loading":
            raise TimeoutError("oMLX is loading a pinned model")
        if status != "healthy":
            raise RuntimeError(f"oMLX health is not ready: {status}")
        return observed

    def props(self, base_url: str, model: str | None = None, api_key: str | None = None) -> dict[str, Any]:
        model_id = model or self._expected_model
        models = self._get(base_url, "/v1/models", api_key).get("data")
        if not isinstance(models, list) or len(models) != 1 or not isinstance(models[0], dict):
            raise RuntimeError("oMLX must expose exactly one serving model for C1")
        listed = models[0]
        if listed.get("id") != model_id or listed.get("model_type") not in {None, "llm"}:
            raise RuntimeError("oMLX model identity did not match the plan")
        max_model_len = listed.get("max_model_len")
        if not isinstance(max_model_len, int) or isinstance(max_model_len, bool) or max_model_len < 1:
            raise RuntimeError("oMLX model listing did not provide a positive context limit")

        status_models = self._get(base_url, "/v1/models/status", api_key).get("models")
        if not isinstance(status_models, list) or len(status_models) != 1 or not isinstance(status_models[0], dict):
            raise RuntimeError("oMLX model status must expose exactly one model")
        model_status = status_models[0]
        status_id = model_status.get("id")
        status_alias = model_status.get("model_alias")
        if model_id not in {status_id, status_alias}:
            raise RuntimeError("oMLX model status did not match the plan")
        context = model_status.get("max_context_window")
        if context is not None and context != max_model_len:
            raise RuntimeError("oMLX model context observations disagree")

        runtime = self._get(base_url, "/api/status", api_key)
        if runtime.get("status") != "ok" or runtime.get("version") != self._expected_version:
            raise RuntimeError("oMLX runtime version did not match the pinned version")
        if runtime.get("models_discovered") != 1 or runtime.get("models_loaded") not in {0, 1}:
            raise RuntimeError("oMLX runtime model population is ambiguous")
        loaded_models = runtime.get("loaded_models")
        if loaded_models not in (None, [], [model_id]):
            raise RuntimeError("oMLX loaded model set is ambiguous")
        kernels = runtime.get("custom_kernels")
        required_kernels = ("attention", "lowbit", "quant_matmul")
        if not isinstance(kernels, dict) or any(
            not isinstance(kernels.get(name), dict)
            or kernels[name].get("available") is not True
            for name in required_kernels
        ):
            raise RuntimeError("oMLX required native kernels are unavailable")
        active = runtime.get("active_requests")
        waiting = runtime.get("waiting_requests")
        if not isinstance(active, int) or isinstance(active, bool) or active < 0:
            raise RuntimeError("oMLX active request count is unavailable")
        if not isinstance(waiting, int) or isinstance(waiting, bool) or waiting < 0:
            raise RuntimeError("oMLX waiting request count is unavailable")
        return {
            "engine": "omlx",
            "adapter": "omlx-v1",
            "build_info": f"omlx-{self._expected_version}",
            "model_alias": model_id,
            "model_id": status_id or model_id,
            "n_ctx": max_model_len,
            "default_generation_settings": {"n_ctx": max_model_len},
            "capacity_model": "continuous_batch",
            "max_active_requests": self._expected_capacity,
            "active_requests": active,
            "waiting_requests": waiting,
            "models_discovered": runtime.get("models_discovered"),
            "models_loaded": runtime.get("models_loaded"),
            "custom_kernels": runtime.get("custom_kernels"),
        }

    def inspect_identity(self, props: dict[str, Any]) -> EndpointIdentity:
        execution = {
            "engine": "omlx",
            "adapter": "omlx-v1",
            "build_info": props.get("build_info"),
        }
        lifecycle = {
            **execution,
            "model_id": props.get("model_id"),
            "model_alias": props.get("model_alias"),
            "n_ctx": props.get("n_ctx"),
            "capacity_model": props.get("capacity_model"),
            "max_active_requests": props.get("max_active_requests"),
        }
        encoded = json.dumps(lifecycle, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        fingerprint: EndpointFingerprint = {
            "sha256": hashlib.sha256(encoded).hexdigest(),
            "identity": lifecycle,
        }
        return EndpointIdentity(
            execution=execution,
            lifecycle=dict(lifecycle),
            observations={
                "active_requests": props.get("active_requests"),
                "waiting_requests": props.get("waiting_requests"),
                "models_loaded": props.get("models_loaded"),
                "models_discovered": props.get("models_discovered"),
            },
            legacy_fingerprint=fingerprint,
        )

    def fingerprint(self, props: dict[str, Any]) -> EndpointFingerprint:
        return self.inspect_identity(props).legacy_fingerprint

    def server_metadata(
        self,
        base_url: str,
        context_window: int | None,
        model: str | None = None,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        props = self.props(base_url, model, api_key)
        n_ctx = props["n_ctx"]
        if context_window is not None and context_window > n_ctx:
            raise RuntimeError(
                f"oMLX effective context {n_ctx} is below the requested context {context_window}"
            )
        return {
            "n_ctx": n_ctx if context_window is None else int(context_window),
            "effective_n_ctx": n_ctx,
            "build_info": props["build_info"],
            "model_alias": props["model_alias"],
            "total_slots": 1,
            "capacity_model": "continuous_batch",
            "max_active_requests": 1,
            "engine": "omlx",
            "adapter": "omlx-v1",
        }

    def _status(self, base_url: str, api_key: str | None) -> dict[str, Any]:
        status = self._get(base_url, "/api/status", api_key)
        active = status.get("active_requests")
        waiting = status.get("waiting_requests")
        if not isinstance(active, int) or isinstance(active, bool) or active < 0:
            raise RuntimeError("oMLX active request count is unavailable")
        if not isinstance(waiting, int) or isinstance(waiting, bool) or waiting < 0:
            raise RuntimeError("oMLX waiting request count is unavailable")
        return status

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
        if required_slots != 1:
            raise RuntimeError("oMLX C1 only is supported in this implementation")
        try:
            status = self._status(base_url, api_key)
        except (HTTPError, URLError, OSError, TimeoutError, ValueError, RuntimeError, json.JSONDecodeError) as error:
            if fail_closed:
                raise RuntimeError(f"could not inspect oMLX capacity: {error}") from error
            return
        active = int(status["active_requests"])
        waiting = int(status["waiting_requests"])
        if waiting > 0 or active > allowed_busy_slots:
            raise RuntimeError(
                f"oMLX has foreign active or waiting work: active={active}, waiting={waiting}"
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
                status = self._status(base_url, api_key)
                busy = int(status["active_requests"]) + int(status["waiting_requests"])
                last_error = None
            except (HTTPError, URLError, OSError, TimeoutError, ValueError, RuntimeError, json.JSONDecodeError) as error:
                last_error = error
                busy = allowed_busy_slots + 1
            elapsed = monotonic() - started
            if busy <= allowed_busy_slots:
                return elapsed
            if elapsed >= timeout_seconds:
                detail = f"; last oMLX status error: {last_error}" if last_error else ""
                raise RuntimeError(
                    f"oMLX request did not drain after {timeout_seconds:g} seconds{detail}"
                )
            sleep(poll_interval)

    def normalize_metrics(
        self,
        payload: dict[str, Any],
        *,
        wall_seconds: float | None = None,
        ttft_seconds: float | None = None,
    ) -> dict[str, int | float | None]:
        usage = payload.get("usage") or {}
        details = usage.get("prompt_tokens_details") or {}
        input_tokens = self._number(usage.get("prompt_tokens"))
        generated = self._number(usage.get("completion_tokens"))
        cached = self._number(details.get("cached_tokens"))
        new = None
        if input_tokens is not None and cached is not None:
            new = max(0, input_tokens - cached)
        metrics: dict[str, int | float | None] = {
            "input_tokens": input_tokens,
            "cached_tokens": cached,
            "new_tokens": new,
            "generated_tokens": generated,
            "prefill_tokens_per_second": self._number(usage.get("prompt_tokens_per_second")),
            "generation_tokens_per_second": self._number(usage.get("generation_tokens_per_second")),
            "wall_seconds": wall_seconds,
            "time_to_first_token_seconds": ttft_seconds,
            "server_time_to_first_token_seconds": self._number(usage.get("time_to_first_token")),
            "server_visible_time_to_first_token_seconds": self._number(usage.get("time_to_first_visible_token")),
            "server_prompt_seconds": self._number(usage.get("prompt_eval_duration")),
            "server_generation_seconds": self._number(usage.get("generation_duration")),
        }
        return metrics

    def aggregate_payloads(self, payloads: list[dict[str, Any]]) -> dict[str, Any]:
        aggregate: dict[str, Any] = {}
        usages = [payload.get("usage") or {} for payload in payloads]
        prompt = sum(
            value for item in usages
            if isinstance((value := self._number(item.get("prompt_tokens"))), (int, float))
        )
        completion = sum(
            value for item in usages
            if isinstance((value := self._number(item.get("completion_tokens"))), (int, float))
        )
        cached_values = []
        for item in usages:
            details = item.get("prompt_tokens_details") or {}
            value = self._number(details.get("cached_tokens"))
            if value is not None:
                cached_values.append(value)
        prompt_complete = bool(usages) and all(
            self._number(item.get("prompt_tokens")) is not None for item in usages
        )
        completion_complete = bool(usages) and all(
            self._number(item.get("completion_tokens")) is not None for item in usages
        )
        usage: dict[str, Any] = {}
        if prompt_complete:
            usage["prompt_tokens"] = prompt
        if completion_complete:
            usage["completion_tokens"] = completion
        if len(cached_values) == len(usages):
            usage["prompt_tokens_details"] = {"cached_tokens": sum(cached_values)}

        summed_fields = (
            "prompt_eval_duration",
            "generation_duration",
        )
        for field in summed_fields:
            values = [self._number(item.get(field)) for item in usages]
            if values and all(value is not None for value in values):
                usage[field] = sum(float(value) for value in values if value is not None)
        prompt_seconds = usage.get("prompt_eval_duration")
        new_tokens = (
            prompt - sum(cached_values)
            if prompt_complete and len(cached_values) == len(usages)
            else None
        )
        if (
            isinstance(prompt_seconds, (int, float))
            and prompt_seconds > 0
            and isinstance(new_tokens, (int, float))
            and new_tokens > 0
        ):
            usage["prompt_tokens_per_second"] = new_tokens / prompt_seconds
        generation_seconds = usage.get("generation_duration")
        if (
            isinstance(generation_seconds, (int, float))
            and generation_seconds > 0
            and completion_complete
            and completion > 0
        ):
            usage["generation_tokens_per_second"] = completion / generation_seconds
        if usage:
            aggregate["usage"] = usage
        return aggregate


class HostedAdapter(LlamaCppAdapter):
    """A provider endpoint: no health, props or slot routes, and counters come from usage alone."""

    engine = "hosted"

    def __init__(self, *, api: str, route: str | None) -> None:
        super().__init__()
        self._api = api
        self._route = route

    def server_metadata(
        self,
        base_url: str,
        context_window: int | None,
        model: str | None = None,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        if context_window is None:
            raise ValueError("a hosted endpoint needs an explicit context window")
        return {"n_ctx": context_window, "engine": self.engine, "api": self._api, "route": self._route}

    def ensure_capacity(self, *args: Any, **kwargs: Any) -> None:
        """The provider manages its own capacity."""

    def wait_for_capacity(self, *args: Any, **kwargs: Any) -> float:
        return 0.0

    def normalize_metrics(
        self,
        payload: dict[str, Any],
        *,
        wall_seconds: float | None = None,
        ttft_seconds: float | None = None,
    ) -> dict[str, int | float | None]:
        usage = payload.get("usage") or {}
        metrics = super().normalize_metrics({"usage": usage}, wall_seconds=wall_seconds, ttft_seconds=ttft_seconds)
        total = metrics["input_tokens"]
        cached = self._number(usage.get("prompt_tokens_details") or {}, "cached_tokens")
        metrics["cached_tokens"] = cached
        metrics["new_tokens"] = total - cached if total is not None and cached is not None else None
        metrics["reasoning_tokens"] = self._number(usage.get("completion_tokens_details") or {}, "reasoning_tokens")
        return metrics

    def aggregate_payloads(self, payloads: list[dict[str, Any]]) -> dict[str, Any]:
        rows = [self.normalize_metrics(payload) for payload in payloads]

        def total(name: str) -> int | float | None:
            values = [row[name] for row in rows]
            return None if not values or any(value is None for value in values) else sum(values)

        return {"usage": {
            "prompt_tokens": total("input_tokens"),
            "completion_tokens": total("generated_tokens"),
            "prompt_tokens_details": {"cached_tokens": total("cached_tokens")},
            "completion_tokens_details": {"reasoning_tokens": total("reasoning_tokens")},
        }}


def llama_adapter(*, get_json: Callable[..., Any] = http_get_json) -> LlamaCppAdapter:
    """Build the default llama adapter without endpoint inference."""
    return LlamaCppAdapter(get_json=get_json)


def serving_adapter(
    name: str | None = None,
    *,
    get_json: Callable[..., Any] = http_get_json,
    model: str | None = None,
    version: str | None = None,
    capacity: int | None = None,
) -> ServingAdapter:
    """Select an explicit serving adapter from caller input or process environment."""
    selected = name or os.environ.get("LOCALGAUGE_SERVING_ADAPTER", "llama-v1")
    if selected in {"llama-v1", "llama.cpp"}:
        return LlamaCppAdapter(get_json=get_json)
    if selected in {"omlx-v1", "omlx"}:
        expected_model = model or os.environ.get("LOCALGAUGE_SERVING_MODEL")
        expected_version = version or os.environ.get("LOCALGAUGE_SERVING_VERSION")
        expected_capacity = capacity or int(os.environ.get("LOCALGAUGE_SERVING_CAPACITY", "1"))
        if not expected_model or not expected_version:
            raise RuntimeError("oMLX adapter requires an expected model and version")
        return OmlxAdapter(
            get_json=get_json,
            expected_model=expected_model,
            expected_version=expected_version,
            expected_capacity=expected_capacity,
        )
    raise RuntimeError(f"unknown serving adapter: {selected}")
