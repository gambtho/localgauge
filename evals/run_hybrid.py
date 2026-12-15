#!/usr/bin/env python3
"""Run hosted and hybrid workflows through verified task workspaces."""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from evals.delegate import (
    DelegationRequest,
    _git_environment,
    _opaque_diff,
    _safe_diff,
    delegate,
)
from evals.hosted_executor import (
    PROVIDER_STOPS, STREAM_FAMILIES, STREAM_RATE_SOURCES, STREAM_REASONS, TOKEN_FIELDS,
    HostedExecutor, HostedProviderFailure, HostedWorkerStop, binding_envelope, budget_environment,
    positive_limit, prepare_hosted_executor, run_hosted_text, strict_budget, sum_token_fields,
)
from evals.hosted_privacy import PrivacyRefusal, PrivacyRule, PrivacyStage, _privacy_check, scan_document
from evals.real_tasks import (
    RealTaskManifest,
    prepare_real_attempt,
)
from evals.routes import (
    HOSTED_TEXT_PROFILE, MAX_TEXT_TIMEOUT, RESPONSES_PROFILES, ROUTE_SELECTORS, Route, RouteRole, load_builtin_route, load_route,
)
from evals.run_frontier_task import (
    _has_connection_error,
    extract_pi_metrics,
    load_frontier_subset,
)
from evals.run_task import load_runner_task, verify_submission
from evals.schema2 import adapt_result
from evals.task import FixtureSpec, prepare_attempt
from evals.task_sets import load_task_set

REPO_ROOT = Path(__file__).resolve().parents[1]
SUBSET_PATH = REPO_ROOT / "evals" / "tasks" / "frontier-subset.json"
MAX_CONTEXT_FILE_BYTES = 128 * 1024
MAX_CONTEXT_TOTAL_BYTES = 512 * 1024


@dataclass(frozen=True)
class HybridTask:
    fixture: Path
    spec: FixtureSpec | RealTaskManifest
    prepared: Any
    root: Path
    module_cache: Path | None


@dataclass(frozen=True)
class HostedPhase:
    role: str
    final_text: str
    metrics: dict[str, Any]
    elapsed_wall_seconds: float
    requests_used: int
    aborted: str | None
    stop_kind: str | None = None
    stream_stop: dict[str, Any] | None = None


_STAGE_ROLE = {"plan": "planner", "execute": "executor", "review": "reviewer", "fix": "executor"}


def _relative_path(value: str) -> Path:
    path = Path(value)
    if path.is_absolute() or not value or ".." in path.parts or path.as_posix() == ".":
        raise ValueError(f"unsafe repository-relative path: {value}")
    return path


def _context_mode(root: Path, relative: str) -> int:
    path = _relative_path(relative)
    cursor = root
    for index, part in enumerate(path.parts):
        cursor = cursor / part
        mode = cursor.lstat().st_mode
        if stat.S_ISLNK(mode):
            raise ValueError(f"context path contains symlink: {relative}")
        if index < len(path.parts) - 1 and not stat.S_ISDIR(mode):
            raise ValueError(f"context path is not a directory: {relative}")
    return mode


def _safe_file(root: Path, relative: str) -> Path:
    candidate = root / _relative_path(relative)
    if not stat.S_ISREG(_context_mode(root, relative)):
        raise ValueError(f"context path is not a regular file: {relative}")
    if not candidate.resolve(strict=True).is_relative_to(root):
        raise ValueError(f"context path escapes repository: {relative}")
    return candidate


def collect_host_context(
    root: Path,
    relative_paths: Sequence[str],
    *,
    denylist_path: Path | None = None,
    baseline_root: Path | None = None,
    max_file_bytes: int = MAX_CONTEXT_FILE_BYTES,
    max_total_bytes: int = MAX_CONTEXT_TOTAL_BYTES,
) -> str:
    """Collect bounded text, using the trusted baseline for missing correction context."""
    root = root.resolve()
    sections: list[str] = []
    total = 0
    seen: set[str] = set()
    for relative in relative_paths:
        context_root = root
        label = ""
        try:
            mode = _context_mode(root, relative)
        except FileNotFoundError:
            if baseline_root is None:
                raise
            context_root = baseline_root.resolve()
            mode = _context_mode(context_root, relative)
            label = " (baseline; missing from current submission)"
        path = context_root / relative
        if stat.S_ISDIR(mode):
            candidates = []
            for child in sorted(path.rglob("*")):
                child_mode = child.lstat().st_mode
                child_relative = child.relative_to(context_root).as_posix()
                if stat.S_ISLNK(child_mode):
                    raise ValueError(f"context path contains symlink: {child_relative}")
                if stat.S_ISREG(child_mode):
                    candidates.append(child_relative)
                elif not stat.S_ISDIR(child_mode):
                    raise ValueError(f"context path is not a regular file: {child_relative}")
        else:
            candidates = [relative]
        for candidate in candidates:
            if candidate in seen or ".git" in Path(candidate).parts:
                continue
            seen.add(candidate)
            source = _safe_file(context_root, candidate)
            with source.open("rb") as stream:
                data = stream.read(max_file_bytes + 1)
            if len(data) > max_file_bytes:
                raise ValueError(f"context file exceeds size limit: {candidate}")
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError as error:
                raise ValueError(f"context file is not UTF-8 text: {candidate}") from error
            rendered = f"--- {candidate}{label} ---\n{text}"
            encoded = rendered.encode()
            total += len(encoded)
            if total > max_total_bytes:
                raise ValueError("hosted context exceeds aggregate size limit")
            sections.append(rendered)
    context = "\n".join(sections)
    _privacy_check(context, denylist_path)
    return context


def replay_submission(baseline: Path, patch: str, destination: Path) -> bool:
    """Copy a trusted baseline and replay one complete binary-safe submission patch."""
    baseline = baseline.resolve()
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError(f"replay destination exists: {destination}")
    shutil.copytree(baseline, destination, symlinks=True)
    if not patch.strip():
        return True
    patch_bytes = patch.encode("utf-8")
    if patch.startswith("localgauge-diff-base64-v1:"):
        patch_bytes = base64.b64decode(patch.partition(":")[2], validate=True)
    completed = subprocess.run(
        ["git", "apply", "--binary", "--whitespace=nowarn", "-"],
        cwd=destination,
        env=_git_environment(),
        input=patch_bytes,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        shutil.rmtree(destination, ignore_errors=True)
        raise ValueError(f"replay patch failed: {completed.stderr.strip()}")
    return True


def parse_review_findings(
    text: str, allowed_paths: Sequence[str], *, hosted_executor: HostedExecutor | None = None,
    responses: Mapping[str, HostedExecutor] | None = None,
) -> list[dict[str, Any]]:
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError("hosted review returned invalid JSON") from error
    if responses:
        _check_handoff(document, responses, stage=PrivacyStage.WORKER_SUMMARY)
    elif hosted_executor is not None:
        hosted_executor.check_output(document, stage=PrivacyStage.WORKER_SUMMARY)
    if not isinstance(document, dict) or document.get("schema_version") != 1 or not isinstance(document.get("findings"), list):
        raise ValueError("hosted review returned an invalid schema")
    allowed = set(allowed_paths)
    fields = {"path", "line", "why", "suggested_fix"}
    findings = []
    for finding in document["findings"]:
        if not isinstance(finding, dict) or set(finding) != fields:
            raise ValueError("hosted review finding has an invalid schema")
        if not isinstance(finding["path"], str) or finding["path"] not in allowed:
            raise ValueError("hosted review finding is outside the allowed path scope")
        if not isinstance(finding["line"], int) or isinstance(finding["line"], bool) or finding["line"] < 1:
            raise ValueError("hosted review finding has an invalid line")
        if not isinstance(finding["why"], str) or not finding["why"].strip():
            raise ValueError("hosted review finding lacks a reason")
        if not isinstance(finding["suggested_fix"], str) or not finding["suggested_fix"].strip():
            raise ValueError("hosted review finding lacks a concrete fix")
        findings.append(finding)
    return findings


def _review_acceptance_evidence(verification: Mapping[str, Any]) -> dict[str, Any]:
    evidence = {
        key: verification[key]
        for key in (
            "pass", "failing_criteria", "changed_paths", "out_of_scope_paths",
            "protected_file_mismatches", "test_hash_mismatches", "category",
        )
        if key in verification
    }
    test = verification.get("test")
    if isinstance(test, Mapping):
        evidence["test"] = {
            key: test[key]
            for key in ("returncode", "stdout", "stderr", "timed_out")
            if key in test
        }
    return evidence


def derive_escalation(task: str, *, local: Mapping[str, Any], frontier: Mapping[str, Any]) -> dict[str, Any]:
    local_seconds = float(local.get("elapsed_wall_seconds") or 0.0)
    if local.get("pass"):
        hosted_seconds = 0.0
        passed = True
    else:
        hosted_seconds = float(frontier.get("elapsed_wall_seconds") or 0.0)
        passed = bool(frontier.get("pass"))
    return {
        "task": task,
        "mode": "C",
        "evidence_kind": "derived",
        "pass": passed,
        "local_attempt": int(local.get("attempt") or 1),
        "local_seconds": local_seconds,
        "hosted_seconds": hosted_seconds,
        "wall_seconds": round(local_seconds + hosted_seconds, 3),
        "escalated": not bool(local.get("pass")),
    }


def _stop_process(process: subprocess.Popen[str] | None) -> tuple[str, str]:
    if process is None:
        return "", ""
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        return process.communicate(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return "", ""


def _budget_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"requests": 0, "blocked_attempts": 0, "connection_failure": False}
    document = json.loads(path.read_text())
    return {
        "requests": int(document.get("requests", 0)),
        "blocked_attempts": int(document.get("blocked_attempts", 0)),
        "connection_failure": bool(document.get("connection_failure", False)),
    }


def _budget_requests(path: Path) -> tuple[int, bool]:
    state = _budget_state(path)
    return state["requests"], state["connection_failure"]

def _run_hosted_phase(
    *,
    role: str,
    prompt: str,
    workspace: Path,
    state_parent: Path,
    budget_file: Path,
    budget_limit: int,
    timeout_seconds: int | None,
    target: RouteRole,
    denylist_path: Path | None = None,
) -> HostedPhase:
    if target.tool_mode != "none":
        raise ValueError("hybrid hosted phases must be tool-free")
    timeout = target.timeout_seconds if timeout_seconds is None else timeout_seconds
    _privacy_check(prompt, denylist_path)
    budget_role = {"plan": "planner", "review": "reviewer"}.get(role, role)
    before_state = strict_budget(budget_file, budget_role) if target.max_requests is not None else _budget_state(budget_file)
    before = before_state["requests"]
    if before_state["connection_failure"]:
        return HostedPhase(role, "", {}, 0.0, 0, "Copilot connection failure was already latched", "connection_latched")
    if before >= budget_limit or (target.max_requests is not None and before_state["roles"][budget_role] >= target.max_requests):
        return HostedPhase(role, "", {}, 0.0, 0, "frontier request budget exhausted", "request_cap")
    state_dir = state_parent / f"frontier-state-{role}"
    state_dir.mkdir(parents=True)
    environment = os.environ.copy()
    for key in ("LOCALGAUGE_HOSTED_BUDGET_ROLE", "LOCALGAUGE_HOSTED_ROLE_LIMIT"):
        environment.pop(key, None)
    environment.update({
        "PI_FRONTIER_STATE_DIR": str(state_dir),
        "PI_FRONTIER_MODEL": target.model,
        "PI_FRONTIER_NO_TOOLS": "1",
        "LOCALGAUGE_FRONTIER_BUDGET_FILE": str(budget_file),
        "LOCALGAUGE_FRONTIER_BUDGET_LIMIT": str(budget_limit),
    })
    if target.max_requests is not None:
        environment.update(budget_environment(budget_file, budget_limit, budget_role, target.max_requests))
    command = [
        str(REPO_ROOT / "profiles" / target.profile / target.profile),
        "--mode", "json", "--thinking", "medium", "--no-context-files", "-p", prompt,
    ]
    started = time.monotonic()
    process: subprocess.Popen[str] | None = None
    timed_out = False
    try:
        process = subprocess.Popen(
            command,
            cwd=workspace,
            env=environment,
            text=True,
            stdin=subprocess.DEVNULL,  # `pi -p` reads stdin to EOF before its first request.
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            stdout, stderr = _stop_process(process)
    finally:
        _stop_process(process)
    elapsed = time.monotonic() - started
    metrics = extract_pi_metrics(_read_events_from_text(stdout), elapsed_wall_seconds=elapsed)
    if timed_out:
        metrics["errors"].append("timeout")
        metrics["needed_intervention"] = True
    if process is not None and process.returncode not in (0, None):
        metrics["errors"].append(f"pi_exit_{process.returncode}")
        metrics["needed_intervention"] = True
    after_state = strict_budget(budget_file, budget_role) if target.max_requests is not None else _budget_state(budget_file)
    after = after_state["requests"]
    connection_latched = after_state["connection_failure"]
    requests_used = after - before
    if after_state["blocked_attempts"] > before_state["blocked_attempts"]:
        kind = "connection_latched" if connection_latched else "request_cap"
        return HostedPhase(role, "", metrics, round(elapsed, 3), max(0, requests_used),
                           "frontier request budget exhausted", kind)
    if requests_used < 1:
        kind = "timeout" if timed_out else "connection_latched" if connection_latched else None
        return HostedPhase(role, "", metrics, round(elapsed, 3), 0,
                           "hosted transport did not reserve a completion request", kind)
    aborted = kind = None
    if connection_latched or _has_connection_error(metrics, stderr):
        aborted = "Copilot connection error; no further hosted requests"
        kind = "connection_latched" if connection_latched else "connection_failure"
    elif timed_out:
        aborted, kind = "hosted phase timed out", "timeout"
    return HostedPhase(role, str(metrics.get("final_text") or ""), metrics, round(elapsed, 3), requests_used, aborted, kind)


def _check_handoff(value: Any, responses: Mapping[str, HostedExecutor], *, stage: PrivacyStage,
                   fields: dict[str, PrivacyStage] | None = None) -> None:
    if responses:
        # Every binding in a text-role route shares the same in-memory marker set.
        next(iter(responses.values())).check_output(value, stage=stage, fields=fields)
        if responses.keys() & {"planner", "reviewer"}:
            for binding in responses.values():
                binding.check_model_name(value, stage=stage, fields=fields)


def _run_tool_free(*, responses: Mapping[str, HostedExecutor], **kwargs: Any) -> HostedPhase:
    stage = kwargs["role"]
    _check_handoff(kwargs["prompt"], responses, stage=PrivacyStage.REQUEST)
    target = kwargs["target"]
    if target.profile != HOSTED_TEXT_PROFILE:
        return _run_hosted_phase(**kwargs)
    binding = responses[_STAGE_ROLE[stage]]
    if target.tool_mode != "none" or target.model != binding.model:
        raise ValueError("tool-free phase requires its approved binding and no tools")
    timeout = kwargs["timeout_seconds"] if kwargs["timeout_seconds"] is not None else target.timeout_seconds
    assert target.max_tokens is not None

    def phase(text: str, tokens: dict[str, Any], elapsed: float, aborted=None, kind=None, stream_stop=None) -> HostedPhase:
        return HostedPhase(stage, text, {**tokens, "tool_calls": 0, "tool_errors": 0},
                           elapsed, tokens["requests"], aborted, kind, stream_stop)

    try:
        worker = run_hosted_text(kwargs["prompt"], hosted=binding, timeout_seconds=timeout, max_tokens=target.max_tokens)
    except HostedWorkerStop as error:
        return phase("", error.tokens, error.wall_seconds, str(error), error.kind, error.stream_stop)
    _check_handoff(worker["final_text"], responses, stage=PrivacyStage.WORKER_SUMMARY)
    return phase(worker["final_text"], worker["tokens"], worker["elapsed_wall_seconds"])


def _read_events_from_text(text: str) -> list[Any]:
    return [line for line in text.splitlines() if line]


def _prepare_task(fixture: Path, cache_dir: Path, run_root: Path) -> HybridTask:
    spec = load_runner_task(fixture)
    destination = run_root / "baseline"
    if isinstance(spec, RealTaskManifest):
        prepared = prepare_real_attempt(spec, cache_dir / "sources", destination, cache_only=True)
        module_cache = cache_dir / "go-mod"
        return HybridTask(fixture, spec, prepared, destination, module_cache)
    prepare_attempt(fixture, destination)
    return HybridTask(fixture, spec, None, destination, None)


def _task_paths(task: HybridTask) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    if isinstance(task.spec, RealTaskManifest):
        return task.spec.paths.allowed, task.spec.paths.protected, task.spec.runtime.commands[0]
    return task.spec.allowed_paths, task.spec.test_paths, task.spec.test_command


def _context_paths(task: HybridTask) -> list[str]:
    allowed, protected, _ = _task_paths(task)
    candidates = [*allowed, *protected]
    if isinstance(task.spec, FixtureSpec):
        candidates = ["TASK.md", *candidates]
    for name in ("go.mod", "go.sum"):
        if (task.root / name).is_file():
            candidates.append(name)
    return [
        relative
        for relative in dict.fromkeys(candidates)
        if (task.root / relative).exists()
    ]


def _task_prompt(task: HybridTask) -> str:
    return task.spec.prompt if isinstance(task.spec, RealTaskManifest) else task.spec.task


def _commit_submission(root: Path) -> None:
    subprocess.run(["git", "add", "-A", "-f", "--"], cwd=root, env=_git_environment(), check=True)
    staged = subprocess.run(
        ["git", "diff", "--cached", "--quiet", "--"], cwd=root, env=_git_environment(), check=False,
    )
    if staged.returncode == 0:
        return
    if staged.returncode != 1:
        raise RuntimeError(f"cannot inspect staged continuation diff: {staged.returncode}")
    subprocess.run(
        ["git", "commit", "--no-gpg-sign", "-qm", "hybrid continuation"],
        cwd=root,
        env=_git_environment(),
        check=True,
    )


def _verify(task: HybridTask, root: Path, executions: Sequence[Mapping[str, Any]], state_parent: Path) -> dict[str, Any]:
    result = verify_submission(
        task.spec, root, state_parent,
        prepared=task.prepared, module_cache=task.module_cache, tool_executions=executions,
    )
    if isinstance(task.spec, RealTaskManifest):
        result["portable_diff"] = _safe_diff(task.root, root, state_parent / "diff-tree")
    return result


def _local_delegate(
    task: HybridTask,
    *,
    source_root: Path,
    task_text: str,
    plan: str | None,
    scratch_dir: Path,
    timeout_seconds: int | None,
    target: RouteRole,
    hosted_executor: HostedExecutor | None = None,
    responses: Mapping[str, HostedExecutor] | None = None,
) -> dict[str, Any]:
    allowed, _, command = _task_paths(task)
    solver_commands = task.spec.runtime.solver_commands if isinstance(task.spec, RealTaskManifest) else None
    if hosted_executor is not None:
        context = collect_host_context(
            source_root, _context_paths(task), denylist_path=hosted_executor.denylist,
            baseline_root=task.root if source_root != task.root else None,
        )
        task_text = f"{task_text}\n\nRepository context:\n{context}"
    if responses:
        _check_handoff({"task": task_text, "plan": plan}, responses, stage=PrivacyStage.DELEGATION)
    assert target.max_tokens is not None  # Required for the executor by the route loader.
    request = DelegationRequest(
        repo=source_root,
        task=task_text,
        plan=plan,
        allowed_paths=allowed,
        test_command=solver_commands[0] if solver_commands else command,
        solver_commands=solver_commands,
        timeout_seconds=target.timeout_seconds if timeout_seconds is None else timeout_seconds,
        profile=target.profile,
        model=target.model,
        max_tokens=target.max_tokens,
        module_cache=task.module_cache,
        # Continuations still use the original task's dependency declarations.
        solver_dependency_root=task.root if isinstance(task.spec, RealTaskManifest) else None,
        scratch_dir=scratch_dir,
    )
    if hosted_executor is not None:
        return delegate(request, hosted_executor=hosted_executor)
    return delegate(request)


def _phase_result(phase: HostedPhase) -> dict[str, Any]:
    metrics = phase.metrics
    return {
        "role": phase.role,
        "text": phase.final_text,
        "wall_seconds": phase.elapsed_wall_seconds,
        "requests_used": phase.requests_used,
        "input_tokens": metrics.get("input_tokens"),
        "output_tokens": metrics.get("output_tokens"),
        "reasoning_tokens": metrics.get("reasoning_tokens"),
        "cache_read_tokens": metrics.get("cache_read_tokens"),
        "usage_partial": bool(phase.aborted) or metrics.get("usage_partial", False) or
                         ("requests" in metrics and (metrics["requests"] or 0) != phase.requests_used),
        **({"usage_by_request": metrics["usage_by_request"]} if "usage_by_request" in metrics else {}),
        "tool_calls": metrics.get("tool_calls"),
        "tool_errors": metrics.get("tool_errors"),
        "aborted": phase.aborted,
    }


def _hosted_token_metrics(phases: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    by_role: dict[str, Any] = {}
    for role in dict.fromkeys(role for role, _ in phases):
        parts = [tokens for name, tokens in phases if name == role]
        by_role[role] = {**sum_token_fields(parts, (*TOKEN_FIELDS, "requests")),
                         "usage_partial": any(part["usage_partial"] for part in parts)}
        if any("usage_by_request" in part for part in parts):
            by_role[role]["usage_by_request"] = [usage for part in parts for usage in part.get("usage_by_request", ())]
    return {**sum_token_fields(list(by_role.values())), "tokens_by_role": by_role,
            "usage_partial": any(tokens["usage_partial"] for tokens in by_role.values())}


def _phase_tokens(phase: dict[str, Any]) -> dict[str, Any]:
    return {**{field: phase[field] for field in TOKEN_FIELDS}, "requests": phase["requests_used"],
            **({"usage_by_request": phase["usage_by_request"]} if "usage_by_request" in phase else {}),
            "usage_partial": phase["usage_partial"] or any(phase[field] is None
                                                          for field in ("input_tokens", "output_tokens"))}


class _StageTrace:
    """Keep phase telemetry independently of the route's verdict and token aggregation."""

    def __init__(self, *, stream_diagnostics: bool = True):
        self.stream_diagnostics = stream_diagnostics
        self.stages: dict[str, dict[str, Any]] = {}
        self.stop: dict[str, Any] | None = None

    def note(self, stage: str, wall_seconds: float | None, tokens: dict[str, Any],
             kind: str | None = None, http_status: int | None = None,
             stream_stop: dict[str, Any] | None = None) -> None:
        role = _STAGE_ROLE[stage]
        self.stages[stage] = {"role": role, "wall_seconds": wall_seconds, "tokens": tokens}
        if kind:
            self.stop = {"role": role, "stage": stage, "kind": kind}
            if http_status is not None:
                self.stop["http_status"] = http_status
            if self.stream_diagnostics and stream_stop is not None:
                self.stop["stream"] = stream_stop

    def call(self, stage: str, operation, **kwargs):
        try:
            result = operation(**kwargs)
        except HostedProviderFailure as error:
            self.note(stage, error.wall_seconds, error.tokens, error.kind, error.http_status, error.stream_stop)
            raise
        if isinstance(result, HostedPhase):
            self.note(stage, result.elapsed_wall_seconds, _phase_tokens(_phase_result(result)), result.stop_kind,
                      stream_stop=result.stream_stop)
        else:
            self.note(stage, result.get("worker_wall_time_seconds"), result.get("tokens") or {}, result.get("worker_stop"))
        return result

    def attach(self, row: dict[str, Any], *, connection_latched: bool) -> None:
        row["stages"] = self.stages
        if self.stop:
            row["stop"] = {**self.stop, "connection_failure_latched": connection_latched}


def _attach_hosted_token_metrics(row: dict[str, Any]) -> None:
    phases = []
    if hosted := row.get("hosted"):
        role = "planner" if hosted["role"] == "plan" else "reviewer"
        phases.append((role, _phase_tokens(hosted)))
    for key in ("executor", "fix"):
        execution = row.get(key) or {}
        tokens = execution.get("tokens") or {}
        if "usage_by_request" in tokens:
            phases.append(("executor", tokens))
        elif execution.get("status") == "error":
            phases.append(("executor", {**sum_token_fields([]), "requests": tokens.get("requests"),
                                       "usage_partial": True}))
    if phases:
        row["metrics"] = _hosted_token_metrics(phases)


def _run_mode_a(
    task: HybridTask,
    run_root: Path,
    *,
    route: Route,
    scratch_dir: Path,
    budget_file: Path,
    budget_limit: int,
    denylist_path: Path | None,
    timeout_seconds: int | None,
    hosted_executor: HostedExecutor | None = None,
    trace: _StageTrace,
    responses: Mapping[str, HostedExecutor],
) -> dict[str, Any]:
    planner, executor = route.steps
    context = collect_host_context(task.root, _context_paths(task), denylist_path=denylist_path)
    plan_prompt = (
        f"Task:\n{_task_prompt(task)}\n\nRepository context:\n{context}\n\n"
        "Write a short implementation plan only. Do not edit files. Return plain text steps."
    )
    plan = trace.call(
        "plan", _run_tool_free, role="plan", responses=responses,
        prompt=plan_prompt,
        workspace=task.root,
        state_parent=run_root,
        budget_file=budget_file,
        budget_limit=budget_limit,
        timeout_seconds=timeout_seconds,
        target=planner,
        denylist_path=denylist_path,
    )
    if plan.aborted:
        return {"mode": "A", "aborted": plan.aborted, "hosted": _phase_result(plan)}
    return _execute_once(
        task, run_root, mode=route.mode, plan=plan, scratch_dir=scratch_dir,
        timeout_seconds=timeout_seconds, target=executor, hosted_executor=hosted_executor, trace=trace, responses=responses,
    )


def _run_implement(
    task: HybridTask, run_root: Path, *, route: Route, scratch_dir: Path,
    timeout_seconds: int | None, hosted_executor: HostedExecutor | None, trace: _StageTrace,
    responses: Mapping[str, HostedExecutor], **_unused: Any,
) -> dict[str, Any]:
    return _execute_once(
        task, run_root, mode=route.mode, plan=None, scratch_dir=scratch_dir,
        timeout_seconds=timeout_seconds, target=route.roles["executor"], hosted_executor=hosted_executor, trace=trace,
        responses=responses,
    )


def _execute_once(
    task: HybridTask, run_root: Path, *, mode: str, plan: HostedPhase | None, scratch_dir: Path,
    timeout_seconds: int | None, target: RouteRole, hosted_executor: HostedExecutor | None, trace: _StageTrace,
    responses: Mapping[str, HostedExecutor],
) -> dict[str, Any]:
    execution = trace.call(
        "execute", _local_delegate, task=task, source_root=task.root, task_text=_task_prompt(task),
        plan=plan.final_text if plan else None, scratch_dir=scratch_dir, timeout_seconds=timeout_seconds,
        target=target, hosted_executor=hosted_executor, responses=responses,
    )
    executor_key = "executor" if hosted_executor is not None else "local"
    hosted = _phase_result(plan) if plan else None
    if hosted_executor is not None and execution.get("status") == "error":
        return {"mode": mode, "pass": False, executor_key: execution, "hosted": hosted, "aborted": execution["error"]}
    replay = run_root / f"{mode.lower()}-replay"
    try:
        replay_submission(task.root, str(execution.get("diff") or ""), replay)
        verification = _verify(task, replay, execution.get("worker_tool_executions") or (), run_root / f"{mode.lower()}-verify")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        verification = {"pass": False, "failing_criteria": [f"replay_or_verification_error:{type(error).__name__}"]}
    return {
        "mode": mode,
        "pass": bool(verification.get("pass")),
        executor_key: execution,
        "hosted": hosted,
        "verification": verification,
        "aborted": None,
    }


def _run_mode_b(
    task: HybridTask,
    run_root: Path,
    *,
    route: Route,
    scratch_dir: Path,
    budget_file: Path,
    budget_limit: int,
    denylist_path: Path | None,
    timeout_seconds: int | None,
    hosted_executor: HostedExecutor | None = None,
    trace: _StageTrace | None = None,
    responses: Mapping[str, HostedExecutor] | None = None,
) -> dict[str, Any]:
    trace = trace if trace is not None else _StageTrace()
    responses = responses or ({"executor": hosted_executor} if hosted_executor else {})
    executor, reviewer, fix_target = route.steps
    executor_key = "executor" if hosted_executor is not None else "local"
    initial = trace.call(
        "execute", _local_delegate, task=task,
        source_root=task.root,
        task_text=_task_prompt(task),
        plan=None,
        scratch_dir=scratch_dir,
        timeout_seconds=timeout_seconds,
        target=executor,
        hosted_executor=hosted_executor, responses=responses,
    )
    if hosted_executor is not None and initial.get("status") == "error":
        return {"mode": "B", "pass": False, executor_key: initial, "hosted": None, "aborted": initial["error"]}
    initial_root = run_root / "b-initial"
    replay_submission(task.root, str(initial.get("diff") or ""), initial_root)
    initial_verification = _verify(
        task,
        initial_root,
        initial.get("worker_tool_executions") or (),
        run_root / "b-initial-verify",
    )
    if not bool((initial.get("scope") or {}).get("within_allowed_paths")):
        return {"mode": "B", "pass": False, executor_key: initial, "hosted": None,
                "verification": initial_verification,
                "aborted": "initial delegation scope failed; hosted review refused"}
    submission_diff = str(initial.get("diff") or "")
    if submission_diff.startswith("localgauge-diff-base64-v1:") or "GIT binary patch" in submission_diff:
        return {
            "mode": "B", "pass": False, executor_key: initial, "hosted": None,
            "verification": initial_verification,
            "aborted": "binary diff refused for hosted privacy review", "fix": None,
            "privacy_refusal": PrivacyRefusal(PrivacyStage.DIFF, PrivacyRule.BINARY_DIFF).codes,
        }
    review_evidence = {
        "task": _task_prompt(task),
        "diff": submission_diff,
        "worker_tests": initial.get("worker_test_runs") or [],
        "independent_tests": initial.get("independent_tests") or {},
        "acceptance": _review_acceptance_evidence(initial_verification),
    }
    evidence_fields = {"diff": PrivacyStage.DIFF, "independent_tests": PrivacyStage.VERIFIER_OUTPUT,
                       "acceptance": PrivacyStage.VERIFIER_OUTPUT, "worker_tests": PrivacyStage.WORKER_SUMMARY}
    if responses:
        _check_handoff(review_evidence, responses, stage=PrivacyStage.REQUEST, fields=evidence_fields)
    else:
        scan_document(review_evidence, denylist_path, stage=PrivacyStage.REQUEST, fields=evidence_fields)
    review_input = json.dumps(review_evidence, sort_keys=True)
    worker_label = "hosted executor" if hosted_executor is not None else "local worker"
    review_prompt = (
        f"Review the following {worker_label} submission without editing anything. "
        "Return exactly one JSON object with schema_version 1 and a findings array. "
        "Each finding must contain path, line, why, and suggested_fix. Only report actionable "
        "findings inside the task's allowed paths; use an empty findings array when none remain.\n\n"
        + review_input
    )
    review = trace.call(
        "review", _run_tool_free, role="review", responses=responses,
        prompt=review_prompt,
        workspace=initial_root,
        state_parent=run_root,
        budget_file=budget_file,
        budget_limit=budget_limit,
        timeout_seconds=timeout_seconds,
        target=reviewer,
        denylist_path=denylist_path,
    )
    if review.aborted:
        return {
            "mode": "B",
            "pass": bool(initial_verification.get("pass")),
            executor_key: initial,
            "hosted": _phase_result(review),
            "verification": initial_verification,
            "aborted": review.aborted,
        }
    allowed, _, _ = _task_paths(task)
    try:
        findings = parse_review_findings(review.final_text, allowed, responses=responses)
    except PrivacyRefusal:
        raise
    except ValueError as error:
        return {
            "mode": "B",
            "pass": bool(initial_verification.get("pass")),
            executor_key: initial,
            "hosted": _phase_result(review),
            "verification": initial_verification,
            "aborted": f"hosted review output rejected: {error}",
            "fix": None,
        }
    if not findings:
        return {
            "mode": "B",
            "pass": bool(initial_verification.get("pass")),
            executor_key: initial,
            "hosted": _phase_result(review),
            "verification": initial_verification,
            "aborted": None,
            "fix": None,
        }
    _commit_submission(initial_root)
    fix_prompt = (
        f"{_task_prompt(task)}\n\nA read-only reviewer found these issues in your prior submission. "
        "Apply at most one bounded correction pass.\n\n"
        + json.dumps(findings, indent=2, sort_keys=True)
    )
    fix = trace.call(
        "fix", _local_delegate, task=task, source_root=initial_root, task_text=fix_prompt, plan=None,
        scratch_dir=scratch_dir, timeout_seconds=timeout_seconds, target=fix_target, hosted_executor=hosted_executor, responses=responses,
    )
    if hosted_executor is not None and fix.get("status") == "error":
        return {"mode": "B", "pass": False, executor_key: initial, "hosted": _phase_result(review),
                "fix": fix, "aborted": fix["error"]}
    final_root = run_root / "b-final"
    replay_submission(initial_root, str(fix.get("diff") or ""), final_root)
    combined_events = [*(initial.get("worker_tool_executions") or ()), *(fix.get("worker_tool_executions") or ())]
    final_verification = _verify(task, final_root, combined_events, run_root / "b-final-verify")
    return {
        "mode": "B",
        "pass": bool(final_verification.get("pass")),
        executor_key: initial,
        "hosted": _phase_result(review),
        "fix": fix,
        "verification": final_verification,
        "aborted": None,
    }


def _durable_write_json(path: Path, document: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(document, stream, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def prepare_route_bindings(
    route: Route, *, budget_file: Path, budget_limit: int, denylist: Path | None,
    shared_markers: set[str] | None = None, private_model_names: tuple[str, ...] = (),
    timeout_seconds: int | None = None,
) -> dict[str, HostedExecutor]:
    """Resolve every Responses role of a route before any task work. Shared with `delegate --escalate`."""
    responses = {}
    for role, target in route.roles.items():
        if target.profile in RESPONSES_PROFILES:
            responses[role] = prepare_hosted_executor(
                model=target.model, credential_ref=target.credential_ref, max_requests=target.max_requests,
                budget_file=budget_file, budget_limit=budget_limit, denylist=denylist,
                approval=route.external_approvals.get(role), role=role, shared_markers=shared_markers,
                private_model_names=private_model_names,
            )
            if shared_markers is not None:
                # Reject a binding that cannot fit the worker pipe before any phase runs.
                assert target.max_tokens is not None
                binding_envelope(responses[role], timeout_seconds or target.timeout_seconds, target.max_tokens)
    return responses


def run(args: argparse.Namespace) -> int:
    manifest = getattr(args, "route", None)
    route = load_route(manifest) if manifest is not None else load_builtin_route(args.mode)
    route_identity = {"id": route.id, "sha256": route.sha256}
    phase_role = route.roles.get("planner") or route.roles.get("reviewer")
    frontier_model = phase_role.model if phase_role else None
    executor = route.roles["executor"]
    local_model = executor.model if executor.endpoint_class == "local" else None
    if args.frontier_model is not None and args.frontier_model != frontier_model:
        if not phase_role:
            raise ValueError("--frontier-model requires a planner or reviewer")
        if phase_role.profile == HOSTED_TEXT_PROFILE:
            raise ValueError("frontier model must match the approved route model")
        raise ValueError(f"frontier model must be {frontier_model}")
    if args.local_model is not None and args.local_model != local_model:
        raise ValueError("--local-model is not applicable to the hosted executor" if local_model is None
                         else f"local model must be {local_model}")
    budget_limit = args.budget_limit if args.budget_limit is not None else route.hosted_request_budget
    task_set_path = getattr(args, "task_set", None)
    task_set = load_task_set(task_set_path, REPO_ROOT) if task_set_path is not None else None
    if task_set is not None:
        fixtures = (task_set.select(args.task),) if args.task is not None else task_set.fixtures
    else:
        fixtures = [Path(path) for path in load_frontier_subset(SUBSET_PATH)]
        if args.task:
            fixtures = [fixture for fixture in fixtures if fixture.name == args.task or fixture.parent.name == args.task]
            if len(fixtures) != 1:
                raise ValueError(f"task is not in the approved fixed subset: {args.task}")
    output_dir = args.output_dir.resolve()
    scratch_dir = args.scratch_dir.resolve()
    scratch_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = args.cache_dir.resolve()
    budget_file = args.budget_file.resolve()
    if not budget_file.exists():
        raise ValueError(f"hosted budget state is missing: {budget_file}")
    capped = {name: role.max_requests for name, role in route.roles.items() if role.max_requests is not None}
    if capped:
        if not positive_limit(budget_limit) or not all(positive_limit(limit) for limit in capped.values()):
            raise ValueError("hosted route requires positive request caps")
        initial_requests = strict_budget(budget_file, *capped)["requests"]
    else:
        initial_requests, _ = _budget_requests(budget_file)
    shared_markers = None
    private_model_names = ()
    if phase_role and phase_role.profile == HOSTED_TEXT_PROFILE:
        shared_markers = set()
        private_model_names = tuple(approval.target.model.split("/", 1)[1]
                                    for approval in route.external_approvals.values() if approval.target.public_alias)
        if args.timeout_seconds is not None and not 1 <= args.timeout_seconds <= MAX_TEXT_TIMEOUT:
            raise ValueError("--timeout-seconds is out of range for a hosted text role")
    responses = prepare_route_bindings(
        route, budget_file=budget_file, budget_limit=budget_limit, denylist=args.denylist,
        shared_markers=shared_markers, private_model_names=private_model_names, timeout_seconds=args.timeout_seconds,
    )
    hosted_executor = responses.get("executor")
    roles = {name: {"endpoint_class": target.endpoint_class,
                    "model": responses[name].record_model if name in responses else target.model}
             for name, target in route.roles.items()}
    record_model = roles["executor"]["model"]
    approval_provenance = route.approval_provenance()
    document: dict[str, Any] = {
        "schema_version": 2,
        "record_type": "hybrid_comparison",
        "mode": route.mode,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "finished_at": None,
        **({"frontier_model": roles["planner" if route.mode == "A" else "reviewer"]["model"]} if phase_role else {}),
        **({"local_model": local_model} if local_model is not None else {"model": record_model, "profile": executor.profile}),
        **({"external_approved_targets": approval_provenance} if approval_provenance else {}),
        "hosted_requests_before": initial_requests,
        "tasks": [],
        "aborted": None,
    }
    name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + f"-{uuid.uuid4().hex[:8]}-hybrid-{route.mode.lower()}"
    output_path = output_dir / f"{name}.json"

    def checked_record(source: Mapping[str, Any]) -> dict[str, Any]:
        record = adapt_result(
            source, output_path, evidence="measured", route=route_identity, roles=roles,
            task_set=task_set.identity if task_set is not None else None,
            server_command=getattr(args, "server_command", None) if hosted_executor is None else None,
            machine_id=getattr(args, "machine_id", None), use_reference_launch=hosted_executor is None,
        )
        for binding in responses.values():
            binding.check_record(record, writer_timestamps=True)
        return record

    def save() -> None:
        _durable_write_json(output_path, checked_record(document))

    def refused_row(index: int, error: PrivacyRefusal) -> dict[str, Any]:
        # The original task name may itself have failed the scan.
        return {"task": f"task-{index + 1}", "mode": route.mode, "pass": False,
                "aborted": "hosted evidence refused by privacy check", "privacy_refusal": error.codes}

    def transport_fields(error: HostedProviderFailure) -> dict[str, Any]:
        fields = {"transport_failure": error.kind, "retryable_later": error.retryable_later}
        if error.http_status is not None:
            fields["http_status"] = error.http_status
        return fields

    def provider_row(index: int, error: HostedProviderFailure, trace: _StageTrace, *, latched: bool) -> dict[str, Any]:
        row = {"task": f"task-{index + 1}", "mode": route.mode, "pass": None, "aborted": str(error),
               **transport_fields(error)}
        phases = []
        for stage, phase in trace.stages.items():
            role, tokens = phase["role"], phase["tokens"]
            if role == "executor":
                if hosted_executor is None:
                    continue
                key = "fix" if stage == "fix" else "executor"
                row[key] = {"tokens": tokens, "worker_wall_time_seconds": phase["wall_seconds"]}
            phases.append((role, tokens))
        row["metrics"] = _hosted_token_metrics(phases)
        trace.attach(row, connection_latched=latched)
        return row

    stream_diagnostics = True
    if responses:
        # Check fixed terminal records before spending requests, with the same scan as save().
        # A policy that forbids required metadata (including a fixed refusal diagnostic)
        # must stop before any work; do not exempt matching text from the privacy policy.
        metadata = {**document, "finished_at": document["started_at"],
                    "hosted_requests_after": initial_requests, "hosted_requests_used": 0,
                    "connection_failure_latched": False}
        fallback = PrivacyRefusal(PrivacyStage.SAVED_RECORD, PrivacyRule.SCAN_FAILED)
        rows = [refused_row(i, fallback) for i in range(len(fixtures))]
        try:
            checked_record({**metadata, "tasks": rows, "aborted": rows[0]["aborted"]})
            for stage, rule in [*((stage, 1) for stage in PrivacyStage),
                                *((PrivacyStage.REQUEST, rule) for rule in PrivacyRule)]:
                checked_record({**metadata, "tasks": [refused_row(0, PrivacyRefusal(stage, rule))],
                                "aborted": rows[0]["aborted"]})
            for kind in PROVIDER_STOPS:
                status = {"rate_limited": 429, "auth_rejected": 401, "provider_error": 500}.get(kind)
                error = HostedProviderFailure(kind, http_status=status)
                trace = _StageTrace()
                for stage in {"A": ("plan", "execute"), "B": ("execute", "review", "fix"), "implement": ("execute",)}[route.mode]:
                    trace.note(stage, 0.0, error.tokens, kind, status)
                failure = provider_row(0, error, trace, latched=kind in {"auth_rejected", "connection_failure"})
                checked_record({**metadata, "tasks": [failure], "aborted": failure["aborted"],
                                **transport_fields(error)})
        except PrivacyRefusal as error:
            raise PrivacyRefusal(error.stage, error.rule, preflight=True) from None
        # Optional stream telemetry never makes an otherwise recordable run unavailable.
        # Exercise each string and key under the same policy as the eventual record.
        sample = {"request_ordinal": 1, "elapsed_ms": 0, "fetch_elapsed_ms": 0,
                  "body_elapsed_ms": 0, "terminal_seen": False, "family": None, "match_source": None}
        diagnostics = [{**sample, "reason": reason} for reasons in STREAM_REASONS.values() for reason in reasons]
        diagnostics += [{**sample, "reason": "provider_event", "family": family, "match_source": source}
                        for family, source in zip((*STREAM_FAMILIES, "http", None),
                                                  (*STREAM_RATE_SOURCES, "other", "http_status", None))]
        try:
            checked_record({**metadata, "tasks": [{**rows[0], "stop": {"stream": item}} for item in diagnostics]})
        except PrivacyRefusal:
            stream_diagnostics = False

    run_route = {"A": _run_mode_a, "B": _run_mode_b, "implement": _run_implement}[route.mode]
    for fixture in fixtures:
        run_root = Path(tempfile.mkdtemp(prefix=f"hybrid-{fixture.name}-", dir=scratch_dir))
        try:
            task = _prepare_task(fixture if fixture.is_absolute() else REPO_ROOT / fixture, cache_dir, run_root)
            trace = _StageTrace(stream_diagnostics=stream_diagnostics)
            common = {
                "route": route,
                "trace": trace,
                "scratch_dir": scratch_dir,
                "budget_file": budget_file,
                "budget_limit": budget_limit,
                "denylist_path": args.denylist,
                "timeout_seconds": args.timeout_seconds,
                "hosted_executor": hosted_executor,
                "responses": responses,
            }
            row_index = len(document["tasks"])
            try:
                row = run_route(task, run_root, **common)
                if responses:
                    verification = row.get("verification") or {}
                    if _opaque_diff(verification.get("portable_diff") or ""):
                        raise PrivacyRefusal(PrivacyStage.DIFF, PrivacyRule.BINARY_DIFF)
                    _attach_hosted_token_metrics(row)
                    # Mutant labels come from the task, not the verification schema.
                    category = verification.get("category") or {}
                    for binding in responses.values():
                        binding.check_model_name(list(category.get("commands_on_mutants") or {}),
                                                 stage=PrivacyStage.VERIFIER_OUTPUT)
                trace.attach(row, connection_latched=bool(trace.stop and _budget_state(budget_file)["connection_failure"]))
                row["task"] = task.spec.name
                document["tasks"].append(row)
                try:
                    save()
                except PrivacyRefusal:
                    if "stream" not in (row.get("stop") or {}):
                        raise
                    del row["stop"]["stream"]
                    save()
            except HostedProviderFailure as error:
                row = provider_row(row_index, error, trace, latched=_budget_state(budget_file)["connection_failure"])
                document["tasks"].append(row)
                document.update(transport_fields(error))
                if "stream" in row.get("stop", {}):
                    try:
                        checked_record(document)
                    except PrivacyRefusal:
                        # A refreshed binding may refuse metadata that passed preflight.
                        # The final write still checks the entire record.
                        del row["stop"]["stream"]
            except PrivacyRefusal as error:
                if not responses:
                    raise
                row = refused_row(row_index, error)
                document["tasks"][row_index:] = [row]
                save()
                print(error.diagnostic, file=sys.stderr)
            if row.get("aborted"):
                document["aborted"] = row["aborted"]
                break
        finally:
            shutil.rmtree(run_root, ignore_errors=True)
    if capped:
        final_budget = strict_budget(budget_file, *capped)
        requests_after, latched = final_budget["requests"], final_budget["connection_failure"]
        if requests_after < initial_requests:
            raise ValueError("hosted budget ledger request count went backwards")
    else:
        requests_after, latched = _budget_requests(budget_file)
    document["finished_at"] = datetime.now(timezone.utc).isoformat()
    document["hosted_requests_after"] = requests_after
    document["hosted_requests_used"] = requests_after - initial_requests
    document["connection_failure_latched"] = latched
    save()
    print(output_path)
    return 2 if document.get("aborted") else 0


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    route = result.add_mutually_exclusive_group(required=True)
    route.add_argument("--mode", choices=ROUTE_SELECTORS)
    route.add_argument("--route", type=Path, help="Path to a version 1 route manifest")
    result.add_argument("--task-set", type=Path, help="Path to a named task set (default: fixed frontier subset)")
    result.add_argument("--task", help="Run only this task name from the selected set")
    result.add_argument("--cache-dir", type=Path, required=True)
    result.add_argument("--scratch-dir", type=Path, required=True)
    result.add_argument("--output-dir", type=Path, default=REPO_ROOT / "results")
    result.add_argument("--budget-file", type=Path, required=True)
    result.add_argument("--budget-limit", type=int, help="Override the route's total hosted request budget")
    result.add_argument("--denylist", type=Path)
    result.add_argument("--frontier-model", help="If supplied, must match the route's hosted model")
    result.add_argument("--local-model", help="If supplied, must match the route's executor model")
    result.add_argument("--timeout-seconds", type=int, help="Override the timeout for every role")
    result.add_argument("--server-command", help="Optional exact local inference-server launch command")
    result.add_argument("--machine-id", help="Machine id from scripts/probe_machine.py")
    return result


def main() -> int:
    args = parser().parse_args()
    if args.budget_limit is not None and args.budget_limit < 1:
        parser().error("--budget-limit must be positive")
    if args.timeout_seconds is not None and args.timeout_seconds < 1:
        parser().error("--timeout-seconds must be positive")
    try:
        return run(args)
    except PrivacyRefusal as error:
        print(error.diagnostic, file=sys.stderr)
        return 2
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, json.JSONDecodeError) as error:
        print(f"hybrid run stopped: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
