#!/usr/bin/env python3
"""Fail if a built documentation page references an image that does not exist.

MkDocs checks Markdown links but not raw HTML such as <picture> sources, so a
chart path that resolves on one page and not another would otherwise ship.
"""

from __future__ import annotations

import argparse
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit


class _ImageSources(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.paths: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "img" and values.get("src"):
            self.paths.append(values["src"] or "")
        if tag in {"img", "source"} and values.get("srcset"):
            for candidate in (values["srcset"] or "").split(","):
                self.paths.append(candidate.strip().split(" ")[0])


def missing_images(site: Path) -> list[str]:
    problems = []
    for page in sorted(site.rglob("*.html")):
        parser = _ImageSources()
        parser.feed(page.read_text(encoding="utf-8"))
        for raw in parser.paths:
            parsed = urlsplit(raw)
            if parsed.scheme or parsed.netloc or raw.startswith("data:") or not parsed.path:
                continue
            path = unquote(parsed.path)
            target = site / path.lstrip("/") if path.startswith("/") else page.parent / path
            if not target.resolve().is_file():
                problems.append(f"{page.relative_to(site)}: {raw}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("site", type=Path, nargs="?", default=Path("scratch/mkdocs-site"))
    args = parser.parse_args()
    problems = missing_images(args.site)
    for problem in problems:
        print(f"missing image: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"checked images in {args.site}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
