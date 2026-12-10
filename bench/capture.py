"""Read response records produced by the Pi fetch preload."""

import io
import json
from typing import Any, TextIO

from bench.metrics import final_server_payload, parse_sse_events
from bench.serving import ServingAdapter, serving_adapter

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


def parse_capture(
    stream: TextIO,
    *,
    adapter: ServingAdapter | None = None,
) -> dict[str, Any]:
    """Aggregate every successful server request through its serving adapter."""
    records = [json.loads(line) for line in stream if line.strip()]
    attempts = [_server_request(record) for record in records]
    successful = [request for request in attempts if "payload" in request]
    if not successful:
        raise ValueError("capture has no successful server response")
    payloads = [request["payload"] for request in successful]
    selected = adapter if adapter is not None else serving_adapter()
    walls = [request["wall_seconds"] for request in attempts if request["wall_seconds"] is not None]
    first_usage = payloads[0].get("usage") or {}
    return {
        "payload": selected.aggregate_payloads(payloads),
        "wall_seconds": sum(walls) if walls else None,
        "ttft_seconds": successful[0]["ttft_seconds"],
        "request_count": len(attempts),
        "failed_request_count": len(attempts) - len(successful),
        "initial_input_tokens": first_usage.get("prompt_tokens"),
        "server_requests": attempts,
    }
