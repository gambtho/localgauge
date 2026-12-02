#!/usr/bin/env python3
"""Check local Markdown links without making network requests."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

LINK_PATTERN = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
FENCED_CODE_PATTERN = re.compile(r"^[ \t]*(```+|~~~+).*?^\s*\1[ \t]*$", re.MULTILINE | re.DOTALL)
INLINE_CODE_PATTERN = re.compile(r"(`+).*?\1", re.DOTALL)


def _rendered_markdown(markdown: str) -> str:
    """Remove code that Markdown renders literally before scanning links."""
    without_fences = FENCED_CODE_PATTERN.sub("", markdown)
    return INLINE_CODE_PATTERN.sub("", without_fences)


def local_targets(markdown: str) -> list[str]:
    """Extract local path targets from inline rendered Markdown links."""
    targets = []
    for raw in LINK_PATTERN.findall(_rendered_markdown(markdown)):
        target = raw.strip()
        if target.startswith("<") and ">" in target:
            target = target[1:target.index(">")]
        else:
            target = target.split(maxsplit=1)[0]
        parsed = urlsplit(target)
        if parsed.scheme or parsed.netloc or not parsed.path or target.startswith("#"):
            continue
        targets.append(unquote(parsed.path))
    return targets


def check_links(paths: list[Path], *, root: Path | None = None) -> list[str]:
    """Return missing local targets for the supplied Markdown files."""
    problems = []
    repository_root = root.resolve() if root is not None else Path(__file__).resolve().parents[1]
    for path in paths:
        for target in local_targets(path.read_text(errors="replace")):
            destination = (
                repository_root / target.lstrip("/")
                if target.startswith("/")
                else path.parent / target
            ).resolve()
            if not destination.exists():
                problems.append(f"{path}: missing {target}")
    return problems


def markdown_paths() -> list[Path]:
    root = Path(__file__).resolve().parents[1]
    paths = [root / "README.md", *(root / "docs").glob("**/*.md"), root / "results" / "README.md"]
    return sorted(path for path in paths if path.is_file())


def main() -> int:
    problems = check_links(markdown_paths())
    if problems:
        for problem in problems:
            print(problem)
        return 1
    print(f"checked {len(markdown_paths())} Markdown files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
