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
SITE_URL = "https://localgauge.dev/"
LINK_PATTERN = re.compile(r"(!?\[[^\]]*\]\()([^)]+)(\))")
HTML_SOURCE_PATTERN = re.compile(r'((?:src|srcset)=")([^"]+)(")')
FENCED_CODE_PATTERN = re.compile(
    r"^[ \t]*(```+|~~~+).*?^\s*\1[ \t]*$", re.MULTILINE | re.DOTALL
)
INLINE_CODE_PATTERN = re.compile(r"(`+).*?\1", re.DOTALL)
HEADING_PATTERN = re.compile(r"^(#{1,6})\s+")
HOME_END_HEADING = "## How it measures"
HOME_FRAGMENTS = {
    "try-it",
    "headline-results-so-far",
    "status",
    "results-at-a-glance",
    "how-localgauge-differs",
}
# Top-level tabs with a single page: their left sidebar would list only themselves.
SINGLE_PAGE_TABS = {"index.md", "getting-started.md", "delegation.md", "contributing.md"}
# README headings that become a whole staged page; links drop the fragment.
PAGE_FRAGMENTS = {"delegate-one-bounded-task"}
GETTING_STARTED_FRAGMENTS = {
    "getting-started",
    "prerequisites",
    "where-results-go",
    "other-entry-points",
}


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


def _without_section(markdown: str, heading: str, replacement: str = "") -> str:
    """Remove one section, optionally leaving a short pointer in its place."""
    lines, start, end = _section_lines(markdown, heading)
    middle = [replacement.rstrip() + "\n\n"] if replacement else []
    return "".join(lines[:start] + middle + lines[end:])


def _collapse_section(markdown: str, heading: str) -> str:
    """Render a section as a collapsed admonition titled by its first sentence."""
    lines, start, end = _section_lines(markdown, heading)
    body = "".join(lines[start + 1 : end]).strip()
    first, _, rest = body.partition("\n\n")
    title = first.strip().replace('"', "'")
    if "\n" in title or not rest.strip():
        title, rest = heading.lstrip("# ").strip(), body
    indented = "".join(
        f"    {line}" if line.strip() else line for line in rest.strip().splitlines(keepends=True)
    )
    admonition = f'??? note "{title}"\n\n{indented.rstrip()}\n\n'
    return "".join(lines[:start]) + admonition + "".join(lines[end:])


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


PICTURE_PATTERN = re.compile(r"<picture>.*?</picture>", re.DOTALL)
PICTURE_IMG_PATTERN = re.compile(r'<img alt="([^"]*)" src="([^"]+)-light\.(svg|png)">')


def _theme_pictures(markdown: str) -> str:
    """Make light/dark chart and screenshot pictures follow the site's theme toggle.

    README pictures switch on prefers-color-scheme, which ignores the site's palette
    toggle. On the site each chart becomes two pictures whose images carry Material's
    #only-light / #only-dark markers; narrow variants still switch by viewport width.
    """

    def replacement(match: re.Match[str]) -> str:
        image = PICTURE_IMG_PATTERN.search(match.group(0))
        if image is None:
            return match.group(0)
        alt, base, extension = image.groups()
        narrow = f"-narrow.{extension}" in match.group(0)
        pictures = []
        for theme in ("light", "dark"):
            source = (
                f'  <source media="(max-width: 600px)" srcset="{base}-{theme}-narrow.{extension}">\n'
                if narrow
                else ""
            )
            pictures.append(
                f'<picture>\n{source}  <img alt="{alt}" src="{base}-{theme}.{extension}#only-{theme}">\n</picture>'
            )
        return "\n".join(pictures)

    return PICTURE_PATTERN.sub(replacement, markdown)


RATE_PATTERN = re.compile(r"\b\d+/\d+[ \u00a0]·[ \u00a0]\d+–\d+%")


def _mark_rates(markdown: str) -> str:
    """Keep "k/n · low–high%" on one line inside table cells (site-only markup)."""
    lines = []
    for line in markdown.splitlines(keepends=True):
        if line.lstrip().startswith("|"):
            line = RATE_PATTERN.sub(lambda match: f'<span class="lg-rate">{match.group(0)}</span>', line)
        lines.append(line)
    return "".join(lines)


def _staged_target(target: Path, root: Path, fragment: str = "") -> Path | None:
    try:
        relative = target.relative_to(root)
    except ValueError:
        return None

    if relative == Path("README.md"):
        if fragment in GETTING_STARTED_FRAGMENTS or re.fullmatch(r"[1-4]-.*", fragment):
            return Path("getting-started.md")
        if fragment == "delegate-one-bounded-task":
            return Path("delegation.md")
        if fragment and fragment not in HOME_FRAGMENTS:
            return None
        return Path("index.md")
    if relative == Path("CONTRIBUTING.md"):
        return Path("contributing.md")
    if relative == Path("results/README.md"):
        return Path("result-files.md")
    if relative.parts and relative.parts[0] == "docs" and len(relative.parts) > 1:
        return Path(*relative.parts[1:])
    return None


def _site_relative(url: str, staged: Path) -> str:
    """Turn an absolute localgauge.dev link (used in README.md for site-only pages,
    such as Methodology) into a relative link so local and preview builds stay local."""
    parsed = urlsplit(url)
    page = parsed.path[len(urlsplit(SITE_URL).path):].strip("/")
    target = Path(f"{page}.md") if page else Path("index.md")
    result = Path(os.path.relpath(target, start=staged.parent)).as_posix()
    return result + (f"#{parsed.fragment}" if parsed.fragment else "")


def _rewrite_target(raw: str, source: Path, staged: Path, root: Path) -> str:
    raw = raw.strip()
    if raw.startswith("<") and ">" in raw:
        raw = raw[1:raw.index(">")]
    if not raw:
        return raw
    if raw.startswith("#"):
        fragment = raw[1:]
        target = _staged_target(source.resolve(), root, fragment)
        if target is None or target == staged:
            return raw
        relative = Path(os.path.relpath(target, start=staged.parent)).as_posix()
        return relative if fragment in PAGE_FRAGMENTS else f"{relative}#{fragment}"

    path_text, separator, title = raw.partition(" ")
    if path_text.startswith(SITE_URL):
        return _site_relative(path_text, staged) + (f" {title}" if separator else "")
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
    if parsed.fragment and not (target is not None and parsed.fragment in PAGE_FRAGMENTS):
        result += f"#{parsed.fragment}"
    if separator:
        result += f" {title}"
    return result


def _directory_url_path(path: str, staged: Path) -> str:
    """Adjust a raw-HTML path for MkDocs directory URLs.

    MkDocs rewrites Markdown links but not raw HTML. With directory URLs, a page
    staged as hybrid-workflows.md is served from hybrid-workflows/, so a relative
    src or srcset must climb one more level. index.md pages are served from their
    own folder and need no change.
    """
    if not path or path.startswith(("#", "/")) or urlsplit(path).scheme or staged.name == "index.md":
        return path
    return f"../{path}"


def _rewrite_plain_markdown(markdown: str, source: Path, staged: Path, root: Path) -> str:
    def markdown_replacement(match: re.Match[str]) -> str:
        return f"{match.group(1)}{_rewrite_target(match.group(2), source, staged, root)}{match.group(3)}"

    def html_replacement(match: re.Match[str]) -> str:
        values = match.group(2).split(", ")
        rewritten = []
        for value in values:
            path, separator, descriptor = value.partition(" ")
            path = _directory_url_path(_rewrite_target(path, source, staged, root), staged)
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
    text = _mark_rates(_rewrite_links(_theme_pictures(markdown), source, path.relative_to(output), root))
    if path.name in SINGLE_PAGE_TABS:
        text = "---\nhide:\n  - navigation\n---\n\n" + text
    path.write_text(text)


def _stage_into(root: Path, output: Path) -> None:
    docs = root / "docs"
    readme_source = root / "README.md"
    contributing_source = root / "CONTRIBUTING.md"
    results_source = root / "results" / "README.md"
    readme = readme_source.read_text()
    contributing = contributing_source.read_text()
    results = results_source.read_text()
    frontier = (docs / "frontier-comparison.md").read_text()
    hybrid = (docs / "hybrid-workflows.md").read_text()

    getting_started_path = docs / "getting-started.md"
    delegation_path = docs / "delegation.md"
    if getting_started_path.exists():
        getting_started = getting_started_path.read_text()
        delegation = delegation_path.read_text()
        getting_started_source = getting_started_path
        delegation_source = delegation_path
    else:
        getting_started = _promote_headings(
            _without_section(
                _section(readme, "## Getting started"),
                "### Delegate one bounded task",
                "### Delegate one bounded task\n\n"
                "Orchestrators can hand Localgauge a single bounded task and read back verified JSON. "
                "See [Delegation](#delegate-one-bounded-task).",
            )
        )
        delegation = "# Delegation\n\n" + _section(
            readme, "### Delegate one bounded task"
        ).split("\n", 1)[1]
        getting_started_source = readme_source
        delegation_source = readme_source
    if HOME_END_HEADING in readme:
        home = _prefix(readme, HOME_END_HEADING)
    else:
        home = _collapse_section(_prefix(readme, "## Layout"), "## Status")

    shutil.copytree(docs, output, dirs_exist_ok=True)
    for source in docs.rglob("*.md"):
        staged = output / source.relative_to(docs)
        staged.write_text(
            _mark_rates(
                _rewrite_links(_theme_pictures(source.read_text()), source, staged.relative_to(output), root)
            )
        )

    _write_staged(output / "index.md", home, readme_source, root, output)
    _write_staged(
        output / "getting-started.md",
        getting_started,
        getting_started_source,
        root,
        output,
    )
    _write_staged(
        output / "delegation.md",
        delegation,
        delegation_source,
        root,
        output,
    )
    evidence = "# Evidence files\n" + results.split("\n", 1)[1]
    _write_staged(output / "result-files.md", evidence, results_source, root, output)
    _write_staged(output / "contributing.md", contributing, contributing_source, root, output)

    methodology_target = Path("methodology.md")
    methodology_parts = [
        "# Methodology",
        "How Localgauge decides that a task passed, how large each sample is, and which claims are "
        "measured rather than inferred. Every result page links back here instead of repeating these limits.",
        _rewrite_links(_section(readme, "## Status"), readme_source, methodology_target, root),
        "## How a pass is verified\n\n"
        "Each attempt copies the task fixture into a fresh directory and runs Pi there under Bubblewrap. "
        "When Pi stops, a separate sandbox reruns the fixture's tests. The fixture's `acceptance.json` "
        "declares protected tests and the paths the model may change; editing a protected file or any "
        "path outside that scope fails the attempt. The model's own final message is never used as "
        "evidence of a pass. Real-repository tasks add hidden tests, mutant checks, structured review "
        "checks and recovery-event checks on top of this.",
        "## Sample sizes and intervals\n\n"
        "Every rate is shown with its passes and attempts (for example 24/30), and charts draw a 95% "
        "Wilson interval around it. Attempts on the same task are correlated, so these intervals are "
        "optimistic: the effective sample is closer to the number of tasks than the number of attempts. "
        "One-attempt-per-task results are marked `1×`, derived results are marked `derived`, and no "
        "result here is a ranking.",
        _rewrite_links(
            _section(hybrid, "## Review-task acceptance finding"),
            docs / "hybrid-workflows.md",
            methodology_target,
            root,
        ),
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
