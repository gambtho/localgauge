"""Shared text privacy checks and the hosted executor's request guard."""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any


class PrivacyStage(StrEnum):
    REQUEST = "request"
    STREAM_EVENT = "stream_event"
    WORKER_SUMMARY = "worker_summary"
    DIFF = "diff"
    DELEGATION = "delegation"
    VERIFIER_OUTPUT = "verifier_output"
    SAVED_RECORD = "saved_record"


class PrivacyRule(StrEnum):
    PRIVATE_BINDING = "private_binding"
    PRIVATE_MODEL_NAME = "aliased_id"
    NON_TEXT_CONTEXT = "non_text_context"
    BINARY_DIFF = "binary_diff"
    PROVIDER_REFUSAL = "provider_refusal"
    SCAN_FAILED = "scan_failed"


PRIVACY_PREFIX = "hosted privacy refusal "
_MESSAGES = {
    PrivacyRule.PRIVATE_BINDING: "private binding data refused",
    PrivacyRule.BINARY_DIFF: "binary diff refused for hosted privacy review",
    PrivacyRule.NON_TEXT_CONTEXT: "non-text hosted context refused",
}


class PrivacyRefusal(ValueError):
    """Refusal metadata contains no evidence text or denylist entries."""

    def __init__(self, stage: PrivacyStage, rule: PrivacyRule | int, *, preflight: bool = False):
        self.stage = PrivacyStage(stage)
        self.rule = rule if type(rule) is int and rule > 0 else PrivacyRule(rule)
        message = ("hosted result metadata failed privacy preflight" if preflight else
                   _MESSAGES.get(self.rule, "outbound context failed privacy scan"))
        super().__init__(f"{message}; {self.diagnostic}")

    @property
    def diagnostic(self) -> str:
        rule = f"denylist:{self.rule}" if type(self.rule) is int else self.rule
        return f"{PRIVACY_PREFIX}{self.stage} {rule}"

    @property
    def codes(self) -> dict[str, str | int]:
        return {"stage": self.stage.value, "rule": int(self.rule) if type(self.rule) is int else self.rule.value}


def parse_refusal(line: str, stage: PrivacyStage) -> PrivacyRefusal | None:
    prefix = f"{PRIVACY_PREFIX}{stage} "
    if not line.startswith(prefix) or len(line) > 96:
        return None
    rule = line[len(prefix):]
    if match := re.fullmatch(r"denylist:([1-9][0-9]{0,15})", rule):
        return PrivacyRefusal(stage, int(match[1]))
    try:
        return PrivacyRefusal(stage, PrivacyRule(rule))
    except ValueError:
        return None


def _normalized_terms(path: Path | None, stage: PrivacyStage) -> tuple[tuple[int, str], ...]:
    if path is None:
        return ()
    try:
        return tuple((number, unicodedata.normalize("NFKC", line.strip().lower()).casefold())
                     for number, line in enumerate(path.read_text().splitlines(), 1)
                     if line.strip() and not line.strip().startswith("#"))
    except (OSError, ValueError):
        raise PrivacyRefusal(stage, PrivacyRule.SCAN_FAILED) from None


def _privacy_check(text: str, denylist_path: Path | None) -> None:
    stage = PrivacyStage.REQUEST
    _scan_text(text, _normalized_terms(denylist_path, stage), stage)


def _scan_text(text: str, terms: tuple[tuple[PrivacyRule | int, str], ...], stage: PrivacyStage) -> None:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    for rule, term in terms:
        if term in normalized:
            raise PrivacyRefusal(stage, rule)


def scan_document(
    value: Any, denylist_path: Path | None, *, stage: PrivacyStage = PrivacyStage.REQUEST,
    text_only: bool = False, private_markers: tuple[str, ...] = (), private_terms: tuple[str, ...] = (),
    scan_keys: bool = True, fields: Mapping[str, PrivacyStage] | None = None,
) -> None:
    terms = _normalized_terms(denylist_path, stage) + tuple(
        (PrivacyRule.PRIVATE_MODEL_NAME, unicodedata.normalize("NFKC", term).casefold()) for term in private_terms)

    def walk(item: Any, at: PrivacyStage, top_level: bool = False) -> None:
        if isinstance(item, str):
            _scan_text(item, terms, at)
            if any(marker in item for marker in private_markers):
                raise PrivacyRefusal(at, PrivacyRule.PRIVATE_BINDING)
        elif isinstance(item, Mapping):
            if text_only and item.get("type") in ("input_image", "input_file"):
                raise PrivacyRefusal(at, PrivacyRule.NON_TEXT_CONTEXT)
            for key, child in item.items():
                child_stage = fields.get(key, at) if top_level and fields else at
                if scan_keys:
                    walk(key, child_stage)
                walk(child, child_stage)
        elif isinstance(item, (tuple, list)):
            for child in item:
                walk(child, at)

    walk(value, stage, top_level=True)


def main() -> int:
    # Called by the in-process fetch hook. Never echo the request or the denylist.
    try:
        arguments = sys.argv[1:]
        scoped = bool(arguments and arguments[0] == "--scoped")
        if scoped:
            arguments = arguments[1:]
        denylist = Path(arguments[0]) if arguments else None
        document = json.load(sys.stdin)
        scan_document(document, denylist, text_only=True)
        if scoped:
            # The transport has already validated the required wire model. Scan
            # everything else for aliased model names before sending it.
            payload = {key: value for key, value in document["payload"].items() if key != "model"}
            scan_document(payload, None, private_terms=tuple(document["private_model_names"]))
    except PrivacyRefusal as error:
        print(error.diagnostic, file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, RecursionError, KeyError, AttributeError):
        print(PrivacyRefusal(PrivacyStage.REQUEST, PrivacyRule.SCAN_FAILED).diagnostic, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
