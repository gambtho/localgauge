#!/usr/bin/env python3
"""Delegate one bounded repository task to an isolated local Pi worker."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import tarfile
import tempfile
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse

from bench.capture import parse_capture
from bench.profile import extract_max_tokens
from evals.capture_proxy import RecordingProxy
from evals.run_task import (
    _proxy_socket_path,
    attempt_artifact_paths,
    ensure_slot_available,
    parse_pi_events,
    result_metrics,
    server_metadata,
    wait_for_slot_idle,
)
from evals.sandbox import SandboxPaths, build_bwrap_command
from evals.task import snapshot_tree

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LOCAL_MODEL = "caveman-so/caveling-2-mini-GGUF:Q4_K_M"
TEST_COMMAND_MARKERS = ("go test", "pytest", "python3 -m unittest", "python -m unittest")


@dataclass(frozen=True)
class DelegationRequest:
    repo: str | Path
    task: str
    allowed_paths: tuple[str, ...]
    test_command: tuple[str, ...]
    timeout_seconds: int
    profile: str = "pi-local"
    ref: str | None = None
    plan: str | None = None
    base_url: str = "http://127.0.0.1:8080/v1"
    model: str = DEFAULT_LOCAL_MODEL
    context_window: int | None = None
    max_tokens: int = 8192
    module_cache: Path | None = None
    scratch_dir: Path = Path(tempfile.gettempdir())


@dataclass(frozen=True)
class PreparedRepository:
    root: Path
    ref: str
    snapshot: dict[str, str]


WorkerRunner = Callable[[Path, str, DelegationRequest], dict[str, Any]]


def _git_environment() -> dict[str, str]:
    environment = os.environ.copy()
    for name in list(environment):
        if name.startswith("GIT_"):
            environment.pop(name)
    environment.update({
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_PAGER": "cat",
    })
    return environment


def _is_git_url(value: str) -> bool:
    parsed = urlparse(value)
    return bool(parsed.scheme) or value.startswith("git@")


def _validate_public_git_url(value: str) -> None:
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Git URL must use public HTTPS without embedded credentials")
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith((".localhost", ".local")):
        raise ValueError("Git URL must use a public HTTPS host")
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)}
    except socket.gaierror as error:
        raise ValueError(f"Git URL host could not be resolved: {host}") from error
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global:
            raise ValueError("Git URL must use a public HTTPS host")


def _relative_path(value: str, label: str = "allowed path") -> str:
    if not value or not isinstance(value, str):
        raise ValueError(f"{label} must be a non-empty string")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or path.as_posix() in {"", "."}:
        raise ValueError(f"{label} must be a repository-relative path: {value}")
    return path.as_posix()


def _run_git(arguments: Sequence[str], *, cwd: Path | None = None) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=cwd,
        env=_git_environment(),
        text=True,
        capture_output=True,
        check=True,
    )
    return completed.stdout.strip()


def _extract_git_archive(archive: bytes, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=False)
    with tarfile.open(fileobj=BytesIO(archive), mode="r:") as files:
        for member in files:
            if member.name.startswith("/") or ".." in Path(member.name).parts:
                raise ValueError(f"archive contains unsafe path: {member.name}")
            if member.issym() and Path(member.linkname).is_absolute():
                raise ValueError(f"archive contains unsafe symlink: {member.name}")
            files.extract(member, destination, filter="data")


def _initialize_baseline(root: Path) -> None:
    _run_git(["init", "-q", "--template="], cwd=root)
    _run_git(["config", "user.email", "delegate@example.invalid"], cwd=root)
    _run_git(["config", "user.name", "Delegation"], cwd=root)
    _run_git(["add", "."], cwd=root)
    _run_git(["commit", "--no-gpg-sign", "-qm", "delegation baseline"], cwd=root)


def prepare_repository(repo: str | Path, ref: str | None, destination: Path) -> PreparedRepository:
    """Export a committed ref into a fresh baseline without copying Git metadata."""
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError(f"delegation destination already exists: {destination}")
    checkout: Path | None = None
    source_url = str(repo)
    if _is_git_url(source_url):
        _validate_public_git_url(source_url)
        if not ref:
            raise ValueError("URL repository requires --ref")
        checkout = destination.parent / f"checkout-{uuid.uuid4().hex[:8]}"
        checkout.mkdir(parents=True, exist_ok=True)
        try:
            _run_git(["-c", "http.followRedirects=false", "clone", "-q", "--no-checkout", source_url, str(checkout)])
            source_repo = checkout
        except Exception:
            shutil.rmtree(checkout, ignore_errors=True)
            raise
    else:
        source_repo = Path(repo).resolve()
        if not source_repo.is_dir():
            raise ValueError(f"repository path is not a directory: {source_repo}")
        source_repo = Path(_run_git(["rev-parse", "--show-toplevel"], cwd=source_repo))
    try:
        selected = ref or "HEAD"
        resolved = _run_git(["rev-parse", f"{selected}^{{commit}}"], cwd=source_repo)
        completed = subprocess.run(
            ["git", "archive", "--format=tar", resolved],
            cwd=source_repo,
            env=_git_environment(),
            capture_output=True,
            check=True,
        )
        _extract_git_archive(completed.stdout, destination)
        _initialize_baseline(destination)
        return PreparedRepository(destination, resolved, snapshot_tree(destination))
    finally:
        if checkout is not None:
            shutil.rmtree(checkout, ignore_errors=True)


def _path_allowed(path: str, allowed_paths: Sequence[str]) -> bool:
    candidate = Path(path)
    for allowed in allowed_paths:
        base = Path(allowed)
        if candidate == base or base in candidate.parents:
            return True
    return False


def _changed_paths(baseline: dict[str, str], root: Path) -> list[str]:
    current = snapshot_tree(root)
    return sorted(
        path
        for path in set(baseline) | set(current)
        if baseline.get(path) != current.get(path)
    )


def _copy_submission_overlay(source: Path, destination: Path, baseline: Path, allowed_paths: Sequence[str] | None) -> None:
    """Overlay a frozen worker tree onto a trusted baseline, excluding hostile Git metadata."""
    before = snapshot_tree(baseline)
    after = snapshot_tree(source)
    for relative in sorted(set(before) | set(after)):
        if allowed_paths is not None and not _path_allowed(relative, allowed_paths):
            continue
        target = destination / relative
        original = source / relative
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.exists() and target.is_dir():
            shutil.rmtree(target)
        if relative not in after:
            continue
        kind = after[relative].split(":", 1)[0]
        if kind == "special":
            raise ValueError(f"worker created an unsupported filesystem entry: {relative}")
        target.parent.mkdir(parents=True, exist_ok=True)
        if kind == "symlink":
            target.symlink_to(os.readlink(original))
        elif kind == "file":
            shutil.copy2(original, target, follow_symlinks=False)


def _safe_diff(baseline: Path, submission: Path, destination: Path) -> str:
    shutil.copytree(baseline, destination, symlinks=True)
    _copy_submission_overlay(submission, destination, baseline, None)
    git = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"]
    subprocess.run([*git, "add", "-A", "--"], cwd=destination, env=_git_environment(), check=True)
    completed = subprocess.run(
        [*git, "diff", "--cached", "--no-ext-diff", "--no-textconv", "--binary", "HEAD", "--"],
        cwd=destination,
        env=_git_environment(),
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    return completed.stdout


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
        try:
            process.kill()
        except OSError:
            pass
        return "", ""


def _run_bounded_process(command: list[str], *, cwd: Path, timeout_seconds: int) -> tuple[int | None, str, str, bool]:
    process: subprocess.Popen[str] | None = None
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=os.environ.copy(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=timeout_seconds)
            return process.returncode, stdout, stderr, False
        except subprocess.TimeoutExpired:
            stdout, stderr = _stop_process(process)
            return None, stdout, stderr, True
    finally:
        _stop_process(process)


def _worker_prompt(request: DelegationRequest) -> str:
    plan = f"\nImplementation plan (follow it, but use your judgment for details):\n{request.plan.strip()}\n" if request.plan else ""
    return (
        f"{request.task.strip()}\n{plan}\n"
        "Constraints:\n"
        f"- Modify only these repository-relative paths: {', '.join(request.allowed_paths)}\n"
        f"- Run this acceptance command before finishing: {shlex.join(request.test_command)}\n"
        "- Do not change tests or support files outside the allowed paths.\n"
        "- Report completion briefly; a separate host verifier decides pass or fail.\n"
    )


def _capture_tokens(capture_path: Path, elapsed: float) -> dict[str, Any]:
    if not capture_path.exists() or not capture_path.stat().st_size:
        return {
            "requests": None,
            "failed_requests": None,
            "total_prompt": None,
            "cached_prompt": None,
            "new_prompt": None,
            "generated": None,
            "wall_seconds": round(elapsed, 3),
        }
    metrics = result_metrics(parse_capture(capture_path.open()), wall_seconds=elapsed)
    return {
        "requests": metrics.get("requests"),
        "failed_requests": metrics.get("failed_requests"),
        "total_prompt": metrics.get("total_prompt_tokens"),
        "cached_prompt": metrics.get("cached_prompt_tokens"),
        "new_prompt": metrics.get("new_prompt_tokens"),
        "generated": metrics.get("generated_tokens"),
        "wall_seconds": metrics.get("wall_seconds"),
        "time_to_first_token_seconds": metrics.get("time_to_first_token_seconds"),
    }


def _run_local_worker(attempt: Path, prompt: str, request: DelegationRequest) -> dict[str, Any]:
    state_dir = attempt.parent / "worker-state"
    state_dir.mkdir()
    artifacts = attempt_artifact_paths(attempt.parent, 1)
    ensure_slot_available(request.base_url)
    metadata = server_metadata(request.base_url, request.context_window)
    paths = SandboxPaths.from_repo(REPO_ROOT)
    proxy_token = uuid.uuid4().hex
    socket_path = _proxy_socket_path(attempt.parent, 1)
    socket_path.parent.mkdir(parents=True, exist_ok=True)
    environment = {
        "PI_LOCAL_BASE_URL": "{proxy}",
        "PI_LOCAL_MODEL": request.model,
        "PI_LOCAL_CONTEXT_WINDOW": str(metadata["n_ctx"]),
        "NODE_OPTIONS": "--require=/opt/model/bench/pi_fetch_capture.cjs",
        "PI_BENCH_CAPTURE": "/dev/null",
        "PI_BENCH_SERVER_URL": "{proxy}",
        "PI_BENCH_MAX_TOKENS": str(request.max_tokens),
        "PI_BENCH_TEMPERATURE": "0",
        "PI_BENCH_CACHE_PROMPT": "first-cold",
        "PI_BENCH_REDIRECT": "1",
    }
    started = time.monotonic()
    timed_out = False
    returncode: int | None = None
    stdout = ""
    stderr = ""
    process: subprocess.Popen[str] | None = None
    try:
        with RecordingProxy(request.base_url, artifacts["capture"], expected_token=proxy_token, socket_path=socket_path) as proxy:
            read_fd, write_fd = os.pipe()
            os.write(write_fd, proxy_token.encode())
            os.close(write_fd)
            environment["PI_BENCH_TOKEN_FD"] = str(read_fd)
            for name, value in tuple(environment.items()):
                if value == "{proxy}":
                    environment[name] = proxy.base_url
            command = build_bwrap_command(
                paths,
                task_dir=attempt,
                state_dir=state_dir,
                inner_command=[
                    "/opt/model/profiles/pi-local/pi-local", "--mode", "json", "-p", prompt,
                ],
                extra_env=environment,
                read_only_binds=(
                    (request.module_cache, "/sandbox/.cache/go-mod"),
                ) if request.module_cache else (),
                inference_socket=socket_path,
            )
            process = subprocess.Popen(
                command,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                pass_fds=(read_fd,),
                start_new_session=True,
            )
            os.close(read_fd)
            try:
                stdout, stderr = process.communicate(timeout=request.timeout_seconds)
                returncode = process.returncode
            except subprocess.TimeoutExpired:
                timed_out = True
                stdout, stderr = _stop_process(process)
    finally:
        _stop_process(process)
    elapsed = time.monotonic() - started
    slot_recovery_error = None
    if timed_out:
        try:
            wait_for_slot_idle(request.base_url)
        except (
            HTTPError, URLError, OSError, RuntimeError, TimeoutError, ValueError,
            json.JSONDecodeError,
        ) as error:
            slot_recovery_error = f"{type(error).__name__}: {error}"
    events = parse_pi_events(stdout.splitlines())
    if timed_out:
        events["intervention_reasons"].append("timeout")
        events["needed_intervention"] = True
    if returncode not in (0, None):
        events["intervention_reasons"].append(f"pi_exit_{returncode}")
        events["needed_intervention"] = True
    try:
        tokens = _capture_tokens(artifacts["capture"], elapsed)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        tokens = {
            "requests": None, "failed_requests": None, "total_prompt": None,
            "cached_prompt": None, "new_prompt": None, "generated": None,
            "wall_seconds": round(elapsed, 3),
        }
    return {
        "elapsed_wall_seconds": round(elapsed, 3),
        "pi_returncode": returncode,
        "timed_out": timed_out,
        "tool_calls": events["tool_calls"],
        "tool_errors": events["tool_errors"],
        "tool_executions": events["tool_executions"],
        "tokens": tokens,
        "agent_settled": events["agent_settled"],
        "intervention_reasons": events["intervention_reasons"],
        "slot_recovery_error": slot_recovery_error,
        "stderr": stderr,
    }


def _independent_tests(verification_root: Path, state_dir: Path, request: DelegationRequest) -> dict[str, Any]:
    paths = SandboxPaths.from_repo(REPO_ROOT)
    state_dir.mkdir()
    command = build_bwrap_command(
        paths,
        task_dir=verification_root,
        state_dir=state_dir,
        inner_command=list(request.test_command),
        task_read_only=True,
        read_only_binds=(
            (request.module_cache, "/sandbox/.cache/go-mod"),
        ) if request.module_cache else (),
    )
    returncode, stdout, stderr, timed_out = _run_bounded_process(
        command,
        cwd=verification_root.parent,
        timeout_seconds=max(1, request.timeout_seconds),
    )
    return {
        "passed": returncode == 0 and not timed_out,
        "command": list(request.test_command),
        "returncode": returncode,
        "timed_out": timed_out,
        "stdout": stdout,
        "stderr": stderr,
    }


def _worker_test_runs(executions: Sequence[dict[str, Any]], command: Sequence[str]) -> list[dict[str, Any]]:
    expected = shlex.join(command)
    rows = []
    for execution in executions:
        actual = str(execution.get("command", ""))
        if actual == expected or any(marker in actual for marker in TEST_COMMAND_MARKERS):
            rows.append({"command": actual, "is_error": bool(execution.get("is_error"))})
    return rows


def _validate_request(request: DelegationRequest) -> DelegationRequest:
    if not request.task.strip():
        raise ValueError("task must not be empty")
    if not request.allowed_paths:
        raise ValueError("at least one --allowed-path is required")
    allowed = tuple(_relative_path(value) for value in request.allowed_paths)
    if not request.test_command or not all(part for part in request.test_command):
        raise ValueError("test command must not be empty")
    if request.timeout_seconds < 1:
        raise ValueError("timeout must be positive")
    if request.max_tokens < 1:
        raise ValueError("max tokens must be positive")
    if request.module_cache is not None and not request.module_cache.resolve().is_dir():
        raise ValueError("module cache must be an existing directory")
    return replace(request, allowed_paths=allowed)


def delegate(request: DelegationRequest, *, worker_runner: WorkerRunner | None = None) -> dict[str, Any]:
    """Run one bounded task and return only structured, caller-verifiable evidence."""
    if request.profile != "pi-local":
        return {
            "status": "error",
            "error": "unsupported_profile",
            "profile": request.profile,
            "files_changed": [],
            "diff": "",
            "worker_test_runs": [],
            "worker_tool_executions": [],
            "independent_tests": {"passed": False},
            "tool_errors": 0,
            "tokens": {},
            "wall_time_seconds": 0.0,
            "scope": {"within_allowed_paths": False, "out_of_scope_paths": []},
        }
    try:
        request = _validate_request(request)
    except ValueError as error:
        return {
            "status": "error", "error": str(error), "profile": request.profile,
            "files_changed": [], "diff": "", "worker_test_runs": [],
            "worker_tool_executions": [], "independent_tests": {"passed": False},
            "tool_errors": 0, "tokens": {},
            "wall_time_seconds": 0.0,
            "scope": {"within_allowed_paths": False, "out_of_scope_paths": []},
        }

    scratch_parent = request.scratch_dir.resolve()
    scratch_parent.mkdir(parents=True, exist_ok=True)
    run_root = Path(tempfile.mkdtemp(prefix="delegate-", dir=scratch_parent))
    attempt_root = run_root / "attempt"
    baseline_root = run_root / "baseline"
    diff_root = run_root / "diff-tree"
    verification_root = run_root / "verification-tree"
    started = time.monotonic()
    try:
        prepared = prepare_repository(request.repo, request.ref, attempt_root)
        shutil.copytree(attempt_root, baseline_root, symlinks=True)
        worker = (worker_runner or _run_local_worker)(attempt_root, _worker_prompt(request), request)
        changed = _changed_paths(prepared.snapshot, attempt_root)
        out_of_scope = sorted(path for path in changed if not _path_allowed(path, request.allowed_paths))
        diff = _safe_diff(baseline_root, attempt_root, diff_root)

        shutil.copytree(baseline_root, verification_root, symlinks=True)
        try:
            _copy_submission_overlay(attempt_root, verification_root, baseline_root, request.allowed_paths)
            independent = _independent_tests(verification_root, run_root / "verification-state", request)
        except (OSError, RuntimeError, TimeoutError, ValueError, subprocess.SubprocessError) as error:
            independent = {
                "passed": False,
                "command": list(request.test_command),
                "returncode": None,
                "timed_out": False,
                "stdout": "",
                "stderr": f"{type(error).__name__}: {error}",
            }
        scope_ok = not out_of_scope
        passed = bool(independent["passed"]) and scope_ok and not bool(worker.get("timed_out"))
        return {
            "schema_version": 1,
            "status": "passed" if passed else "failed",
            "repo": str(request.repo),
            "ref": prepared.ref,
            "profile": request.profile,
            "model": request.model,
            "files_changed": changed,
            "diff": diff,
            "worker_test_runs": _worker_test_runs(worker.get("tool_executions") or (), request.test_command),
            "worker_tool_executions": list(worker.get("tool_executions") or ()),
            "independent_tests": independent,
            "tool_errors": int(worker.get("tool_errors", 0)),
            "tokens": worker.get("tokens") or {},
            "wall_time_seconds": round(time.monotonic() - started, 3),
            "worker_wall_time_seconds": worker.get("elapsed_wall_seconds"),
            "worker_timed_out": bool(worker.get("timed_out")),
            "agent_settled": bool(worker.get("agent_settled")),
            "intervention_reasons": list(worker.get("intervention_reasons") or ()),
            "scope": {
                "within_allowed_paths": scope_ok,
                "allowed_paths": list(request.allowed_paths),
                "out_of_scope_paths": out_of_scope,
            },
        }
    except (
        FileNotFoundError,
        OSError,
        RuntimeError,
        TimeoutError,
        ValueError,
        subprocess.SubprocessError,
        tarfile.TarError,
    ) as error:
        return {
            "schema_version": 1,
            "status": "error",
            "error": f"{type(error).__name__}: {error}",
            "profile": request.profile,
            "files_changed": [],
            "diff": "",
            "worker_test_runs": [],
            "worker_tool_executions": [],
            "independent_tests": {"passed": False},
            "tool_errors": 0,
            "tokens": {},
            "wall_time_seconds": round(time.monotonic() - started, 3),
            "scope": {"within_allowed_paths": False, "out_of_scope_paths": []},
        }
    finally:
        shutil.rmtree(run_root, ignore_errors=True)


def parser() -> argparse.ArgumentParser:
    template = REPO_ROOT / "profiles" / "pi-local" / "templates" / "models.json.template"
    profile_max_tokens = extract_max_tokens(json.loads(template.read_text()))
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--repo", required=True, help="Local Git repository path or Git URL")
    result.add_argument("--ref", help="Commit/ref to archive (required for URL repositories)")
    result.add_argument("--task", required=True, help="Bounded task statement")
    result.add_argument("--plan", help="Optional implementation plan")
    result.add_argument("--allowed-path", action="append", required=True, dest="allowed_paths")
    result.add_argument("--test-command", required=True, help="Shell-style command parsed without a shell")
    result.add_argument("--timeout-seconds", type=int, default=900)
    result.add_argument("--profile", default="pi-local", help="Supported value: pi-local")
    result.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    result.add_argument("--model", default=DEFAULT_LOCAL_MODEL)
    result.add_argument("--context-window", type=int)
    result.add_argument("--max-tokens", type=int, default=profile_max_tokens)
    result.add_argument("--module-cache", type=Path)
    result.add_argument("--scratch-dir", type=Path, default=Path(tempfile.gettempdir()))
    return result


def main(arguments: Sequence[str] | None = None) -> int:
    args = parser().parse_args(arguments)
    request = DelegationRequest(
        repo=args.repo,
        ref=args.ref,
        task=args.task,
        plan=args.plan,
        allowed_paths=tuple(args.allowed_paths),
        test_command=tuple(shlex.split(args.test_command)),
        timeout_seconds=args.timeout_seconds,
        profile=args.profile,
        base_url=args.base_url,
        model=args.model,
        context_window=args.context_window,
        max_tokens=args.max_tokens,
        module_cache=args.module_cache,
        scratch_dir=args.scratch_dir,
    )
    document = delegate(request)
    print(json.dumps(document, indent=2, sort_keys=True, allow_nan=False))
    return 0 if document["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
