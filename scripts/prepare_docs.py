#!/usr/bin/env python3
"""Stage the documentation site from canonical repository Markdown."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

GITHUB_REPOSITORY = "https://github.com/gambtho/localgauge"
LINK_PATTERN = re.compile(r"(!?\[[^\]]*\]\()([^)]+)(\))")
HTML_SOURCE_PATTERN = re.compile(r'((?:src|srcset)=")([^"]+)(")')
FENCED_CODE_PATTERN = re.compile(
    r"^[ \t]*(```+|~~~+).*?^\s*\1[ \t]*$", re.MULTILINE | re.DOTALL
)
INLINE_CODE_PATTERN = re.compile(r"(`+).*?\1", re.DOTALL)
HEADING_PATTERN = re.compile(r"^(#{1,6})\s+")


def _fence_marker(line: str) -> tuple[str, int] | None:
    match = re.match(r"^[ \t]*(`{3,}|~{3,})", line)
    if not match:
        return None
    marker = match.group(1)
    return marker[0], len(marker)


def _section_lines(markdown: str, heading: str) -> tuple[list[str], int, int]:
    lines = markdown.splitlines(keepends=True)
    heading_level = len(heading) - len(heading.lstrip("#"))
    fence: tuple[str, int] | None = None
    start: int | None = None

    for index, line in enumerate(lines):
        marker = _fence_marker(line)
        if fence is not None:
            if marker is not None and marker[0] == fence[0] and marker[1] >= fence[1]:
                fence = None
            continue
        if marker is not None:
            fence = marker
            continue
        if start is None and line.rstrip("\n") == heading:
            start = index
            continue
        if start is not None:
            match = HEADING_PATTERN.match(line)
            if match and len(match.group(1)) <= heading_level:
                return lines, start, index

    if start is None:
        raise ValueError(f"Missing required Markdown heading: {heading}")
    return lines, start, len(lines)


def _section(markdown: str, heading: str) -> str:
    """Return a Markdown section, ignoring heading-like code comments."""
    lines, start, end = _section_lines(markdown, heading)
    return "".join(lines[start:end]).rstrip() + "\n"


def _prefix(markdown: str, next_heading: str) -> str:
    lines, end, _ = _section_lines(markdown, next_heading)
    return "".join(lines[:end]).rstrip() + "\n"


def _promote_headings(markdown: str) -> str:
    """Promote a standalone H2 page and its subsections by one level."""
    promoted = []
    fence: tuple[str, int] | None = None
    for line in markdown.splitlines(keepends=True):
        marker = _fence_marker(line)
        if fence is not None:
            if marker is not None and marker[0] == fence[0] and marker[1] >= fence[1]:
                fence = None
            promoted.append(line)
            continue
        if marker is not None:
            fence = marker
            promoted.append(line)
            continue
        match = HEADING_PATTERN.match(line)
        if match and 2 <= len(match.group(1)) <= 6:
            promoted.append(line[1:])
        else:
            promoted.append(line)
    return "".join(promoted)


def _staged_target(target: Path, root: Path, fragment: str = "") -> Path | None:
    try:
        relative = target.relative_to(root)
    except ValueError:
        return None

    if relative == Path("README.md"):
        if fragment == "getting-started" or re.fullmatch(r"[1-35]-.*", fragment):
            return Path("getting-started.md")
        if fragment == "4-delegate-one-bounded-task":
            return Path("delegation.md")
        if fragment:
            return None
        return Path("index.md")
    if relative == Path("CONTRIBUTING.md"):
        return Path("contributing.md")
    if relative == Path("results/README.md"):
        return Path("result-files.md")
    if relative.parts and relative.parts[0] == "docs" and len(relative.parts) > 1:
        return Path(*relative.parts[1:])
    return None


def _rewrite_target(raw: str, source: Path, staged: Path, root: Path) -> str:
    raw = raw.strip()
    if raw.startswith("<") and ">" in raw:
        raw = raw[1:raw.index(">")]
    if not raw or raw.startswith("#"):
        return raw

    path_text, separator, title = raw.partition(" ")
    parsed = urlsplit(path_text)
    if parsed.scheme or parsed.netloc:
        return raw

    local_path = unquote(parsed.path)
    resolved = (
        root / local_path.lstrip("/")
        if local_path.startswith("/")
        else source.parent / local_path
    ).resolve()
    try:
        repo_path = resolved.relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError(f"link escapes repository root: {path_text}") from exc
    if not resolved.exists():
        raise ValueError(f"missing local link target: {source}: {path_text}")

    target = _staged_target(resolved, root, parsed.fragment)
    if target is not None:
        relative = Path(os.path.relpath(target, start=staged.parent))
        result = relative.as_posix()
    else:
        kind = "tree" if resolved.is_dir() else "blob"
        result = f"{GITHUB_REPOSITORY}/{kind}/main/{quote(repo_path)}"

    if parsed.query:
        result += f"?{parsed.query}"
    if parsed.fragment:
        result += f"#{parsed.fragment}"
    if separator:
        result += f" {title}"
    return result


def _rewrite_plain_markdown(markdown: str, source: Path, staged: Path, root: Path) -> str:
    def markdown_replacement(match: re.Match[str]) -> str:
        return f"{match.group(1)}{_rewrite_target(match.group(2), source, staged, root)}{match.group(3)}"

    def html_replacement(match: re.Match[str]) -> str:
        values = match.group(2).split(", ")
        rewritten = []
        for value in values:
            path, separator, descriptor = value.partition(" ")
            path = _rewrite_target(path, source, staged, root)
            rewritten.append(f"{path}{separator}{descriptor}")
        return f"{match.group(1)}{', '.join(rewritten)}{match.group(3)}"

    return HTML_SOURCE_PATTERN.sub(html_replacement, LINK_PATTERN.sub(markdown_replacement, markdown))


def _rewrite_inline_ranges(markdown: str, source: Path, staged: Path, root: Path) -> str:
    output = []
    position = 0
    for match in INLINE_CODE_PATTERN.finditer(markdown):
        output.append(_rewrite_plain_markdown(markdown[position:match.start()], source, staged, root))
        output.append(match.group(0))
        position = match.end()
    output.append(_rewrite_plain_markdown(markdown[position:], source, staged, root))
    return "".join(output)


def _rewrite_links(markdown: str, source: Path, staged: Path, root: Path) -> str:
    """Rewrite rendered links while preserving fenced and inline code."""
    output = []
    position = 0
    for match in FENCED_CODE_PATTERN.finditer(markdown):
        output.append(_rewrite_inline_ranges(markdown[position:match.start()], source, staged, root))
        output.append(match.group(0))
        position = match.end()
    output.append(_rewrite_inline_ranges(markdown[position:], source, staged, root))
    return "".join(output)


def _write_staged(path: Path, markdown: str, source: Path, root: Path, output: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_rewrite_links(markdown, source, path.relative_to(output), root))


def _stage_into(root: Path, output: Path) -> None:
    docs = root / "docs"
    readme_source = root / "README.md"
    contributing_source = root / "CONTRIBUTING.md"
    results_source = root / "results" / "README.md"
    readme = readme_source.read_text()
    contributing = contributing_source.read_text()
    results = results_source.read_text()
    quantization = (docs / "quantization-comparison.md").read_text()
    frontier = (docs / "frontier-comparison.md").read_text()
    hybrid = (docs / "hybrid-workflows.md").read_text()

    home = _prefix(readme, "## How Localgauge differs")
    getting_started = _promote_headings(_section(readme, "## Getting started"))
    delegation_source = _section(readme, "### 4. Delegate one bounded task")
    delegation = "# Delegation\n\n" + delegation_source.split("\n", 1)[1]

    shutil.copytree(docs, output, dirs_exist_ok=True)
    for source in docs.rglob("*.md"):
        staged = output / source.relative_to(docs)
        staged.write_text(_rewrite_links(source.read_text(), source, staged.relative_to(output), root))

    _write_staged(output / "index.md", home, readme_source, root, output)
    _write_staged(output / "getting-started.md", getting_started, readme_source, root, output)
    _write_staged(output / "delegation.md", delegation, readme_source, root, output)
    _write_staged(output / "result-files.md", results, results_source, root, output)
    _write_staged(output / "contributing.md", contributing, contributing_source, root, output)

    methodology_target = Path("methodology.md")
    methodology_parts = [
        "# Methodology",
        "Localgauge keeps the distinction between evidence and interpretation visible. The measurements, samples, and security boundaries below are generated from the repository's current source documents.",
        _rewrite_links(_section(readme, "## Status"), readme_source, methodology_target, root),
        "## Sample sizes and intervals\n\nThe pass denominator and task selection travel with each result. A confidence interval is shown only when it is measured; where the repository has a single attempt or an unequal sample, the result remains an observation rather than a ranking.",
        _rewrite_links(_section(quantization, "## Recommendation limits"), docs / "quantization-comparison.md", methodology_target, root),
        _rewrite_links(_section(frontier, "## Measured vs inferred"), docs / "frontier-comparison.md", methodology_target, root),
        _rewrite_links(_section(frontier, "## Credential and network design"), docs / "frontier-comparison.md", methodology_target, root),
        _rewrite_links(_section(hybrid, "## Limits and request accounting"), docs / "hybrid-workflows.md", methodology_target, root),
    ]
    (output / "methodology.md").write_text("\n\n".join(part.strip() for part in methodology_parts) + "\n")


def prepare_docs(root: Path, output: Path) -> Path:
    """Atomically stage MkDocs sources inside the repository's ignored scratch area."""
    root = root.resolve()
    output = output.resolve()
    scratch = (root / "scratch").resolve()
    if output == scratch or not output.is_relative_to(scratch):
        raise ValueError(f"output must be below the ignored scratch directory: {output}")

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{output.name}-", dir=output.parent))
    backup = output.parent / f".{output.name}-previous"
    try:
        _stage_into(root, temporary)
        if backup.exists():
            shutil.rmtree(backup)
        if output.exists():
            output.rename(backup)
        try:
            temporary.rename(output)
        except BaseException:
            if backup.exists() and not output.exists():
                backup.rename(output)
            raise
        if backup.exists():
            shutil.rmtree(backup)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    root = args.root.resolve()
    output = args.output or root / "scratch" / "mkdocs-docs"
    prepare_docs(root, output)
    print(f"staged documentation in {output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
