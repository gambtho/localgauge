#!/usr/bin/env python3
"""Run one GitHub Copilot coding evaluation through pi-frontier."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import time
import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from evals.real_tasks import (
    RealTaskManifest,
    evaluate_submission,
    make_offline_verification_runner,
    prepare_real_attempt,
    stage_solver_go_modules,
)
from evals.run_task import (
    _failure_category,
    _failure_modes,
    _read_events,
    load_runner_task,
    make_result_portable,
    parse_pi_events,
)
from evals.sandbox import SandboxPaths, build_bwrap_command
from evals.schema2 import adapt_result
from evals.task import FixtureSpec, prepare_attempt, verify_attempt
from evals.task_sets import load_task_set

REPO_ROOT = Path(__file__).resolve().parents[1]
SUBSET_PATH = REPO_ROOT / "evals" / "tasks" / "frontier-subset.json"


def load_frontier_subset(path: Path = SUBSET_PATH) -> tuple[str, ...]:
    document = json.loads(path.read_text())
    tasks = document.get("tasks")
    if not isinstance(tasks, list) or len(tasks) != 8 or not all(isinstance(task, str) for task in tasks):
        raise ValueError("frontier subset must contain exactly eight task strings")
    return tuple(tasks)


def validate_frontier_fixture(path: Path | str, *, fixtures: Iterable[Path] | None = None) -> Path:
    fixture = Path(path)
    if not fixture.is_absolute():
        fixture = REPO_ROOT / fixture
    fixture = fixture.resolve()
    allowed = load_frontier_subset() if fixtures is None else fixtures
    for entry in allowed:
        approved = (REPO_ROOT / entry).resolve()
        if fixture == approved:
            return approved
        if approved.name == "task.json" and fixture == approved.parent:
            return approved
    label = "approved frontier subset" if fixtures is None else "selected task set"
    raise ValueError(f"fixture is outside the {label}: {fixture}")


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool):
        return None
    return value if isinstance(value, (int, float)) else None


def _find_number(document: Any, names: tuple[str, ...]) -> int | float | None:
    if isinstance(document, dict):
        for name in names:
            value = _number(document.get(name))
            if value is not None:
                return value
        for value in document.values():
            found = _find_number(value, names)
            if found is not None:
                return found
    elif isinstance(document, list):
        for value in document:
            found = _find_number(value, names)
            if found is not None:
                return found
    return None


def extract_pi_metrics(events: Iterable[Any], *, elapsed_wall_seconds: float) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    parse_errors = 0
    for item in events:
        if isinstance(item, str):
            try:
                item = json.loads(item)
            except json.JSONDecodeError:
                parse_errors += 1
                continue
        if not isinstance(item, dict):
            parse_errors += 1
            continue
        rows.append(item)
    parsed_events = parse_pi_events(rows)
    usages = []
    for item in rows:
        message = item.get("message") or {}
        if item.get("type") == "message_end" and message.get("role") == "assistant":
            usage = message.get("usage")
        elif item.get("type") == "compaction_end":
            usage = (item.get("result") or {}).get("usage")
        else:
            continue
        usages.append(usage if isinstance(usage, dict) else {})

    retries = sum(item.get("type") == "auto_retry_start" for item in rows if isinstance(item, dict))
    errors = [
        str(item.get("finalError") or item.get("errorMessage") or item.get("error"))
        for item in rows
        if isinstance(item, dict)
        and (
            (item.get("type") == "auto_retry_end" and item.get("success") is False)
            or item.get("type") == "extension_error"
        )
        and (item.get("finalError") or item.get("errorMessage") or item.get("error"))
    ]
    usage_totals = {
        "input_tokens": None,
        "output_tokens": None,
        "reasoning_tokens": None,
        "cache_read_tokens": None,
        "cache_write_tokens": None,
        "premium_request_use": None,
    }
    usage_partial = not usages
    if usages:
        pairs = {
            "input_tokens": ("input", "inputTokens", "prompt_tokens"),
            "output_tokens": ("output", "outputTokens", "completion_tokens"),
            "reasoning_tokens": ("reasoning", "reasoningTokens", "reasoning_tokens"),
            "cache_read_tokens": ("cacheRead", "cache_read_input_tokens"),
            "cache_write_tokens": ("cacheWrite", "cache_creation_input_tokens"),
            "premium_request_use": ("premiumRequest", "premiumRequests", "premium_request_count"),
        }
        for target, names in pairs.items():
            values = [_find_number(usage, names) for usage in usages]
            present = [value for value in values if value is not None]
            if target in ("input_tokens", "output_tokens") and len(present) != len(usages):
                usage_partial = True
            if present:
                usage_totals[target] = sum(present)

    return {
        "requests": len(usages) or None,
        "usage_partial": usage_partial or bool(parse_errors),
        **usage_totals,
        "wall_seconds": round(elapsed_wall_seconds, 3),
        "retries": retries,
        "errors": errors,
        "tool_calls": parsed_events["tool_calls"],
        "tool_errors": parsed_events["tool_errors"],
        "tools_by_name": parsed_events["tool_calls_by_name"],
        "tool_executions": parsed_events["tool_executions"],
        "ran_tests": parsed_events["ran_tests"],
        "agent_settled": parsed_events["agent_settled"],
        "final_text": parsed_events["final_text"],
        "invalid_json_events": parse_errors + parsed_events["invalid_json_events"],
        "needed_intervention": bool(errors or parsed_events["intervention_reasons"]),
        "intervention_reasons": [*parsed_events["intervention_reasons"], *errors],
    }


def _prepare_task(
    fixture: Path,
    spec: FixtureSpec | RealTaskManifest,
    destination: Path,
    cache_dir: Path | None,
):
    if isinstance(spec, RealTaskManifest):
        if cache_dir is None:
            raise ValueError("real tasks require --cache-dir")
        prepared = prepare_real_attempt(
            spec,
            cache_dir / "sources",
            destination,
            cache_only=True,
        )
        return prepared, prepared.root, cache_dir / "go-mod"
    return None, prepare_attempt(fixture, destination), None


def _solver_environment(
    attempt_root: Path, state_dir: Path, module_cache: Path | None, *, include_pytest: bool = True,
) -> dict[str, str]:
    environment = os.environ.copy()
    environment["PI_FRONTIER_STATE_DIR"] = str(state_dir)
    environment.pop("PI_FRONTIER_MODULE_CACHE", None)
    environment.pop("PI_FRONTIER_STDLIB_ONLY", None)
    if not include_pytest:
        environment["PI_FRONTIER_STDLIB_ONLY"] = "1"
    if module_cache is not None:
        solver_cache = stage_solver_go_modules(attempt_root, module_cache, state_dir.parent / "solver-go-mod")
        if solver_cache is not None:
            environment["PI_FRONTIER_MODULE_CACHE"] = str(solver_cache)
    return environment


def _verify(
    spec: FixtureSpec | RealTaskManifest,
    prepared: Any,
    attempt_root: Path,
    module_cache: Path | None,
    state_dir: Path,
    events: list[Any],
) -> dict[str, Any]:
    if isinstance(spec, RealTaskManifest):
        assert prepared is not None and module_cache is not None
        runner = make_offline_verification_runner(module_cache, state_dir)
        return evaluate_submission(prepared, attempt_root, parse_pi_events(events)["tool_executions"], runner)

    paths = SandboxPaths.from_repo(REPO_ROOT)
    command = build_bwrap_command(
        paths,
        task_dir=attempt_root,
        state_dir=state_dir,
        inner_command=list(spec.test_command),
        task_read_only=True,
    )
    git_options = [
        "git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
        "diff", "--no-ext-diff", "--no-textconv",
    ]
    git_diff_command = build_bwrap_command(
        paths,
        task_dir=attempt_root,
        state_dir=state_dir,
        inner_command=[*git_options, "--binary", "HEAD", "--"],
        task_read_only=True,
    )
    git_stat_command = build_bwrap_command(
        paths,
        task_dir=attempt_root,
        state_dir=state_dir,
        inner_command=[*git_options, "--stat", "HEAD", "--"],
        task_read_only=True,
    )
    return verify_attempt(
        attempt_root,
        spec,
        test_command=command,
        git_diff_command=git_diff_command,
        git_stat_command=git_stat_command,
    )


def _failure_source(verification: dict[str, Any], metrics: dict[str, Any]) -> str | None:
    if verification.get("pass"):
        return None
    text = " ".join(metrics.get("errors") or metrics.get("intervention_reasons") or []).lower()
    if "oauth refresh failed" in text or "connect timeout" in text:
        return "infrastructure"
    if metrics.get("invalid_json_events") or any("extension" in reason.lower() for reason in metrics.get("intervention_reasons", [])):
        return "harness"
    if "ran_out_of_tokens" in " ".join(metrics.get("intervention_reasons", [])):
        return "context"
    return "model"


def _has_connection_error(metrics: dict[str, Any], stderr: str) -> bool:
    text = " ".join([stderr, *metrics.get("errors", []), *metrics.get("intervention_reasons", [])])
    return "OAuth refresh failed" in text or "Connect Timeout" in text


def _stop_process(process: subprocess.Popen[str] | None) -> None:
    if process is None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    try:
        process.communicate(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


def run_one(args: argparse.Namespace) -> int:
    task_set_path = getattr(args, "task_set", None)
    task_set = load_task_set(task_set_path, REPO_ROOT) if task_set_path is not None else None
    task_name = getattr(args, "task", None)
    if task_name is not None:
        if task_set is None:
            raise ValueError("--task requires --task-set; use --fixture for the default subset")
        fixture = task_set.select(task_name)
    else:
        fixture = validate_frontier_fixture(args.fixture, fixtures=task_set.fixtures if task_set is not None else None)
    spec = load_runner_task(fixture)
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = REPO_ROOT / output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    scratch_parent = Path(args.scratch_dir)
    scratch_parent.mkdir(parents=True, exist_ok=True)
    run_root = scratch_parent / f"model-frontier-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    run_root.mkdir(parents=True, exist_ok=False)
    attempt_root = run_root / "attempt"
    state_dir = run_root / "state"
    verification_state = run_root / "verification-state"
    state_dir.mkdir()
    verification_state.mkdir()
    events_path = run_root / "pi-events.jsonl"
    stderr_path = run_root / "pi-stderr.log"
    cache_dir = Path(args.cache_dir).resolve() if args.cache_dir else None
    document: dict[str, Any] = {
        "schema_version": 2,
        "record_type": "task_run",
        "profile": "pi-frontier",
        "provider": "github-copilot",
        "model": args.model,
        "task": spec.name,
        "fixture": str(fixture.relative_to(REPO_ROOT)) if fixture.is_relative_to(REPO_ROOT) else str(fixture),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "finished_at": None,
        "settings": {
            "attempts": 1,
            "max_tokens": "provider default (not overridden)",
            "timeout_seconds": args.timeout_seconds,
            "temperature": "provider default (not overridden)",
            "thinking": "medium",
        },
        "attempt": None,
        "aborted": None,
    }
    prompt = spec.prompt if isinstance(spec, RealTaskManifest) else spec.task
    slug = spec.name
    run_name = run_root.name.removeprefix("model-frontier-")
    json_path = output_dir / f"{run_name}-{slug}.json"
    started = time.monotonic()
    process: subprocess.Popen[str] | None = None
    try:
        prepared, attempt_root, module_cache = _prepare_task(fixture, spec, attempt_root, cache_dir)
        environment = _solver_environment(
            attempt_root, state_dir, module_cache, include_pytest=not isinstance(spec, RealTaskManifest),
        )
        environment["PI_FRONTIER_MODEL"] = args.model
        process = subprocess.Popen(
            [str(REPO_ROOT / "profiles" / "pi-frontier" / "pi-frontier"), "--mode", "json", "--thinking", "medium", "-p", prompt],
            cwd=attempt_root,
            env=environment,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        timed_out = False
        try:
            stdout, stderr = process.communicate(timeout=args.timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(process.pid, signal.SIGKILL)
            stdout, stderr = process.communicate()
        elapsed = time.monotonic() - started
        events_path.write_text(stdout)
        stderr_path.write_text(stderr)
        events = _read_events(events_path)
        metrics = extract_pi_metrics(events, elapsed_wall_seconds=elapsed)
        if timed_out:
            metrics["usage_partial"] = True
            metrics["errors"].append("timeout")
            metrics["needed_intervention"] = True
            metrics["intervention_reasons"].append("timeout")
        if process.returncode not in (0, None):
            metrics["usage_partial"] = True
            metrics["errors"].append(f"pi_exit_{process.returncode}")
            metrics["needed_intervention"] = True
        verification = _verify(spec, prepared, attempt_root, module_cache, verification_state, events)
        tests_required = not (
            isinstance(spec, RealTaskManifest)
            and (spec.acceptance.kind == "review" or spec.runtime.language != "go")
        )
        failure_modes = _failure_modes(
            verification,
            metrics,
            skip_go_test=not tests_required,
        )
        attempt = {
            "attempt": 1,
            "pass": bool(verification["pass"]),
            "failing_criteria": verification["failing_criteria"],
            "elapsed_wall_seconds": round(elapsed, 3),
            "pi_returncode": process.returncode,
            "timed_out": timed_out,
            "tool_calls": metrics["tool_calls"],
            "tool_errors": metrics["tool_errors"],
            "needed_intervention": metrics["needed_intervention"],
            "intervention_reasons": metrics["intervention_reasons"],
            "failure_modes": failure_modes,
            "failure_category": _failure_category(verification, metrics, metrics, tests_required=tests_required),
            "failure_source": _failure_source(verification, metrics),
            "metrics": metrics,
            "verification": verification,
        }
        document["attempt"] = attempt
        if _has_connection_error(metrics, stderr):
            document["aborted"] = "Copilot connection error; no further hosted requests"
    except (
        OSError,
        RuntimeError,
        TimeoutError,
        ValueError,
        subprocess.SubprocessError,
    ) as error:
        document["aborted"] = f"{type(error).__name__}: {error}"
    finally:
        _stop_process(process)
        document["finished_at"] = datetime.now(timezone.utc).isoformat()
        portable = make_result_portable(document, repo_root=REPO_ROOT, scratch_root=run_root)
        portable = adapt_result(
            portable,
            json_path,
            repo_root=REPO_ROOT,
            evidence="measured",
            task_set=task_set.identity if task_set is not None else None,
            machine_id=getattr(args, "machine_id", None),
        )
        try:
            json_path.write_text(json.dumps(portable, indent=2, sort_keys=True, allow_nan=False) + "\n")
        finally:
            shutil.rmtree(attempt_root, ignore_errors=True)
            shutil.rmtree(state_dir, ignore_errors=True)
            shutil.rmtree(verification_state, ignore_errors=True)
            shutil.rmtree(events_path.parent, ignore_errors=True)

    print(json_path)
    return 2 if document.get("aborted") else 0


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    task = result.add_mutually_exclusive_group(required=True)
    task.add_argument("--fixture", help="Path to a task in the selected set")
    task.add_argument("--task", help="Task name from an explicit --task-set")
    result.add_argument("--task-set", type=Path, help="Path to a named task set (default: fixed frontier subset)")
    result.add_argument("--model", required=True)
    result.add_argument("--timeout-seconds", type=int, default=900)
    result.add_argument("--scratch-dir", required=True, type=Path)
    result.add_argument("--cache-dir", type=Path)
    result.add_argument("--output-dir", default="results")
    result.add_argument("--machine-id", help="Machine id from scripts/probe_machine.py")
    return result


def main() -> int:
    args = parser().parse_args()
    return run_one(args)


if __name__ == "__main__":
    raise SystemExit(main())
