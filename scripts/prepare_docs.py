#!/usr/bin/env python3
"""Stage the documentation site from canonical repository Markdown."""

from __future__ import annotations

import argparse
import os
import re
import shutil
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

GITHUB_BLOB = "https://github.com/gambtho/localgauge/blob/main/"
LINK_PATTERN = re.compile(r"(!?\[[^\]]*\]\()([^)]+)(\))")
HTML_SOURCE_PATTERN = re.compile(r'((?:src|srcset)=")([^"]+)(")')


def _section(markdown: str, heading: str) -> str:
    """Return a Markdown section, including its heading, until the next peer."""
    lines = markdown.splitlines(keepends=True)
    heading_level = len(heading) - len(heading.lstrip("#"))
    try:
        start = lines.index(f"{heading}\n")
    except ValueError:
        try:
            start = lines.index(heading)
        except ValueError as exc:
            raise ValueError(f"Missing required Markdown heading: {heading}") from exc

    end = len(lines)
    for index in range(start + 1, len(lines)):
        match = re.match(r"^(#{1,6})\s+", lines[index])
        if match and len(match.group(1)) <= heading_level:
            end = index
            break
    return "".join(lines[start:end]).rstrip() + "\n"


def _prefix(markdown: str, next_heading: str) -> str:
    lines = markdown.splitlines(keepends=True)
    try:
        end = lines.index(f"{next_heading}\n")
    except ValueError:
        try:
            end = lines.index(next_heading)
        except ValueError as exc:
            raise ValueError(f"Missing required Markdown heading: {next_heading}") from exc
    return "".join(lines[:end]).rstrip() + "\n"


def _staged_target(target: Path, root: Path) -> Path | None:
    try:
        relative = target.relative_to(root)
    except ValueError:
        return None

    if relative == Path("README.md"):
        return Path("index.md")
    if relative == Path("CONTRIBUTING.md"):
        return Path("contributing.md")
    if relative == Path("results/README.md"):
        return Path("result-files.md")
    if relative.parts and relative.parts[0] == "docs":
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
    resolved = (source.parent / local_path).resolve()
    target = _staged_target(resolved, root.resolve())
    if target is not None:
        relative = Path(os.path.relpath(target, start=staged.parent))
        result = relative.as_posix()
    else:
        try:
            repo_path = resolved.relative_to(root.resolve()).as_posix()
        except ValueError:
            return raw
        result = f"{GITHUB_BLOB}{quote(repo_path)}"

    if parsed.query:
        result += f"?{parsed.query}"
    if parsed.fragment:
        result += f"#{parsed.fragment}"
    if separator:
        result += f" {title}"
    return result


def _rewrite_links(markdown: str, source: Path, staged: Path, root: Path) -> str:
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


def _write_staged(path: Path, markdown: str, source: Path, root: Path, output: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_rewrite_links(markdown, source, path.relative_to(output), root))


def prepare_docs(root: Path, output: Path) -> Path:
    """Create a staged MkDocs source tree from the repository's canonical files."""
    root = root.resolve()
    output = output.resolve()
    docs = root / "docs"
    readme = (root / "README.md").read_text()
    contributing = (root / "CONTRIBUTING.md").read_text()
    results = (root / "results" / "README.md").read_text()

    protected_paths = [root, docs, root / "README.md", root / "CONTRIBUTING.md", root / "results" / "README.md"]
    if output.is_relative_to(docs) or any(
        output == path or path.is_relative_to(output) for path in protected_paths
    ):
        raise ValueError(f"output overlaps canonical documentation: {output}")

    if output.exists():
        shutil.rmtree(output)
    shutil.copytree(docs, output)

    for source in docs.rglob("*.md"):
        staged = output / source.relative_to(docs)
        staged.write_text(
            _rewrite_links(source.read_text(), source, staged.relative_to(output), root)
        )

    _write_staged(
        output / "index.md",
        _prefix(readme, "## How Localgauge differs"),
        root / "README.md",
        root,
        output,
    )
    _write_staged(
        output / "getting-started.md",
        _section(readme, "## Getting started"),
        root / "README.md",
        root,
        output,
    )
    delegation = "# Delegation\n\n" + _section(readme, "### 4. Delegate one bounded task").split("\n", 1)[1]
    _write_staged(output / "delegation.md", delegation, root / "README.md", root, output)
    _write_staged(
        output / "result-files.md",
        results,
        root / "results" / "README.md",
        root,
        output,
    )
    _write_staged(output / "contributing.md", contributing, root / "CONTRIBUTING.md", root, output)

    quantization = (docs / "quantization-comparison.md").read_text()
    frontier = (docs / "frontier-comparison.md").read_text()
    hybrid = (docs / "hybrid-workflows.md").read_text()
    methodology = "# Methodology\n\n" + "\n\n".join(
        [
            "Localgauge keeps the distinction between evidence and interpretation visible. The measurements, samples, and security boundaries below are generated from the repository's current source documents.",
            _section(readme, "## Status"),
            "## Sample sizes and intervals\n\nThe pass denominator and task selection travel with each result. A confidence interval is shown only when it is measured; where the repository has a single attempt or an unequal sample, the result remains an observation rather than a ranking.",
            _section(quantization, "## Recommendation limits"),
            _section(frontier, "## Measured vs inferred"),
            _section(frontier, "## Credential and network design"),
            _section(hybrid, "## Limits and request accounting"),
        ]
    )
    _write_staged(
        output / "methodology.md",
        methodology,
        root / "docs" / "methodology.md",
        root,
        output,
    )
    return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    root = args.root.resolve()
    output = args.output or root / "scratch" / "mkdocs-docs"
    prepare_docs(root, output)
    print(f"staged documentation in {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
