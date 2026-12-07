"""Parse and summarize metrics emitted by llama.cpp-compatible servers."""

import json
import math
import re
from collections import defaultdict
from collections.abc import Iterable
from statistics import median
from typing import Any, TextIO


def _number(payload: dict[str, Any], key: str) -> int | float | None:
    value = payload.get(key)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    return value if math.isfinite(value) else None


def extract_metrics(
    payload: dict[str, Any],
    *,
    wall_seconds: float | None = None,
    ttft_seconds: float | None = None,
) -> dict[str, int | float | None]:
    """Shape one OpenAI-compatible response into stable benchmark fields."""
    usage = payload.get("usage") or {}
    timings = payload.get("timings") or {}

    input_tokens = _number(usage, "prompt_tokens")
    generated_tokens = _number(usage, "completion_tokens")
    cached_tokens = _number(timings, "cache_n")
    new_tokens = _number(timings, "prompt_n")
    estimated_ttft_seconds = None
    if ttft_seconds is None:
        prompt_ms = _number(timings, "prompt_ms")
        generated_token_ms = _number(timings, "predicted_per_token_ms")
        if prompt_ms is not None and generated_token_ms is not None:
            estimated_ttft_seconds = (prompt_ms + generated_token_ms) / 1000
    if new_tokens is None and input_tokens is not None and cached_tokens is not None:
        new_tokens = max(0, input_tokens - cached_tokens)

    server_generation_rate = _number(timings, "predicted_per_second")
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
        "generated_tokens": generated_tokens if generated_tokens is not None else _number(timings, "predicted_n"),
        "prefill_tokens_per_second": _number(timings, "prompt_per_second"),
        "generation_tokens_per_second": server_generation_rate,
        "wall_seconds": wall_seconds,
        "time_to_first_token_seconds": ttft_seconds,
    }
    if estimated_ttft_seconds is not None:
        metrics["estimated_time_to_first_token_seconds"] = estimated_ttft_seconds
    if estimated_generation_rate is not None:
        metrics["estimated_generation_tokens_per_second"] = estimated_generation_rate
    return metrics


def parse_sse_events(stream: TextIO) -> list[dict[str, Any]]:
    """Parse terminated SSE JSON frames; discard an unterminated final frame."""
    text = stream.read()
    events: list[dict[str, Any]] = []
    for frame in re.split(r"(?:\r\n\r\n|\n\n|\r\r)", text)[:-1]:
        data = "\n".join(
            line[5:].lstrip()
            for line in re.split(r"\r\n|\r|\n", frame)
            if line.startswith("data:")
        )
        if not data or data == "[DONE]":
            continue
        payload = json.loads(data)
        if isinstance(payload, dict):
            events.append(payload)
    return events


def sse_event_has_token(event: dict[str, Any]) -> bool:
    """Return whether an OpenAI stream event contains generated token text."""
    for choice in event.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta") or {}
        if isinstance(delta, dict) and (
            isinstance(delta.get("content"), str) and delta["content"] != ""
            or isinstance(delta.get("reasoning_content"), str) and delta["reasoning_content"] != ""
        ):
            return True
        if isinstance(choice.get("text"), str) and choice["text"] != "":
            return True
    return False


def final_server_payload(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Combine valid final usage/timing fields from a stream."""
    result: dict[str, Any] = {}
    for event in events:
        if isinstance(event.get("usage"), dict):
            for field in ("prompt_tokens", "completion_tokens"):
                value = event["usage"].get(field)
                if value is not None and (
                    not isinstance(value, (int, float))
                    or isinstance(value, bool)
                    or not math.isfinite(value)
                ):
                    raise ValueError(f"invalid reported {field}")
            result["usage"] = event["usage"]
        if isinstance(event.get("timings"), dict):
            for value in event["timings"].values():
                if isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isfinite(value):
                    raise ValueError("non-finite reported timing")
            result["timings"] = event["timings"]
    if not result:
        raise ValueError("stream did not contain usage or timings")
    return result


def summarize_runs(runs: Iterable[dict[str, Any]]) -> dict[str, dict[str, float | int]]:
    """Return per-configuration medians for numeric metrics from successful runs."""
    values: dict[str, dict[str, list[int | float]]] = defaultdict(lambda: defaultdict(list))
    for run in runs:
        if run.get("status") != "ok" or not isinstance(run.get("metrics"), dict):
            continue
        for name, value in run["metrics"].items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                values[run["configuration"]][name].append(value)

    return {
        configuration: {
            name: median(samples)
            for name, samples in sorted(metrics.items())
            if samples
        }
        for configuration, metrics in sorted(values.items())
    }
