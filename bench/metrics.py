"""Parse and summarize metrics emitted by llama.cpp-compatible servers."""

import json
import math
import re
from collections import defaultdict
from collections.abc import Iterable
from statistics import median
from typing import Any, TextIO

from bench.serving import ServingAdapter, serving_adapter


def extract_metrics(
    payload: dict[str, Any],
    *,
    wall_seconds: float | None = None,
    ttft_seconds: float | None = None,
    adapter: ServingAdapter | None = None,
) -> dict[str, int | float | None]:
    """Shape a serving response through the selected backend adapter."""
    selected = adapter if adapter is not None else serving_adapter()
    return selected.normalize_metrics(
        payload,
        wall_seconds=wall_seconds,
        ttft_seconds=ttft_seconds,
    )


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
