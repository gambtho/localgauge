"""Preflight a real task's hosted context without running a model."""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

from evals.run_hybrid import HybridTask, _context_paths, _prepare_task, collect_host_context
from evals.validate_real_tasks import discover_real_tasks


def check_hosted_context(task: HybridTask, *, denylist_path: Path | None = None) -> dict:
    paths = _context_paths(task)
    try:
        # Collect the actual request context, not the patch, the entire checkout,
        # or a size-only approximation of the collector's checks.
        collect_host_context(task.root, paths, denylist_path=denylist_path)
    except (OSError, ValueError) as error:
        return {"pass": False, "paths": paths, "error": str(error)}
    return {"pass": True, "paths": paths}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", required=True, type=Path, help="prefetched real-task cache")
    parser.add_argument("--task", action="append", required=True, help="real-task slug; repeat for each task")
    parser.add_argument("--denylist", type=Path, help="optional hosted context denylist")
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    rows = []
    for slug in args.task:
        try:
            (fixture,) = discover_real_tasks(repo, slug)
            with tempfile.TemporaryDirectory(prefix="real-task-context-") as scratch:
                task = _prepare_task(fixture, args.cache_dir, Path(scratch))
                row = check_hosted_context(task, denylist_path=args.denylist)
        except (OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError) as error:
            row = {"pass": False, "error": str(error)}
        rows.append({"name": slug, **row})
    passed = all(row["pass"] for row in rows)
    print(json.dumps({"pass": passed, "tasks": rows}, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
