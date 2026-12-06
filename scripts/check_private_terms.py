#!/usr/bin/env python3
"""Check tracked files or Git revisions for private terms and unpublished models."""

from __future__ import annotations

import argparse
import json
import os
import re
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


def reference_record_publishable(name: str, data: bytes) -> bool:
    path = name if name.startswith("results/reference/") else name.partition(":")[2]
    if not path.startswith("results/reference/") or not path.lower().endswith(".json"):
        return True
    try:
        record = json.loads(data)
    except (ValueError, RecursionError):
        return False
    if not isinstance(record, dict) or "external_approved_targets" not in record:
        return True
    approval = record["external_approved_targets"]
    if not isinstance(approval, dict) or approval.keys() != {"sha256", "public_alias"}:
        return False
    digest, alias = approval["sha256"], approval["public_alias"]
    if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or
            not isinstance(alias, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,191}", alias)):
        return False

    def aliased(execution: dict) -> bool:
        setup = execution.get("setup")
        roles = setup.get("roles") if isinstance(setup, dict) else None
        executor = roles.get("executor") if isinstance(roles, dict) else None
        return (
            execution.get("profile") == "pi-hosted-executor" and execution.get("model") == alias and
            isinstance(setup, dict) and setup.get("model") == alias and
            executor == {"endpoint_class": "hosted", "model": alias}
        )

    if not aliased(record):
        return False
    tasks = record.get("tasks", [])
    return isinstance(tasks, list) and all(
        isinstance(task, dict) and all(
            isinstance(execution, dict) and execution.get("external_approved_targets") == approval and aliased(execution)
            for key in ("executor", "fix") if (execution := task.get(key)) is not None
        ) for task in tasks
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("denylist", type=Path)
    parser.add_argument("revisions", nargs="*")
    args = parser.parse_args()
    terms = tuple(term.lower() for term in read_terms(args.denylist))
    inputs = tracked_inputs(args.revisions)
    findings = [name for name, data in inputs if any(term in data.lower() for term in terms)]
    unpublished = [name for name, data in inputs if not reference_record_publishable(name, data)]
    for name in unpublished:
        print(f"reference result is invalid or lacks a recorded public model alias: {name}", file=sys.stderr)
    for name in findings:
        print(f"private term found in tracked file: {name}", file=sys.stderr)
    if findings:
        print(f"found private terms in {len(findings)} tracked file(s)", file=sys.stderr)
    return 1 if findings or unpublished else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(2)
