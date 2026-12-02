"""Make persisted result data portable across local machines."""

from __future__ import annotations

import re
from typing import Any

_HOME_PATH = re.compile(
    r"(?:"
    r"(?i:[A-Za-z]:[\\/]+Users[\\/]+[^\\/\r\n\"']+)"
    r"|(?<![A-Za-z0-9_.-])/(?:var|export)/" r"home/[^/\r\n\"']+"
    r"|(?<![A-Za-z0-9_.-])/(?:home|Users)/[^/\r\n\"']+"
    r"|(?i:(?<![A-Za-z0-9_.-])/(?:mnt/[A-Za-z]|cygdrive/[A-Za-z]|[A-Za-z])/"
    r"Users/[^/\r\n\"']+)"
    r"|(?<![A-Za-z0-9_.-])/root(?=/|[\s\"']|$)"
    r")"
)


_DIRECTORY_MARKERS = {
    "cache_dir": "<cache>",
    "cache_root": "<cache>",
    "module_cache": "<cache>",
    "module_cache_dir": "<cache>",
    "scratch_dir": "<scratch>",
    "scratch_root": "<scratch>",
    "state_dir": "<scratch>",
    "verification_state_dir": "<scratch>",
}


def _directory_marker(key: str) -> str | None:
    """Return a neutral marker for fields whose path layout is not evidence."""
    return _DIRECTORY_MARKERS.get(re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_"))


def normalize_home_paths(value: Any) -> Any:
    """Recursively hide local directory layouts and normalize home prefixes."""
    if isinstance(value, str):
        return _HOME_PATH.sub("<home>", value)
    if isinstance(value, list):
        return [normalize_home_paths(item) for item in value]
    if isinstance(value, tuple):
        return tuple(normalize_home_paths(item) for item in value)
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            normalized_key = normalize_home_paths(key)
            if normalized_key in result:
                raise ValueError("home-path normalization produced duplicate keys")
            marker = _directory_marker(str(key)) if isinstance(key, str) else None
            result[normalized_key] = (
                marker
                if marker is not None and isinstance(item, str)
                else normalize_home_paths(item)
            )
        return result
    return value
