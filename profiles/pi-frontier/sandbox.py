#!/usr/bin/env python3
"""Run one model tool command in the same bwrap boundary as local evaluations."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from evals.sandbox import GO_MOD_CACHE, SandboxPaths, build_bwrap_command


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--task-dir", type=Path, required=True)
    result.add_argument("--state-dir", type=Path, required=True)
    result.add_argument("--module-cache", type=Path, help="pre-staged, task-scoped Go module cache")
    result.add_argument("--stdlib-only", action="store_true", help="omit third-party Python test tools")
    result.add_argument("command", nargs=argparse.REMAINDER)
    return result


def main() -> int:
    args = parser().parse_args()
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        parser().error("a command after -- is required")

    task_dir = args.task_dir.resolve()
    state_dir = args.state_dir.resolve()
    task_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    read_only_binds = ()
    if args.module_cache is not None:
        module_cache = args.module_cache.resolve()
        if not module_cache.is_dir():
            parser().error(f"--module-cache is not a directory: {module_cache}")
        read_only_binds = ((module_cache, GO_MOD_CACHE),)
    paths = SandboxPaths.from_repo(REPO_ROOT)
    bwrap_command = build_bwrap_command(
        paths,
        task_dir=task_dir,
        state_dir=state_dir,
        inner_command=command,
        network_isolated=True,
        read_only_binds=read_only_binds,
        include_pytest=not args.stdlib_only,
    )
    completed = subprocess.run(bwrap_command, stdin=sys.stdin.buffer, check=False)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
