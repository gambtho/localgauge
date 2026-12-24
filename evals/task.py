"""Prepare and independently verify disposable coding-task attempts."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class FixtureSpec:
    name: str
    task: str
    language: str
    test_command: tuple[str, ...]
    allowed_paths: tuple[str, ...]
    test_paths: tuple[str, ...]
    test_sha256: dict[str, str]
    file_snapshot: dict[str, str]


def snapshot_tree(root: Path) -> dict[str, str]:
    """Hash regular files and symlink targets without following links."""
    root = root.resolve()
    snapshot: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0] in {".git", ".pytest_cache"}:
            continue
        mode = path.lstat().st_mode
        if path.is_symlink():
            snapshot[relative.as_posix()] = "symlink:" + os.readlink(path)
        elif path.is_file():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            snapshot[relative.as_posix()] = f"file:{stat.S_IMODE(mode):04o}:{digest}"
        elif not path.is_dir():
            snapshot[relative.as_posix()] = f"special:{stat.S_IFMT(mode)}:{stat.S_IMODE(mode):04o}"
    return snapshot


def load_fixture_spec(fixture: Path) -> FixtureSpec:
    """Load the model-visible task statement and hash protected test files."""
    fixture = fixture.resolve()
    acceptance = json.loads((fixture / "acceptance.json").read_text())
    task = (fixture / "TASK.md").read_text().strip() + "\n"
    test_paths = tuple(acceptance["test_paths"])
    hashes = {
        relative: hashlib.sha256((fixture / relative).read_bytes()).hexdigest()
        for relative in test_paths
    }
    return FixtureSpec(
        name=acceptance["name"],
        task=task,
        language=acceptance.get("language", "go"),
        test_command=tuple(acceptance.get("test_command", ("go", "test", "./..."))),
        allowed_paths=tuple(acceptance["allowed_paths"]),
        test_paths=test_paths,
        test_sha256=hashes,
        file_snapshot=snapshot_tree(fixture),
    )


def _git_environment() -> dict[str, str]:
    environment = os.environ.copy()
    for name in list(environment):
        if name.startswith("GIT_"):
            environment.pop(name)
    environment.update({
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_PAGER": "cat",
        # Keep git from running automatic cleanup, which can delete loose objects
        # while the harness copies a task tree.
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "gc.auto",
        "GIT_CONFIG_VALUE_0": "0",
        "GIT_CONFIG_KEY_1": "maintenance.auto",
        "GIT_CONFIG_VALUE_1": "false",
    })
    return environment


def prepare_attempt(fixture: Path, destination: Path) -> Path:
    """Copy a fixture into a clean directory and create its baseline commit."""
    fixture = fixture.resolve()
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError(f"attempt destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(fixture, destination)
    git_env = _git_environment()
    subprocess.run(["git", "init", "-q", "--template="], cwd=destination, env=git_env, check=True)
    subprocess.run(["git", "config", "user.email", "eval@example.invalid"], cwd=destination, env=git_env, check=True)
    subprocess.run(["git", "config", "user.name", "Evaluation"], cwd=destination, env=git_env, check=True)
    subprocess.run(["git", "add", "."], cwd=destination, env=git_env, check=True)
    subprocess.run(
        ["git", "commit", "--no-gpg-sign", "-qm", "evaluation baseline"],
        cwd=destination,
        env=git_env,
        check=True,
    )
    return destination


def stop_process(process: subprocess.Popen[str] | None) -> tuple[str, str] | None:
    """Kill and reap a process group without leaving children behind."""
    if process is None:
        return None
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        return process.communicate(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _run_bounded(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: float,
    run_control=None,
):
    if run_control is not None and run_control.cancelled.is_set():
        raise KeyboardInterrupt
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    if run_control is not None:
        run_control.register(process)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
        if run_control is not None and run_control.cancelled.is_set():
            raise KeyboardInterrupt
        return process.returncode, stdout, stderr, False
    except subprocess.TimeoutExpired:
        output = stop_process(process)
        stdout, stderr = output or ("", "")
        return None, stdout, stderr, True
    except KeyboardInterrupt:
        stop_process(process)
        raise
    finally:
        if run_control is not None:
            run_control.unregister(process)


def verify_attempt(
    root: Path,
    spec: FixtureSpec,
    *,
    test_command: list[str] | None = None,
    test_timeout_seconds: float = 120,
    sandbox_command: Callable[[list[str]], list[str]] | None = None,
    run_control=None,
) -> dict[str, Any]:
    """Verify the submission; the sandbox launcher is runtime-only, not evidence."""
    root = root.resolve()
    command = ["go", "test", "./..."] if test_command is None else test_command
    env = os.environ.copy()
    env.update({"GOTOOLCHAIN": "local", "GOFLAGS": "-mod=mod", "GOPROXY": "off"})
    returncode, stdout, stderr, timed_out = _run_bounded(
        sandbox_command(command) if sandbox_command else command,
        cwd=root,
        env=env,
        timeout=test_timeout_seconds,
        run_control=run_control,
    )
    current_snapshot = snapshot_tree(root)
    changed_paths = sorted(
        path
        for path in set(spec.file_snapshot) | set(current_snapshot)
        if spec.file_snapshot.get(path) != current_snapshot.get(path)
    )
    out_of_scope = sorted(set(changed_paths) - set(spec.allowed_paths))
    hash_mismatches = sorted(
        relative
        for relative, expected in spec.test_sha256.items()
        if not (root / relative).is_file()
        or (root / relative).is_symlink()
        or hashlib.sha256((root / relative).read_bytes()).hexdigest() != expected
    )
    git_env = _git_environment()
    git_error: str | None = None
    git_options = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "diff", "--no-ext-diff", "--no-textconv"]
    safe_diff = [*git_options, "--binary", "HEAD", "--"]
    safe_stat = [*git_options, "--stat", "HEAD", "--"]
    try:
        if run_control is not None and run_control.cancelled.is_set():
            raise KeyboardInterrupt
        diff = subprocess.run(
            sandbox_command(safe_diff) if sandbox_command else safe_diff,
            cwd=root,
            env=git_env,
            text=True,
            capture_output=True,
            check=True,
            timeout=30,
        ).stdout
        if run_control is not None and run_control.cancelled.is_set():
            raise KeyboardInterrupt
        diff_stat = subprocess.run(
            sandbox_command(safe_stat) if sandbox_command else safe_stat,
            cwd=root,
            env=git_env,
            text=True,
            capture_output=True,
            check=True,
            timeout=30,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        diff = ""
        diff_stat = ""
        # Subprocess errors can include argv, including the sandbox's host bind paths.
        git_error = type(error).__name__ if sandbox_command else f"{type(error).__name__}: {error}"
    criteria: list[str] = []
    if timed_out:
        criteria.append("test_timed_out")
    elif returncode != 0:
        criteria.append("test_failed")
    if hash_mismatches:
        criteria.append("protected_test_hash_mismatch")
    if out_of_scope:
        criteria.append("diff_out_of_scope")
    if not changed_paths:
        criteria.append("no_implementation_diff")
    if git_error:
        criteria.append("git_diff_failed")
    return {
        "pass": not criteria,
        "failing_criteria": criteria,
        "changed_paths": changed_paths,
        "out_of_scope_paths": out_of_scope,
        "test_hash_mismatches": hash_mismatches,
        "test": {
            "command": command,
            "returncode": returncode,
            "timed_out": timed_out,
            "stdout": stdout,
            "stderr": stderr,
        },
        "git_diff_stat": diff_stat,
        "git_diff": diff,
        "git_diff_error": git_error,
    }
