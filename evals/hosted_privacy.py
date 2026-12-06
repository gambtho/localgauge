"""Shared text privacy checks and the hosted executor's request guard."""

from __future__ import annotations

import json
import sys
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Any


class PrivacyRefusal(ValueError):
    """A fixed, non-sensitive reason for refusing evidence or context."""


def _denylist_terms(path: Path | None) -> tuple[str, ...]:
    if path is None:
        return ()
    return tuple(line.strip().lower() for line in path.read_text().splitlines()
                 if line.strip() and not line.strip().startswith("#"))


def _privacy_check(text: str, denylist_path: Path | None) -> None:
    _scan_text(text, _normalized_terms(denylist_path))


def _normalized_terms(path: Path | None) -> tuple[str, ...]:
    return tuple(unicodedata.normalize("NFKC", term).casefold() for term in _denylist_terms(path))


def _scan_text(text: str, terms: tuple[str, ...]) -> None:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    if any(term in normalized for term in terms):
        raise PrivacyRefusal("outbound context failed privacy scan")


def scan_document(
    value: Any, denylist_path: Path | None, *, text_only: bool = False, private_markers: tuple[str, ...] = (),
    private_terms: tuple[str, ...] = (), scan_keys: bool = True,
) -> None:
    terms = _normalized_terms(denylist_path) + tuple(unicodedata.normalize("NFKC", term).casefold() for term in private_terms)

    def walk(item: Any) -> None:
        if isinstance(item, str):
            _scan_text(item, terms)
            if any(marker in item for marker in private_markers):
                raise PrivacyRefusal("private binding data refused")
        elif isinstance(item, Mapping):
            if text_only and item.get("type") in ("input_image", "input_file"):
                raise PrivacyRefusal("non-text hosted context refused")
            for key, child in item.items():
                if scan_keys:
                    walk(key)
                walk(child)
        elif isinstance(item, (tuple, list)):
            for child in item:
                walk(child)

    walk(value)


if __name__ == "__main__":
    # Called by the in-process fetch hook. Never echo the request or the denylist.
    try:
        scan_document(json.load(sys.stdin), Path(sys.argv[1]) if sys.argv[1:] else None, text_only=True)
    except (OSError, ValueError, TypeError, RecursionError):
        raise SystemExit(1) from None
