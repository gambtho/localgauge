"""Read the facts a record needs from a streamed model reply of any length."""

from __future__ import annotations

import json
from typing import Any

# Far above a full 32,768-token reply, which Responses repeats whole in its last event.
MAX_EVENT_BYTES = 16 * 1024**2
_RESPONSES_END = {"response.completed", "response.incomplete", "response.failed"}


class ReplyObserver:
    """Follow one reply's SSE events and keep its model id, finish reason, usage and error, not its text."""

    def __init__(self, api: str) -> None:
        self._responses = api == "openai-responses"
        self._pending = b""
        self._data: list[bytes] = []
        self._too_large = False
        self._ended = False
        self._seen: dict[str, Any] = {"model": None, "finish_reason": None, "usage": None, "timings": None, "error": None}

    def feed(self, chunk: bytes) -> None:
        if self._too_large:
            return
        *lines, self._pending = (self._pending + chunk).split(b"\n")
        for line in lines:
            line = line.rstrip(b"\r")
            if line.startswith(b"data:"):
                self._data.append(line[5:].strip())
            elif not line and self._data:
                data, self._data = b"\n".join(self._data), []
                try:
                    event = json.loads(data)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    (self._responses_event if self._responses else self._chat_event)(event)
        if len(self._pending) + sum(map(len, self._data)) > MAX_EVENT_BYTES:
            self._too_large = True
            self._pending, self._data = b"", []

    def result(self) -> dict[str, Any]:
        seen = dict(self._seen)
        if self._too_large:
            seen["error"] = "the reply held an event too large to read"
        elif not self._ended and seen["error"] is None:
            seen["error"] = "the stream ended without a final event"
        return seen

    def _chat_event(self, event: dict[str, Any]) -> None:
        for field in ("model", "usage", "timings", "error"):
            if event.get(field):
                self._seen[field] = event[field]
        for choice in event.get("choices") or []:
            if isinstance(choice, dict) and choice.get("finish_reason"):
                self._seen["finish_reason"] = choice["finish_reason"]
                self._ended = True

    def _responses_event(self, event: dict[str, Any]) -> None:
        if event.get("type") == "error":
            self._seen["error"] = event.get("error") or event.get("message") or "the provider reported an error"
            return
        response = event.get("response")
        if not isinstance(response, dict):
            return
        self._seen["model"] = response.get("model") or self._seen["model"]
        if event.get("type") not in _RESPONSES_END:
            return
        self._ended = True
        reason = (response.get("incomplete_details") or {}).get("reason")
        self._seen["finish_reason"] = reason or event["type"].removeprefix("response.")
        self._seen["usage"] = _chat_usage(response.get("usage"))
        if event["type"] == "response.failed":
            self._seen["error"] = response.get("error") or "the provider reported a failed response"


def _chat_usage(usage: Any) -> dict[str, Any] | None:
    """Give Responses usage the Chat Completions field names, so one adapter reads both."""
    if not isinstance(usage, dict):
        return None
    return {
        "prompt_tokens": usage.get("input_tokens"),
        "completion_tokens": usage.get("output_tokens"),
        "prompt_tokens_details": usage.get("input_tokens_details"),
        "completion_tokens_details": usage.get("output_tokens_details"),
    }
