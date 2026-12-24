#!/usr/bin/env python3
"""Delegate one bounded repository task to an isolated local Pi worker."""

from __future__ import annotations

import argparse
import base64
import hashlib
import ipaddress
import json
import math
import os
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse

from bench.capture import parse_capture
from bench.profile import extract_max_tokens
from evals import capture_store, escalation as escalation_policy
from evals import settings as endpoint_settings
from evals.capture_proxy import RecordingProxy
from evals.escalation import Escalation
from evals.hosted_executor import (
    TOKEN_FIELDS, HostedExecutor, HostedProviderFailure, HostedWorkerStop, run_hosted_worker, strict_budget,
)
from evals.hosted_privacy import PrivacyRefusal, PrivacyRule, PrivacyStage
from evals.routes import HOSTED_EXECUTOR_MODEL, HOSTED_EXECUTOR_PROFILE
from evals.run_task import (
    _cleanup_proxy_socket,
    _popen_with_proxy_token,
    _proxy_socket_path,
    attempt_artifact_paths,
    ensure_slot_available,
    parse_pi_events,
    result_metrics,
    server_metadata,
    wait_for_slot_idle,
)
from evals.real_tasks import stage_solver_go_modules
from evals.sandbox import (
    GO_MOD_CACHE, SandboxPaths, attempt_turn, build_bwrap_command, sandbox_record, with_sandbox_note,
)
from evals.schema2 import adapt_result
from evals.task import _git_environment as _task_git_environment
from evals.task import snapshot_tree

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LOCAL_MODEL = "ggml-org/Qwen4-35B-A3B-GGUF:IQ3_XXS"
DEFAULT_LOCAL_CAP_SECONDS = 450
DEFAULT_LOCAL_CAP_TOKENS = 1_000_000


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
    server_command: str | None = None
    machine_id: str | None = None
    solver_commands: tuple[tuple[str, ...], ...] | None = None
    solver_dependency_root: Path | None = None
    # None means no cap. The delegate command sets the defaults below; library callers
    # such as the hybrid runner keep their uncapped behaviour unless they ask for caps.
    local_cap_seconds: int | None = None
    local_cap_tokens: int | None = None


@dataclass(frozen=True)
class PreparedRepository:
    root: Path
    ref: str
    snapshot: dict[str, str]


WorkerRunner = Callable[[Path, str, DelegationRequest], dict[str, Any]]


def _git_environment() -> dict[str, str]:
    environment = _task_git_environment()
    for name in list(environment):
        if name.lower() in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}:
            environment.pop(name, None)
    return environment


def _is_git_url(value: str) -> bool:
    parsed = urlparse(value)
    return bool(parsed.scheme) or value.startswith("git@")


def _validate_public_git_url(value: str) -> tuple[str, ...]:
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Git URL must use public HTTPS without embedded credentials")
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith((".localhost", ".local")):
        raise ValueError("Git URL must use a public HTTPS host")
    try:
        addresses = sorted({str(item[4][0]) for item in socket.getaddrinfo(
            host, parsed.port or 443, type=socket.SOCK_STREAM
        )})
    except socket.gaierror as error:
        raise ValueError(f"Git URL host could not be resolved: {host}") from error
    if not addresses:
        raise ValueError("Git URL host did not resolve to any validated public address")
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global:
            raise ValueError("Git URL must use a public HTTPS host")
    return tuple(addresses)


def _public_clone_arguments(source_url: str, addresses: Sequence[str]) -> list[str]:
    parsed = urlparse(source_url)
    host = str(parsed.hostname).rstrip(".").lower()
    port = parsed.port or 443
    pins = []
    for address in addresses:
        rendered = f"[{address}]" if ":" in address else address
        pins.extend(["-c", f"http.curloptResolve={host}:{port}:{rendered}"])
    return [
        "-c", "http.followRedirects=false",
        "-c", "http.proxy=",
        "-c", "http.connectTimeout=30",
        *pins,
        "clone", "-q", "--no-checkout", source_url,
    ]

def _relative_path(value: str, label: str = "allowed path") -> str:
    if not value or not isinstance(value, str):
        raise ValueError(f"{label} must be a non-empty string")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or path.as_posix() in {"", "."}:
        raise ValueError(f"{label} must be a repository-relative path: {value}")
    return path.as_posix()


def _run_git(arguments: Sequence[str], *, cwd: Path | None = None, timeout: int = 60, environment: dict[str, str] | None = None) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=cwd,
        env=environment or _git_environment(),
        text=True,
        timeout=timeout,
        capture_output=True,
        check=True,
    )
    return completed.stdout.strip()


def _validate_tree_path(raw_path: bytes) -> Path:
    relative = Path(os.fsdecode(raw_path))
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or not relative.parts
        or any(part.casefold() == ".git" for part in relative.parts)
    ):
        raise ValueError(f"commit contains unsafe path: {os.fsdecode(raw_path)}")
    return relative


def _materialize_committed_tree(source_repo: Path, ref: str, destination: Path) -> None:
    """Write Git blobs directly, without archive attributes or checkout filters."""
    listing = subprocess.run(
        ["git", "ls-tree", "-rz", "--full-tree", ref],
        cwd=source_repo,
        env=_git_environment(),
        capture_output=True,
        check=True,
    ).stdout
    for record in listing.split(b"\0"):
        if not record:
            continue
        header, raw_path = record.split(b"\t", 1)
        mode, object_type, object_id = header.decode("ascii").split(" ")
        relative = _validate_tree_path(raw_path)
        if object_type == b"commit".decode():
            raise ValueError(f"submodule export is unsupported: {relative}")
        if object_type != "blob":
            raise ValueError(f"commit contains unsupported object type: {relative}")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        data = subprocess.run(
            ["git", "cat-file", "blob", object_id],
            cwd=source_repo,
            env=_git_environment(),
            capture_output=True,
            check=True,
        ).stdout
        if mode == "120000":
            link_target = Path(os.fsdecode(data))
            if link_target.is_absolute():
                raise ValueError(f"repository contains absolute symlink: {relative}")
            target.symlink_to(link_target)
            continue
        permissions = 0o755 if mode == "100755" else 0o644
        with target.open("xb") as stream:
            stream.write(data)
        target.chmod(permissions)


def _initialize_baseline(root: Path) -> None:
    _run_git(["init", "-q", "--template="], cwd=root)
    _run_git(["config", "user.email", "delegate@example.invalid"], cwd=root)
    _run_git(["config", "user.name", "Delegation"], cwd=root)
    _run_git(["add", "-A", "-f", "--", "."], cwd=root)
    _run_git(["commit", "--no-gpg-sign", "-qm", "delegation baseline"], cwd=root)


def prepare_repository(repo: str | Path, ref: str | None, destination: Path) -> PreparedRepository:
    """Export a committed ref into a fresh baseline without copying Git metadata."""
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError(f"delegation destination already exists: {destination}")
    checkout: Path | None = None
    source_url = str(repo)
    if _is_git_url(source_url):
        if not ref:
            raise ValueError("URL repository requires --ref")
        addresses = _validate_public_git_url(source_url)
        checkout = destination.parent / f"checkout-{uuid.uuid4().hex[:8]}"
        checkout.mkdir(parents=True, exist_ok=True)
        try:
            clone_args = _public_clone_arguments(source_url, addresses)
            _run_git([*clone_args, str(checkout)], cwd=None, timeout=30, environment=_git_environment())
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
        destination.mkdir(parents=True, exist_ok=False)
        _materialize_committed_tree(source_repo, resolved, destination)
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


def _lstat(path: Path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _real_directory_parents(root: Path, relative: Path) -> bool:
    cursor = root
    for part in relative.parts[:-1]:
        cursor /= part
        info = _lstat(cursor)
        if info is None:
            return False
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"overlay path contains unsafe ancestor: {relative}")
    return True


def _copy_submission_overlay(source: Path, destination: Path, baseline: Path, allowed_paths: Sequence[str] | None) -> None:
    """Apply only snapshot deltas without following worker-controlled symlinks."""
    before = snapshot_tree(baseline)
    after = snapshot_tree(source)
    changed = sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))
    changed = [path for path in changed if allowed_paths is None or _path_allowed(path, allowed_paths)]
    for relative in changed:
        values = (before.get(relative), after.get(relative))
        if any(value and value.startswith("symlink:") for value in values):
            raise ValueError(f"worker changed a symlink: {relative}")
        if any(value and value.startswith("special:") for value in values):
            raise ValueError(f"worker created an unsupported filesystem entry: {relative}")
    for relative in sorted(changed, key=lambda item: (len(Path(item).parts), item)):
        rel = Path(relative)
        parents_exist = _real_directory_parents(destination, rel)
        if not parents_exist:
            continue
        target = destination / rel
        info = _lstat(target)
        if info is None:
            continue
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(f"overlay destination is a symlink: {relative}")
        if stat.S_ISDIR(info.st_mode):
            shutil.rmtree(target)
        else:
            target.unlink()
    for relative in sorted(changed, key=lambda item: (len(Path(item).parts), item)):
        if relative not in after or not after[relative].startswith("file:"):
            continue
        rel = Path(relative)
        cursor = destination
        for part in rel.parts[:-1]:
            cursor /= part
            info = _lstat(cursor)
            if info is None:
                cursor.mkdir(mode=0o700)
            elif stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise ValueError(f"overlay path contains unsafe ancestor: {relative}")
        original = source / rel
        shutil.copy2(original, destination / rel, follow_symlinks=False)

def _content_snapshot(root: Path) -> dict[str, str]:
    snapshot = snapshot_tree(root)
    contents = {}
    for path, value in snapshot.items():
        if value.startswith("file:"):
            _, _mode, digest = value.split(":", 2)
            contents[path] = "file:" + digest
        else:
            contents[path] = value
    return contents


def _executable_changes(baseline: Path, submission: Path) -> dict[str, bool]:
    before = snapshot_tree(baseline)
    after = snapshot_tree(submission)
    changes = {}
    for path in set(before) | set(after):
        before_value = before.get(path)
        after_value = after.get(path)
        if not after_value or not after_value.startswith("file:"):
            continue
        after_exec = bool(int(after_value.split(":", 2)[1], 8) & 0o111)
        before_exec = bool(
            before_value and before_value.startswith("file:")
            and int(before_value.split(":", 2)[1], 8) & 0o111
        )
        if before_exec != after_exec:
            changes[path] = after_exec
    return changes


def _opaque_diff(diff: str) -> bool:
    return diff.startswith("localgauge-diff-base64-v1:") or "\nGIT binary patch\n" in diff


def _safe_diff(baseline: Path, submission: Path, destination: Path) -> str:
    shutil.copytree(baseline, destination, symlinks=True)
    git = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"]
    env = _git_environment()
    stage = [*git, "add", "-A", "-f", "--", "."]
    # Replay starts from the files on disk, including ignored files absent from HEAD.
    # Capture that tree in the scratch copy without changing the trusted baseline commit.
    subprocess.run(stage, cwd=destination, env=env, check=True)
    base_tree = subprocess.check_output([*git, "write-tree"], cwd=destination, env=env, text=True, timeout=30).strip()
    _copy_submission_overlay(submission, destination, baseline, None)
    # Hash every file again: a same-size edit within the same second can match the cached stat data.
    subprocess.run([*git, "read-tree", "--empty"], cwd=destination, env=env, check=True)
    subprocess.run(stage, cwd=destination, env=env, check=True)
    completed = subprocess.run(
        [*git, "diff", "--cached", "--no-ext-diff", "--no-textconv", "--binary", base_tree, "--"],
        cwd=destination, env=env, capture_output=True, check=True, timeout=30,
    )
    replay_root = destination.parent / f"patch-replay-{uuid.uuid4().hex}"
    shutil.copytree(baseline, replay_root, symlinks=True)
    try:
        if completed.stdout:
            replayed = subprocess.run(
                ["git", "apply", "--binary", "--whitespace=nowarn", "-"],
                cwd=replay_root,
                env=_git_environment(),
                input=completed.stdout,
                capture_output=True,
                check=False,
                timeout=30,
            )
            if replayed.returncode != 0:
                raise ValueError("generated patch could not be replayed")
        replayed_snapshot = _content_snapshot(replay_root)
        expected_snapshot = _content_snapshot(submission)
        if replayed_snapshot != expected_snapshot:
            mismatches = sorted(
                path
                for path in set(replayed_snapshot) | set(expected_snapshot)
                if replayed_snapshot.get(path) != expected_snapshot.get(path)
            )
            raise ValueError(
                "generated patch does not reproduce the verified snapshot: " + ", ".join(mismatches[:10])
            )
        replay_modes = snapshot_tree(replay_root)
        for path, executable in _executable_changes(baseline, submission).items():
            value = replay_modes.get(path, "")
            replay_executable = bool(value.startswith("file:") and int(value.split(":", 2)[1], 8) & 0o111)
            if replay_executable != executable:
                raise ValueError(f"generated patch does not reproduce executable mode for: {path}")
    finally:
        shutil.rmtree(replay_root, ignore_errors=True)
    try:
        return completed.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return "localgauge-diff-base64-v1:" + base64.b64encode(completed.stdout).decode("ascii")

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


@dataclass(frozen=True)
class WorkerOutcome:
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool
    capped: str | None


def _supervise_worker(
    process: subprocess.Popen[str], *, timeout_seconds: float, cap_seconds: float | None,
    cap_reached: Callable[[], bool], poll_seconds: float = 1.0,
) -> WorkerOutcome:
    """Wait for the worker; stop it at the outer timeout or at a local cap.

    The outer timeout wins when it is not longer than the time cap, so `timed_out`
    keeps its meaning. A cap stop is reported separately, so the attempt can be graded.
    """
    started = time.monotonic()
    if cap_seconds is None:
        cap_seconds = math.inf
    while True:
        elapsed = time.monotonic() - started
        stop = None
        if elapsed >= timeout_seconds:
            stop = "timeout"
        elif elapsed >= cap_seconds:
            stop = "time"
        elif cap_reached():
            stop = "tokens"
        if stop == "timeout" and cap_seconds < timeout_seconds:
            # A late poll can see both deadlines passed; the shorter cap came first.
            stop = "time"
        if stop is not None:
            stdout, stderr = _stop_process(process)
            return WorkerOutcome(None, stdout, stderr, stop == "timeout", None if stop == "timeout" else stop)
        wait = min(poll_seconds, max(0.0, min(timeout_seconds, cap_seconds) - elapsed))
        try:
            stdout, stderr = process.communicate(timeout=max(wait, 0.01))
            return WorkerOutcome(process.returncode, stdout, stderr, False, None)
        except subprocess.TimeoutExpired:
            continue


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
    commands = (request.test_command,) if request.solver_commands is None else request.solver_commands
    checks = "".join(f"- Run this acceptance command before finishing: {shlex.join(command)}\n" for command in commands)
    return (
        f"{request.task.strip()}\n{plan}\n"
        "Constraints:\n"
        f"- Modify only these repository-relative paths: {', '.join(request.allowed_paths)}\n"
        f"{checks}"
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
    paths = SandboxPaths.from_repo(REPO_ROOT, show_warnings=True)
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
    capped: str | None = None
    returncode: int | None = None
    stdout = ""
    stderr = ""
    process: subprocess.Popen[str] | None = None
    tokens_used: int | None = None
    uncounted: int | None = None
    try:
        with RecordingProxy(
            request.base_url, artifacts["capture"], expected_token=proxy_token, socket_path=socket_path,
            token_cap=request.local_cap_tokens,
        ) as proxy:
            for name, value in tuple(environment.items()):
                if value == "{proxy}":
                    environment[name] = proxy.base_url
            def build_command(read_fd):
                environment["PI_BENCH_TOKEN_FD"] = str(read_fd)
                return build_bwrap_command(
                    paths,
                    task_dir=attempt,
                    state_dir=state_dir,
                    inner_command=[
                        "/opt/model/profiles/pi-local/pi-local", "--mode", "json", "-p",
                        with_sandbox_note(prompt, paths),
                    ],
                    extra_env=environment,
                    read_only_binds=((request.module_cache, GO_MOD_CACHE),) if request.module_cache else (),
                    inference_socket=socket_path,
                    inference_port=proxy.bridge_port,
                    include_pytest=request.solver_dependency_root is None,
                )
            process = _popen_with_proxy_token(
                proxy_token,
                build_command,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            outcome = _supervise_worker(
                process, timeout_seconds=request.timeout_seconds, cap_seconds=request.local_cap_seconds,
                cap_reached=proxy.cap_reached.is_set,
            )
            returncode, stdout, stderr = outcome.returncode, outcome.stdout, outcome.stderr
            timed_out, capped = outcome.timed_out, outcome.capped
        # Read the count once the proxy has stopped, so a response that finished at the stop is included.
        tokens_used, uncounted = proxy.tokens_used, proxy.uncounted_responses
        if capped is None and not timed_out and proxy.refused_requests:
            # The worker exited on its own after the proxy refused a request past the cap.
            capped = "tokens"
    finally:
        _stop_process(process)
        _cleanup_proxy_socket(socket_path, attempt.parent)
    elapsed = time.monotonic() - started
    slot_recovery_error = None
    if timed_out or capped:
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
    if capped:
        events["intervention_reasons"].append(f"cap_{capped}")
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
    tokens["counted_for_cap"] = tokens_used
    tokens["uncounted_responses"] = uncounted
    return {
        "elapsed_wall_seconds": round(elapsed, 3),
        "pi_returncode": returncode,
        "timed_out": timed_out,
        "capped": capped,
        "tool_calls": events["tool_calls"],
        "tool_errors": events["tool_errors"],
        "tool_executions": events["tool_executions"],
        "tokens": tokens,
        "agent_settled": events["agent_settled"],
        "intervention_reasons": events["intervention_reasons"],
        "slot_recovery_error": slot_recovery_error,
        "stderr": stderr,
        "server": metadata,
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
        include_pytest=request.solver_dependency_root is None,
        read_only_binds=(
            (request.module_cache, GO_MOD_CACHE),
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
        if actual == expected:
            rows.append({"command": actual, "is_error": bool(execution.get("is_error"))})
            continue
        try:
            words = shlex.split(actual)
        except ValueError:
            continue
        invoked = False
        for index, word in enumerate(words):
            boundary = index == 0 or words[index - 1] in {";", "&&", "||", "|", "then", "do"}
            if not boundary:
                continue
            tail = words[index:index + 3]
            if word in {"go"} and tail[1:2] == ["test"] or word == "pytest" or tail[:3] in (["python3", "-m", "unittest"], ["python", "-m", "unittest"]):
                invoked = True
        if invoked:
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
    if request.local_cap_seconds is not None and request.local_cap_seconds < 1:
        raise ValueError("local time cap must be positive")
    if request.local_cap_tokens is not None and request.local_cap_tokens < 1:
        raise ValueError("local token cap must be positive")
    if request.module_cache is not None and not request.module_cache.resolve().is_dir():
        raise ValueError("module cache must be an existing directory")
    return replace(request, allowed_paths=allowed)


def _sandbox_facts() -> dict[str, Any]:
    try:
        return {"sandbox": sandbox_record()}
    except RuntimeError:  # The sandbox setting is wrong; the result already says so.
        return {}


def _delegation_result(
    request: DelegationRequest, document: dict[str, Any], run_id: str, *, hosted: HostedExecutor | None = None,
) -> dict[str, Any]:
    task_set_facts = {
        "task": request.task,
        "allowed_paths": list(request.allowed_paths),
        "test_command": list(request.test_command),
    }
    effective_commands = (request.test_command,) if request.solver_commands is None else request.solver_commands
    if effective_commands != (request.test_command,):
        task_set_facts["solver_commands"] = [list(command) for command in effective_commands]
    encoded = json.dumps(task_set_facts, sort_keys=True, separators=(",", ":")).encode()
    attempts: list[dict[str, Any]] = list(document.get("attempts") or ())
    if not attempts and document.get("status") in {"passed", "unverified", "failed"}:
        tokens = document.get("tokens") or {}
        metrics = {"tokens": tokens}
        if "usage_by_request" in tokens:
            metrics.update({field: tokens[field] for field in (*TOKEN_FIELDS, "usage_partial")})
        attempts.append({
            "attempt": 1,
            "pass": {"passed": True, "unverified": None, "failed": False}[document["status"]],
            "pass_kind": document.get("pass_kind"),
            "elapsed_wall_seconds": document.get("worker_wall_time_seconds"),
            "timed_out": document.get("worker_timed_out", False),
            "capped": document.get("capped"),
            "metrics": metrics,
            "failure_category": {"out_of_scope": "out_of_scope", "no_change": "no_edit"}.get(document.get("failure_reason")),
        })
    record_hosted = hosted if request.profile == HOSTED_EXECUTOR_PROFILE else None
    capped_locally = request.profile != HOSTED_EXECUTOR_PROFILE and (
        request.local_cap_seconds is not None or request.local_cap_tokens is not None
    )
    local_caps = {
        "seconds": request.local_cap_seconds, "tokens": request.local_cap_tokens,
    } if capped_locally else None
    source = {
        "capped": None,
        "local_caps": local_caps,
        **_sandbox_facts(),
        **document,
        "schema_version": 2,
        "attempts": attempts,
        "record_type": "delegation_result",
        "model": record_hosted.record_model if record_hosted else request.model,
        "profile": request.profile,
        **({"external_approved_targets": record_hosted.approval.provenance()}
           if record_hosted and record_hosted.approval else {}),
        "server": document.get("server") or {},
        "settings": {
            "temperature": 0,
            "max_tokens": request.max_tokens,
            "timeout_seconds": request.timeout_seconds,
        },
    }
    result = adapt_result(
        source,
        f"{run_id}.json",
        evidence="measured",
        run_id=run_id,
        task_set={"id": "delegation", "version": hashlib.sha256(encoded).hexdigest()},
        server_command=request.server_command,
        machine_id=request.machine_id,
        roles={"executor": {"endpoint_class": "hosted", "model": source["model"]}}
        if request.profile == HOSTED_EXECUTOR_PROFILE and (hosted or request.model == HOSTED_EXECUTOR_MODEL) else None,
        use_reference_launch=not (record_hosted and record_hosted.approval),
    )
    if hosted is not None:
        hosted.check_record(result, stage=PrivacyStage.DELEGATION, fields={
            "diff": PrivacyStage.DIFF, "independent_tests": PrivacyStage.VERIFIER_OUTPUT,
            "worker_test_runs": PrivacyStage.WORKER_SUMMARY, "worker_tool_executions": PrivacyStage.WORKER_SUMMARY,
        })
    return result


def _grade_attempt(
    request: DelegationRequest, *, prepared: PreparedRepository, run_root: Path, attempt_root: Path,
    baseline_root: Path, worker: dict[str, Any], hosted_executor: HostedExecutor | None, started: float,
    prefix: str = "",
) -> dict[str, Any]:
    """Diff the attempt against the baseline, rerun the check on the in-scope tree and give a verdict."""
    changed = _changed_paths(prepared.snapshot, attempt_root)
    out_of_scope = sorted(path for path in changed if not _path_allowed(path, request.allowed_paths))
    diff = _safe_diff(baseline_root, attempt_root, run_root / f"{prefix}diff-tree")
    if hosted_executor is not None and _opaque_diff(diff):
        raise PrivacyRefusal(PrivacyStage.DIFF, PrivacyRule.BINARY_DIFF)

    verification_root = run_root / f"{prefix}verification-tree"
    shutil.copytree(baseline_root, verification_root, symlinks=True)
    try:
        _copy_submission_overlay(attempt_root, verification_root, baseline_root, request.allowed_paths)
        if request.solver_commands == ():
            independent = {"passed": None, "skipped": True}
        else:
            independent = _independent_tests(verification_root, run_root / f"{prefix}verification-state", request)
    except PrivacyRefusal:
        raise
    except (OSError, RuntimeError, TimeoutError, ValueError, subprocess.SubprocessError) as error:
        independent = {
            "passed": False,
            "command": list(request.test_command),
            "returncode": None,
            "timed_out": False,
            "stdout": "",
            "stderr": f"{type(error).__name__}: {error}",
            # The check could not start; this is not a verdict on the change.
            "check_error": True,
        }
    scope_ok = not out_of_scope
    checks_ok = independent.get("skipped") or independent["passed"]
    if out_of_scope:
        failure_reason = "out_of_scope"
    elif not diff:
        # The check can pass on the baseline, so a pass without a change shows no work.
        failure_reason = "no_change"
    elif not checks_ok:
        failure_reason = "check_error" if independent.get("check_error") else "check_failed"
    elif worker.get("timed_out"):
        failure_reason = "timeout"
    else:
        failure_reason = None
    if failure_reason is not None:
        status, pass_kind = "failed", None
    elif independent.get("skipped"):
        status, pass_kind = "unverified", "unverified"
    else:
        status, pass_kind = "passed", "verified"
    return {
        "schema_version": 2,
        "status": status,
        "pass_kind": pass_kind,
        "failure_reason": failure_reason,
        # Hosted records describe the selected checkout, not its host location.
        "repo": f"git:{prepared.ref}" if hosted_executor is not None else str(request.repo),
        "ref": prepared.ref,
        "profile": request.profile,
        "files_changed": changed,
        "diff": diff,
        "diff_encoding": "base64" if diff.startswith("localgauge-diff-base64-v1:") else "utf-8",
        "worker_test_runs": _worker_test_runs(worker.get("tool_executions") or (), request.test_command),
        "worker_tool_executions": list(worker.get("tool_executions") or ()),
        "independent_tests": independent,
        "tool_errors": int(worker.get("tool_errors", 0)),
        "tokens": worker.get("tokens") or {},
        "wall_time_seconds": round(time.monotonic() - started, 3),
        "worker_wall_time_seconds": worker.get("elapsed_wall_seconds"),
        "worker_timed_out": bool(worker.get("timed_out")),
        # A cap stop is graded as it stands; only the outer timeout fails the attempt.
        "capped": worker.get("capped"),
        "slot_recovery_error": worker.get("slot_recovery_error"),
        "agent_settled": bool(worker.get("agent_settled")),
        "intervention_reasons": list(worker.get("intervention_reasons") or ()),
        "server": worker.get("server") or {},
        "scope": {
            "within_allowed_paths": scope_ok,
            "allowed_paths": list(request.allowed_paths),
            "out_of_scope_paths": out_of_scope,
        },
    }


def _local_only(local_result: dict[str, Any], escalation: Escalation, **fields: Any) -> dict[str, Any]:
    """The record of a run whose hosted leg did not run, with the reason."""
    caps = local_result.get("local_caps")
    reason = escalation_policy.skip_reason(local_result["status"], local_result.get("independent_tests"))
    if reason is not None:
        extra = {"preflight": escalation.unavailable} if escalation.unavailable else {}
        block = escalation_policy.escalation_block(escalation, caps, status="skipped", reason=reason, **extra, **fields)
    else:
        unavailable = escalation.unavailable or {"status": "unavailable", "reason": "preflight", "detail": None}
        block = escalation_policy.escalation_block(
            escalation, caps, status=unavailable["status"], reason=unavailable["reason"],
            detail=unavailable["detail"], **fields,
        )
    return escalation_policy.combine(local_result, None, block)


def _hand_over(
    local_result: dict[str, Any], *, root: Path, attempt_root: Path, baseline_root: Path,
    allowed_paths: Sequence[str],
) -> tuple[Path, dict[str, Any], str]:
    """A fresh workspace from the baseline with the in-scope part of the local change, if it is small text."""
    workspace = root / "attempt"
    shutil.copytree(baseline_root, workspace, symlinks=True)
    _copy_submission_overlay(attempt_root, workspace, baseline_root, allowed_paths)
    diff = _safe_diff(baseline_root, workspace, root / "handoff-diff-tree")
    size = len(diff.encode())
    if not diff:
        status = "empty"
    elif _opaque_diff(diff):
        status = "dropped_binary"
    elif size > escalation_policy.MAX_HANDOFF_BYTES:
        status = "dropped_too_large"
    else:
        status = "applied"
    if status.startswith("dropped_"):
        shutil.rmtree(workspace)
        shutil.copytree(baseline_root, workspace, symlinks=True)
    handoff = {
        "status": status, "bytes": size,
        "dropped_out_of_scope": list((local_result.get("scope") or {}).get("out_of_scope_paths") or ()),
    }
    return workspace, handoff, diff if status == "applied" else ""


def _escalate(
    request: DelegationRequest, local_result: dict[str, Any], escalation: Escalation, *, run_id: str,
    prepared: PreparedRepository, run_root: Path, attempt_root: Path, baseline_root: Path,
    solver_cache: Path | None,
) -> dict[str, Any]:
    """Give a graded local failure one hosted attempt. The local result is kept whatever happens."""
    hosted = escalation.hosted
    if escalation_policy.skip_reason(local_result["status"], local_result.get("independent_tests")) is not None or hosted is None:
        return _local_only(local_result, escalation)
    if escalation.repo != str(request.repo):
        # A prepared escalation approves only the source it checked.
        refused = replace(escalation, hosted=None, unavailable={
            "status": "skipped", "reason": "private_source", "detail": "the escalation was prepared for another source",
        })
        return _local_only(local_result, refused)
    assert escalation.timeout_seconds is not None and escalation.max_tokens is not None
    hosted_request = replace(
        request, profile=HOSTED_EXECUTOR_PROFILE, model=hosted.model, timeout_seconds=escalation.timeout_seconds,
        max_tokens=escalation.max_tokens, local_cap_seconds=None, local_cap_tokens=None,
    )
    ledger_before = _ledger_requests(hosted)
    handoff: dict[str, Any] | None = None
    worker_started = False

    def unavailable(reason: str, tokens: dict[str, Any] | None = None, **fields: Any) -> dict[str, Any]:
        counted = dict(tokens or {})
        if counted.get("requests") is None:
            # Only a started worker can have sent requests. The ledger is shared, so this
            # count is exact only when no other run uses the ledger at the same time.
            counted["requests"] = max(0, _ledger_requests(hosted) - ledger_before) if worker_started else 0
        block = escalation_policy.escalation_block(
            escalation, local_result.get("local_caps"), status="unavailable", reason=reason, tokens=counted,
            handoff=handoff, **fields,
        )
        return escalation_policy.combine(local_result, None, block)

    try:
        root = run_root / "escalation"
        root.mkdir()
        workspace, handoff, handoff_diff = _hand_over(
            local_result, root=root, attempt_root=attempt_root, baseline_root=baseline_root,
            allowed_paths=request.allowed_paths,
        )
        independent = local_result.get("independent_tests") or {}
        tail = (escalation_policy.check_tail(independent)
                if escalation.include_check_output and not independent.get("passed") else None)
        prompt = _worker_prompt(hosted_request) + escalation_policy.handoff_note(
            handoff, handoff_diff, opening=escalation_policy.note_opening(local_result), tail=tail,
        )
        before = snapshot_tree(workspace)
        started = time.monotonic()
        worker_started = True
        try:
            worker = run_hosted_worker(
                workspace, prompt, hosted=hosted, timeout_seconds=escalation.timeout_seconds,
                max_tokens=escalation.max_tokens, module_cache=solver_cache,
                include_pytest=request.solver_dependency_root is None,
            )
        except HostedWorkerStop as stop:
            if stop.kind != "timeout":
                return unavailable("budget", stop.tokens, detail=stop.kind)
            # A hosted timeout is a model failure: grade what it left, as a timed-out attempt.
            worker = {"timed_out": True, "tokens": stop.tokens, "elapsed_wall_seconds": stop.wall_seconds,
                      "intervention_reasons": ["timeout"]}
        hosted_changed = snapshot_tree(workspace) != before
        with attempt_turn():
            document = _grade_attempt(
                hosted_request, prepared=prepared, run_root=root, attempt_root=workspace, baseline_root=baseline_root,
                worker=worker, hosted_executor=hosted, started=started,
            )
        hosted_result = _delegation_result(hosted_request, document, run_id, hosted=hosted)
    except HostedProviderFailure as failure:
        fields: dict[str, Any] = {"retryable_later": failure.retryable_later}
        if failure.http_status is not None:
            fields["http_status"] = failure.http_status
        return unavailable(failure.kind, failure.tokens, **fields)
    except PrivacyRefusal as refusal:
        return unavailable("privacy_refusal", privacy_refusal=refusal.codes)
    except (OSError, RuntimeError, TimeoutError, ValueError, subprocess.SubprocessError) as error:
        return unavailable("hosted_error", detail=type(error).__name__)
    fate = escalation_policy.local_diff_fate(
        handoff["status"], handoff_diff, hosted_result.get("diff") or "", hosted_changed=hosted_changed,
    )
    block = escalation_policy.escalation_block(
        escalation, local_result.get("local_caps"), status="passed" if hosted_result["status"] == "passed" else "failed",
        reason=None, tokens=hosted_result.get("tokens"), handoff=handoff, local_diff_fate=fate,
    )
    result = escalation_policy.combine(local_result, hosted_result, block)
    try:
        hosted.check_record(result)
    except PrivacyRefusal as refusal:
        # Keep the local result; the refused combined record is not returned.
        return unavailable("privacy_refusal", hosted_result.get("tokens"), privacy_refusal=refusal.codes)
    return result


def _ledger_requests(hosted: HostedExecutor) -> int:
    try:
        return int(strict_budget(hosted.budget_file, hosted.role)["roles"][hosted.role])
    except ValueError:
        return 0


def delegate(
    request: DelegationRequest, *, worker_runner: WorkerRunner | None = None,
    hosted_executor: HostedExecutor | None = None, escalation: Escalation | None = None,
) -> dict[str, Any]:
    """Run one bounded task and return only structured, caller-verifiable evidence.

    With `escalation`, a graded local failure gets one attempt by the prepared hosted executor.
    """
    run_id = f"delegate-{uuid.uuid4().hex}"

    def finish(result: dict[str, Any]) -> dict[str, Any]:
        return result if escalation is None else _local_only(result, escalation)

    if request.profile not in {"pi-local", HOSTED_EXECUTOR_PROFILE}:
        return finish(_delegation_result(request, {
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
        }, run_id, hosted=hosted_executor))
    try:
        request = _validate_request(request)
        if request.profile == HOSTED_EXECUTOR_PROFILE:
            if hosted_executor is None or request.model != hosted_executor.model or worker_runner is not None:
                raise ValueError("hosted executor requires the approved model and a prepared hosted binding")
        elif hosted_executor is not None:
            raise ValueError("hosted binding is only supported by pi-hosted-executor")
        if escalation is not None and (request.profile != "pi-local"):
            raise ValueError("escalation starts from the pi-local profile")
    except ValueError as error:
        return finish(_delegation_result(request, {
            "status": "error", "error": str(error), "profile": request.profile,
            "files_changed": [], "diff": "", "worker_test_runs": [],
            "worker_tool_executions": [], "independent_tests": {"passed": False},
            "tool_errors": 0, "tokens": {},
            "wall_time_seconds": 0.0,
            "scope": {"within_allowed_paths": False, "out_of_scope_paths": []},
        }, run_id, hosted=hosted_executor))

    started = time.monotonic()
    run_root: Path | None = None
    try:
        scratch_parent = request.scratch_dir.resolve()
        scratch_parent.mkdir(parents=True, exist_ok=True)
        run_root = Path(tempfile.mkdtemp(prefix="delegate-", dir=scratch_parent))
        attempt_root = run_root / "attempt"
        baseline_root = run_root / "baseline"
        prepared = prepare_repository(request.repo, request.ref, attempt_root)
        shutil.copytree(attempt_root, baseline_root, symlinks=True)
        solver_cache = None
        if request.module_cache is not None:
            solver_cache = stage_solver_go_modules(
                request.solver_dependency_root or baseline_root, request.module_cache, run_root / "solver-go-mod",
            )
        with attempt_turn():
            if hosted_executor is not None:
                worker = run_hosted_worker(
                    attempt_root, _worker_prompt(request), hosted=hosted_executor,
                    timeout_seconds=request.timeout_seconds, max_tokens=request.max_tokens, module_cache=solver_cache,
                    include_pytest=request.solver_dependency_root is None,
                )
            else:
                worker_request = replace(request, module_cache=solver_cache)
                worker = (worker_runner or _run_local_worker)(attempt_root, _worker_prompt(request), worker_request)
            document = _grade_attempt(
                request, prepared=prepared, run_root=run_root, attempt_root=attempt_root, baseline_root=baseline_root,
                worker=worker, hosted_executor=hosted_executor, started=started,
            )
        local_result = _delegation_result(request, document, run_id, hosted=hosted_executor)
        if escalation is None:
            return local_result
        return _escalate(
            request, local_result, escalation, run_id=run_id, prepared=prepared, run_root=run_root,
            attempt_root=attempt_root, baseline_root=baseline_root, solver_cache=solver_cache,
        )
    except (PrivacyRefusal, HostedProviderFailure):
        raise
    except (
        FileNotFoundError,
        OSError,
        RuntimeError,
        TimeoutError,
        ValueError,
        subprocess.SubprocessError,
    ) as error:
        return finish(_delegation_result(request, {
            "schema_version": 2,
            "status": "error",
            "error": f"{type(error).__name__}: {error}",
            "profile": request.profile,
            "files_changed": [],
            "diff": "",
            "worker_test_runs": [],
            "worker_tool_executions": [],
            "independent_tests": {"passed": False},
            "tool_errors": 0,
            "tokens": error.tokens if isinstance(error, HostedWorkerStop) else {},
            **({"worker_stop": error.kind, "worker_wall_time_seconds": error.wall_seconds,
                "worker_timed_out": error.kind == "timeout"} if isinstance(error, HostedWorkerStop) else {}),
            "wall_time_seconds": round(time.monotonic() - started, 3),
            "scope": {"within_allowed_paths": False, "out_of_scope_paths": []},
        }, run_id, hosted=hosted_executor))
    finally:
        if run_root is not None:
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
    result.add_argument(
        "--local-cap-seconds", type=int, default=DEFAULT_LOCAL_CAP_SECONDS,
        help="Stop the local worker after this many seconds and grade what it left",
    )
    result.add_argument(
        "--local-cap-tokens", type=int, default=DEFAULT_LOCAL_CAP_TOKENS,
        help="Stop the local worker once its prompt plus completion tokens reach this total, and grade what it left",
    )
    result.add_argument("--profile", default="pi-local", help="Supported value: pi-local")
    result.add_argument(
        "--base-url",
        help="Local server base URL (default: the settings file, else http://127.0.0.1:8080/v1)",
    )
    result.add_argument(
        "--model",
        help="Local model id (default: the settings file, else the one model the server lists)",
    )
    result.add_argument("--context-window", type=int)
    result.add_argument("--server-command", help="Optional exact inference-server launch command")
    result.add_argument("--machine-id", help="Machine id from scripts/probe_machine.py")
    result.add_argument("--max-tokens", type=int, default=profile_max_tokens)
    result.add_argument("--module-cache", type=Path)
    result.add_argument("--scratch-dir", type=Path, default=Path(tempfile.gettempdir()))
    result.add_argument(
        "--capture", nargs="?", const="", metavar="STORE",
        help="Record the run in the private capture store (default: $LOCALGAUGE_CAPTURE_STORE or ~/localgauge-capture)",
    )
    result.add_argument(
        "--produced-by", default="tom",
        help="Who wrote the task text, for the capture record: tom or orchestrator:<name>",
    )
    result.add_argument(
        "--escalate", type=Path, metavar="MANIFEST",
        help="If the local attempt fails its check, give it one try by the hosted executor in this implement route manifest",
    )
    result.add_argument("--budget-file", type=Path, help="Hosted request budget ledger for --escalate")
    result.add_argument(
        "--denylist", type=Path,
        help="With --escalate, a file of terms that must not reach the hosted executor, one per line",
    )
    result.add_argument(
        "--handoff-check-output", action="store_true",
        help="With --escalate, also send the last lines of the failed check to the hosted executor",
    )
    return result


def main(arguments: Sequence[str] | None = None) -> int:
    command = parser()
    args = command.parse_args(arguments)
    if args.escalate is not None and args.budget_file is None:
        command.error("--escalate requires --budget-file")
    if args.escalate is None and (args.budget_file is not None or args.handoff_check_output or args.denylist):
        command.error("--budget-file, --denylist and --handoff-check-output need --escalate")
    if args.escalate is not None and args.profile != "pi-local":
        command.error("--escalate starts from the pi-local profile")
    try:
        endpoint_settings.apply(args)
    except ValueError as error:
        print(f"settings: {error}", file=sys.stderr)
        return 2
    request = DelegationRequest(
        repo=args.repo,
        ref=args.ref,
        task=args.task,
        plan=args.plan,
        allowed_paths=tuple(args.allowed_paths),
        test_command=tuple(shlex.split(args.test_command)),
        timeout_seconds=args.timeout_seconds,
        local_cap_seconds=args.local_cap_seconds,
        local_cap_tokens=args.local_cap_tokens,
        profile=args.profile,
        base_url=args.base_url,
        model=args.model,
        context_window=args.context_window,
        max_tokens=args.max_tokens,
        module_cache=args.module_cache,
        scratch_dir=args.scratch_dir,
        server_command=args.server_command,
        machine_id=args.machine_id,
    )
    store = None
    if args.capture is not None or os.environ.get(capture_store.STORE_ENV):
        # Check the store before the run so a bad store never wastes a worker run.
        try:
            if not capture_store.PRODUCED_BY.fullmatch(args.produced_by):
                raise capture_store.CaptureError("--produced-by must be `tom` or `orchestrator:<name>`")
            store = capture_store.Store.open(capture_store.store_path(args.capture or None))
            denylist = os.environ.get(capture_store.DENYLIST_ENV)
            if denylist and not Path(denylist).is_file():
                raise capture_store.CaptureError(f"{capture_store.DENYLIST_ENV} does not name a file")
            if capture_store.is_hosted_profile(request.profile):
                source = capture_store.classify_source(store, request.repo)
                capture_store.refuse_hosted_private(source.visibility, request.profile)
        except (capture_store.CaptureError, OSError, ValueError) as error:
            print(f"capture: {error}", file=sys.stderr)
            return 2
    started_at = capture_store.utc_now()
    # Resolved now, so a run that fails during setup still names its start commit.
    start_commit = capture_store.resolve_start_commit(request.repo, request.ref) if store is not None else None
    escalation = None
    if args.escalate is not None:
        # Before any model call, so a missing binding never costs a local run.
        escalation = escalation_policy.prepare_escalation(
            args.escalate, args.budget_file, repo=request.repo, store=store,
            include_check_output=args.handoff_check_output, denylist=args.denylist,
        )
    try:
        document = delegate(request, escalation=escalation)
    except PrivacyRefusal as error:
        print(error.diagnostic, file=sys.stderr)
        return 2
    print(json.dumps(document, indent=2, sort_keys=True, allow_nan=False))
    if escalation is not None:
        block = document["escalation"]
        detail = f": {block['detail']}" if block.get("detail") else ""
        print(f"escalation: {block['status']} ({block['reason'] or document['route']}){detail}", file=sys.stderr)
    status = 0 if document["status"] == "passed" else 1
    if store is None:
        return status
    denylist = os.environ.get(capture_store.DENYLIST_ENV)
    if not denylist:
        print(f"capture: {capture_store.DENYLIST_ENV} is not set; private-term scan skipped", file=sys.stderr)
    try:
        captured = capture_store.record_delegate_run(
            store, repo=request.repo, task=request.task, plan=request.plan,
            allowed_paths=request.allowed_paths, test_command=request.test_command,
            timeout_seconds=request.timeout_seconds, record=document, started_at=started_at,
            produced_by=args.produced_by, denylist=Path(denylist) if denylist else None,
            start_commit=start_commit,
        )
    except (capture_store.CaptureError, OSError, ValueError) as error:
        print(f"capture: {error}", file=sys.stderr)
        return 3
    print(
        f"capture: run {captured.run_id} -> task {captured.task_id} ({captured.visibility}, {captured.repo})",
        file=sys.stderr,
    )
    return status


if __name__ == "__main__":
    raise SystemExit(main())
