"""Read response records produced by the Pi fetch preload."""

import io
import json
from typing import Any, TextIO

from bench.metrics import extract_metrics, final_server_payload, parse_sse_events

_ERROR_LIMIT = 4096


def _seconds(milliseconds: Any) -> float | None:
    if not isinstance(milliseconds, (int, float)) or isinstance(milliseconds, bool):
        return None
    return milliseconds / 1000


def _response_error(response_text: Any) -> Any | None:
    if not isinstance(response_text, str):
        return None
    try:
        payload = json.loads(response_text)
    except (json.JSONDecodeError, TypeError):
        events = parse_sse_events(io.StringIO(response_text))
        for event in events:
            if "error" in event:
                return event["error"]
        return None
    return payload.get("error") if isinstance(payload, dict) else None


def _bounded_error(error: Any) -> Any:
    if isinstance(error, str):
        return error[:_ERROR_LIMIT]
    text = json.dumps(error, sort_keys=True)
    if len(text) <= _ERROR_LIMIT:
        return error
    return text[:_ERROR_LIMIT]


def _server_request(record: dict[str, Any]) -> dict[str, Any]:
    status = record.get("response_status")
    response_text = record.get("response_text", "")
    request = {
        "started_at": record.get("started_at"),
        "response_status": status,
        "wall_seconds": _seconds(record.get("wall_milliseconds")),
        "ttft_seconds": _seconds(record.get("time_to_first_token_milliseconds")),
    }
    try:
        response_error = _response_error(response_text)
        if record.get("error"):
            request["error"] = _bounded_error(record["error"])
        elif response_error is not None:
            request["error"] = _bounded_error(response_error)
        elif isinstance(status, (int, float)) and status < 400:
            request["payload"] = final_server_payload(parse_sse_events(io.StringIO(response_text)))
        elif response_text:
            request["error"] = _bounded_error(response_text)
    except (json.JSONDecodeError, TypeError, ValueError) as error:
        request["error"] = _bounded_error(str(error))
    return request


def _sum_field(values: list[dict[str, Any]], section: str, field: str) -> int | float | None:
    present: list[int | float] = []
    for value in values:
        item = (value.get(section) or {}).get(field)
        if not isinstance(item, (int, float)) or isinstance(item, bool):
            return None
        present.append(item)
    return sum(present) if present else None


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


def _aggregate_payloads(payloads: list[dict[str, Any]]) -> dict[str, Any]:
    aggregate: dict[str, Any] = {}
    usage: dict[str, Any] = {}
    for field in ("prompt_tokens", "completion_tokens"):
        values: list[int | float] = []
        for payload in payloads:
            metrics = extract_metrics(payload)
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
        value = _sum_field(payloads, "timings", field)
        if value is not None:
            timings[field] = value
    prompt_rate = _aggregate_rate(
        payloads,
        count_field="prompt_n",
        milliseconds_field="prompt_ms",
        rate_field="prompt_per_second",
    )
    generation_rate = _aggregate_rate(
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


def parse_capture(stream: TextIO) -> dict[str, Any]:
    """Aggregate every successful server request from a Pi run."""
    records = [json.loads(line) for line in stream if line.strip()]
    attempts = [_server_request(record) for record in records]
    successful = [request for request in attempts if "payload" in request]
    if not successful:
        raise ValueError("capture has no successful server response")
    payloads = [request["payload"] for request in successful]
    walls = [request["wall_seconds"] for request in attempts if request["wall_seconds"] is not None]
    first_usage = payloads[0].get("usage") or {}
    return {
        "payload": _aggregate_payloads(payloads),
        "wall_seconds": sum(walls) if walls else None,
        "ttft_seconds": successful[0]["ttft_seconds"],
        "request_count": len(attempts),
        "failed_request_count": len(attempts) - len(successful),
        "initial_input_tokens": first_usage.get("prompt_tokens"),
        "server_requests": attempts,
    }
