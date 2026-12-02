#!/usr/bin/env python3
"""Check tracked files or Git revisions against an external private denylist."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def repository_root() -> Path:
    return Path(
        subprocess.check_output(
            ["git", "rev-parse", "--show-toplevel"],
            text=True,
        ).strip()
    ).resolve()


def read_terms(path: Path) -> tuple[bytes, ...]:
    path = path.expanduser().resolve()
    if not path.is_file():
        raise ValueError("the configured denylist is not a file")
    try:
        path.relative_to(repository_root())
    except ValueError:
        pass
    else:
        raise ValueError("the denylist must be outside the repository")
    terms = tuple(
        line.strip().encode()
        for line in path.read_text(errors="strict").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )
    if not terms:
        raise ValueError("the denylist must contain at least one term")
    return terms


def tracked_inputs(revisions: list[str]) -> list[tuple[str, bytes]]:
    if not revisions:
        output = subprocess.check_output(["git", "ls-files", "-z"])
        inputs = []
        for raw_name in output.split(b"\0"):
            if not raw_name:
                continue
            path = Path(raw_name.decode())
            if path.is_symlink():
                data = os.fsencode(os.readlink(path))
            elif path.is_file():
                data = path.read_bytes()
            else:
                continue
            inputs.append((path.as_posix(), data))
        return inputs

    inputs = []
    for revision in revisions:
        output = subprocess.check_output(
            ["git", "ls-tree", "-r", "-z", "--name-only", revision]
        )
        for raw_path in output.split(b"\0"):
            if not raw_path:
                continue
            path = raw_path.decode()
            data = subprocess.check_output(["git", "show", f"{revision}:{path}"])
            inputs.append((f"{revision}:{path}", data))
    return inputs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("denylist", type=Path)
    parser.add_argument("revisions", nargs="*")
    args = parser.parse_args()
    terms = tuple(term.lower() for term in read_terms(args.denylist))
    findings = [
        name
        for name, data in tracked_inputs(args.revisions)
        if any(term in data.lower() for term in terms)
    ]
    for name in findings:
        print(f"private term found in tracked file: {name}", file=sys.stderr)
    if findings:
        print(f"found private terms in {len(findings)} tracked file(s)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(2)
