#!/usr/bin/env python3
"""Reject tracked or revision-specific absolute home-directory paths."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

HOME_PATH = re.compile(
    r"(?:"
    r"(?i:[A-Za-z]:[\\/]+Users[\\/]+[^\\/\r\n\"']+)"
    r"|(?<![A-Za-z0-9_.-])/(?:var|export)/" r"home/[^/\r\n\"']+"
    r"|(?<![A-Za-z0-9_.-])/(?:home|Users)/[^/\r\n\"']+"
    r"|(?i:(?<![A-Za-z0-9_.-])/(?:mnt/[A-Za-z]|cygdrive/[A-Za-z]|[A-Za-z])/"
    r"Users/[^/\r\n\"']+)"
    r"|(?<![A-Za-z0-9_.-])/root(?=/|[\s\"']|$)"
    r")"
)


def find_home_path_lines(data: bytes) -> list[int]:
    text = data.decode("utf-8", errors="replace")
    return [
        number
        for number, line in enumerate(text.splitlines(), 1)
        if HOME_PATH.search(line)
    ]


def tracked_inputs(revisions: list[str]) -> list[tuple[str, bytes]]:
    if not revisions:
        output = subprocess.check_output(["git", "ls-files", "-z"])
        inputs = []
        for name in output.split(b"\0"):
            if not name:
                continue
            path = Path(name.decode())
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
    parser.add_argument("revisions", nargs="*")
    args = parser.parse_args()
    findings = [
        (name, line)
        for name, data in tracked_inputs(args.revisions)
        for line in find_home_path_lines(data)
    ]
    for name, line in findings:
        print(f"absolute home path: {name}:{line}", file=sys.stderr)
    if findings:
        print(f"found {len(findings)} absolute home-path line(s)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
