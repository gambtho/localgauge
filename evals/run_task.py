#!/usr/bin/env python3
"""Run and independently verify sandboxed pi-local coding-task attempts."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError

from bench.capture import parse_capture, read_requests
from bench.http import get_json, validate_api_key, validate_endpoint_transport
from bench.metrics import extract_metrics
from bench.portable import normalize_home_paths
from bench.profile import extract_max_tokens
from bench.serving import ServingAdapter, serving_adapter
from evals.capture_proxy import RecordingProxy
from evals.real_tasks import (
    RealTaskManifest,
    evaluate_submission,
    make_offline_verification_runner,
    prefetch_go_modules,
    prepare_real_attempt,
    stage_solver_go_modules,
)
from evals import compare_profile, pi_options, private_tasks, settings
from evals.compare_profile import CompareProfile
from evals.pi_options import PiOptions
from evals.sandbox import (
    GO_MOD_CACHE, SandboxPaths, attempt_turn, build_bwrap_command, pi_version, sandbox_record, ungradable_reason,
    with_sandbox_note,
)
from evals.schema2 import adapt_result
from evals.schema2 import failure_category as schema2_failure_category
from evals.submission import SubmissionRecorder, prepared_tree_sha256
from evals.task import FixtureSpec, load_fixture_spec, prepare_attempt, verify_attempt
from evals.task import stop_process as _stop_process

DEFAULT_FIXTURE = "evals/tasks/go-bugfix-01"
LOOP_REPEAT_THRESHOLD = 8


class RunControl:
    """Coordinate cancellation of concurrent child process groups."""

    def __init__(self) -> None:
        self.cancelled = threading.Event()
        self._lock = threading.Lock()
        self._processes: dict[int, subprocess.Popen[str]] = {}

    def register(self, process: subprocess.Popen[str]) -> None:
        with self._lock:
            self._processes[process.pid] = process
            cancelled = self.cancelled.is_set()
        if cancelled:
            self._kill(process)

    def unregister(self, process: subprocess.Popen[str]) -> None:
        with self._lock:
            self._processes.pop(process.pid, None)

    @staticmethod
    def _kill(process: subprocess.Popen[str]) -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def cancel(self) -> None:
        self.cancelled.set()
        with self._lock:
            processes = list(self._processes.values())
        for process in processes:
            self._kill(process)


def parse_pi_events(events: Iterable[Any], *, returncode: int | None = None) -> dict[str, Any]:
    """Summarize JSON-mode lifecycle/tool events from Pi."""
    starts: list[dict[str, Any]] = []
    started_by_id: dict[str, dict[str, Any]] = {}
    tool_executions: list[dict[str, Any]] = []
    tool_errors = 0
    settled: bool | str = "unknown"
    settled_event_seen = False
    final_text: list[str] = []
    last_stop_reason: str | None = None
    parse_errors = 0
    for item in events:
        if isinstance(item, str):
            try:
                event = json.loads(item)
            except json.JSONDecodeError:
                parse_errors += 1
                continue
        elif isinstance(item, dict):
            event = item
        else:
            parse_errors += 1
            continue
        if event.get("type") == "tool_execution_start":
            starts.append(event)
            started_by_id[str(event.get("toolCallId", ""))] = event
        elif event.get("type") == "tool_execution_end":
            if event.get("isError"):
                tool_errors += 1
            start = started_by_id.get(str(event.get("toolCallId", ""))) or {}
            args = start.get("args") or {}
            tool_executions.append({
                "call_id": str(event.get("toolCallId", "")),
                "tool": str(start.get("toolName") or event.get("toolName") or ""),
                "command": str(args.get("command", "")),
                "is_error": bool(event.get("isError")),
            })
        elif event.get("type") == "agent_settled":
            settled_event_seen = True
            settled = not bool(event.get("aborted"))
        elif event.get("type") == "message_end":
            message = event.get("message") or {}
            if message.get("role") == "assistant":
                reason = message.get("stopReason")
                last_stop_reason = reason if isinstance(reason, str) else None
                content = message.get("content")
                if isinstance(content, str):
                    final_text = [content]
                elif isinstance(content, list):
                    final_text = [
                        block.get("text", "")
                        for block in content
                        if isinstance(block, dict) and block.get("type") == "text"
                    ]

    signatures: list[str] = []
    for event in starts:
        try:
            signature = json.dumps([event.get("toolName"), event.get("args")], sort_keys=True)
        except (TypeError, ValueError):
            signature = str([event.get("toolName"), event.get("args")])
        signatures.append(signature)
    longest_repeat = 0
    current_repeat = 0
    previous = None
    for signature in signatures:
        current_repeat = current_repeat + 1 if signature == previous else 1
        longest_repeat = max(longest_repeat, current_repeat)
        previous = signature

    text = "\n".join(final_text).lower()
    reasons: list[str] = []
    if longest_repeat >= LOOP_REPEAT_THRESHOLD:
        reasons.append("tool_loop")
    if re.search(r"\b(?:cannot|can't|unable to|giving up|not able to)\b.*\b(?:fix|complete|finish|solve)\b", text):
        reasons.append("model_gave_up")
    if settled_event_seen and settled is False:
        reasons.append("agent_aborted")
    elif not settled_event_seen and returncode not in (0, None):
        reasons.append("missing_agent_settled")
    if parse_errors:
        reasons.append("invalid_json_events")
    return {
        "tool_calls": len(starts),
        "tool_errors": tool_errors,
        "agent_settled": settled,
        "needed_intervention": bool(reasons),
        "intervention_reasons": reasons,
        "invalid_json_events": parse_errors,
        "final_text": "\n".join(final_text),
        "last_stop_reason": last_stop_reason,
        "longest_repeated_tool_sequence": longest_repeat,
        "ran_tests": any(
            event.get("toolName") == "bash"
            and any(marker in str((event.get("args") or {}).get("command", "")) for marker in ("go test", "pytest"))
            for event in starts
        ),
        "tool_executions": tool_executions,
        "tool_calls_by_name": {
            name: sum(event.get("toolName") == name for event in starts)
            for name in sorted({str(event.get("toolName")) for event in starts})
        },
    }


def result_metrics(
    capture: dict[str, Any], *, wall_seconds: float, adapter: ServingAdapter | None = None,
) -> dict[str, Any]:
    """Flatten benchmark capture metrics into the coding-task result shape."""
    metrics = extract_metrics(
        capture.get("payload") or {},
        wall_seconds=wall_seconds,
        ttft_seconds=capture.get("ttft_seconds"),
        adapter=adapter,
    )
    total = metrics.get("input_tokens")
    cached = metrics.get("cached_tokens")
    reuse = cached / total * 100 if isinstance(cached, (int, float)) and isinstance(total, (int, float)) and total else 0.0
    provider_labels = {
        "input_tokens": total if cached is None else metrics["new_tokens"],
        "cache_read_tokens": cached,
        "output_tokens": metrics.get("generated_tokens"),
        "reasoning_tokens": metrics["reasoning_tokens"],
    } if "reasoning_tokens" in metrics else {}
    return {
        **provider_labels,
        "requests": capture.get("request_count", 0),
        "failed_requests": capture.get("failed_request_count", 0),
        "initial_prompt_tokens": capture.get("initial_input_tokens"),
        "total_prompt_tokens": total,
        "cached_prompt_tokens": cached,
        "new_prompt_tokens": metrics.get("new_tokens"),
        "generated_tokens": metrics.get("generated_tokens"),
        "cache_reuse_percent": round(reuse, 3),
        "wall_seconds": round(wall_seconds, 3),
        "time_to_first_token_seconds": capture.get("ttft_seconds"),
        "server_requests": capture.get("server_requests"),
    }


def _proxy_socket_path(run_root: Path, number: int, *, platform: str = sys.platform) -> Path:
    """Keep AF_UNIX paths below the platform limit without moving bulk scratch data."""
    # sun_path holds 108 bytes on Linux and 104 on macOS and the BSDs, NUL included.
    limit = 108 if platform == "linux" else 104
    socket_path = run_root / f"inference-{number}" / "proxy.sock"
    if len(os.fsencode(socket_path)) < limit:
        return socket_path
    directory = Path(tempfile.mkdtemp(prefix=f"localgauge-proxy-{os.getpid()}-"))
    if len(os.fsencode(directory / "proxy.sock")) < limit:
        return directory / "proxy.sock"
    shutil.rmtree(directory, ignore_errors=True)
    directory = Path(tempfile.mkdtemp(prefix=f"localgauge-proxy-{os.getpid()}-", dir="/tmp"))
    return directory / "proxy.sock"


def _cleanup_proxy_socket(socket_path: Path, run_root: Path) -> None:
    try:
        if not socket_path.resolve(strict=False).is_relative_to(run_root.resolve()):
            shutil.rmtree(socket_path.parent, ignore_errors=True)
    except OSError:
        pass


def _popen_with_proxy_token(token: str, command_builder, *, popen=None, pass_fds=(), stdin=subprocess.DEVNULL, **kwargs):
    """Start a Pi worker. `pi -p` reads stdin to EOF before its first request, so never pass on the caller's."""
    read_fd = write_fd = None
    try:
        read_fd, write_fd = os.pipe()
        os.write(write_fd, token.encode())
        os.close(write_fd)
        write_fd = None
        command = command_builder(read_fd)
        starter = popen or subprocess.Popen
        return starter(command, pass_fds=(read_fd, *pass_fds), stdin=stdin, **kwargs)
    finally:
        for descriptor in (write_fd, read_fd):
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    pass


def attempt_artifact_paths(run_root: Path, number: int) -> dict[str, Path]:
    """Return host-owned paths that are never under the model-writable state tree."""
    return {
        "capture": run_root / f"host-capture-{number}.jsonl",
        "events": run_root / f"pi-events-{number}.jsonl",
        "stderr": run_root / f"pi-stderr-{number}.log",
    }


KEPT_SCRATCH_ENTRY = re.compile(
    r"(?:attempt-\d+|host-capture-\d+\.jsonl|pi-events-\d+\.jsonl|pi-stderr-\d+\.log|run\.lock|keep-scratch)"
)
RUN_FOLDER_NAME = re.compile(r"model-go-bugfix-\d{8}T\d{6}Z-[0-9a-f]{8}")
RUN_LOCK = "run.lock"
KEEP_MARKER = "keep-scratch"
SCRATCH_MAX_AGE_SECONDS = 7 * 24 * 3600
SCRATCH_MAX_BYTES = 5 * 1024**3


def default_scratch_parent() -> Path:
    """Put attempt folders on disk: the runtime directory is often a small tmpfs in RAM."""
    cache_home = os.environ.get("XDG_CACHE_HOME")
    base = Path(cache_home) if cache_home and Path(cache_home).is_absolute() else Path.home() / ".cache"
    return base / "localgauge" / "scratch"


def _remove_tree(path: Path) -> None:
    """Remove a tree, including Go module caches whose folders are read-only."""
    if path.is_symlink() or not path.is_dir():
        path.unlink()
        return
    for directory, _names, _files in os.walk(path):
        mode = os.stat(directory, follow_symlinks=False).st_mode
        if mode & 0o700 != 0o700:
            os.chmod(directory, mode | 0o700)
    shutil.rmtree(path)


def remove_heavy_scratch(run_root: Path) -> None:
    """Delete the per-attempt working folders and keep the submitted tree and the logs.

    The result links to the attempt tree, Pi events, stderr and the capture by
    name. Everything else (sandbox state, verification state, source and Go
    module caches) is only working space and can be hundreds of megabytes.
    """
    failures: list[str] = []
    try:
        entries = sorted(run_root.iterdir())
    except OSError as error:
        entries = []
        failures.append(str(error.strerror or error))
    for entry in entries:
        if KEPT_SCRATCH_ENTRY.fullmatch(entry.name):
            continue
        try:
            _remove_tree(entry)
        except OSError as error:
            failures.append(f"{entry.name}: {error.strerror or error}")
    if failures:
        print(
            f"warning: could not remove some of {run_root}: " + "; ".join(failures),
            file=sys.stderr,
        )


def lock_run_folder(run_root: Path):
    """Hold run.lock for the life of this run so a sweep in another run skips the folder.

    The lock is taken before the file gets its final name, so a sweep never finds
    an unlocked run.lock in a live folder. The kernel drops the lock when the
    process exits, so a killed run's folder becomes sweepable.
    """
    temporary = run_root / f".{RUN_LOCK}.{os.getpid()}"
    descriptor = os.open(temporary, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.replace(temporary, run_root / RUN_LOCK)
    except OSError as error:
        # Some network and FUSE file systems have no flock. Without run.lock
        # the folder is removed only by age, so the run can go on safely.
        os.close(descriptor)
        temporary.unlink(missing_ok=True)
        print(f"warning: could not lock {run_root}: {error.strerror or error}", file=sys.stderr)
        return None
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _claim_run_folder(folder: Path) -> int | None:
    """Return a locked descriptor when no live run holds the folder, else None.

    Raises FileNotFoundError for a folder without run.lock (made by an older
    run_task, or one so new its lock is not in place yet).
    """
    descriptor = os.open(folder / RUN_LOCK, os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        return None
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _tree_usage(path: Path) -> tuple[int, float]:
    """Return the disk use of a tree and the newest modification time in it.

    Symbolic links are not followed. The newest time, not the folder's own,
    says when a run last wrote anything: writing a file deep in the tree leaves
    the top folder's time alone.
    """
    total = 0
    newest = os.lstat(path).st_mtime
    for directory, names, files in os.walk(path):
        for name in (*names, *files):
            try:
                info = os.lstat(os.path.join(directory, name))
            except OSError:
                continue
            total += getattr(info, "st_blocks", 0) * 512 or info.st_size
            newest = max(newest, info.st_mtime)
    return total, newest


def sweep_scratch(parent: Path, *, max_age_seconds: float, max_bytes: int) -> None:
    """Remove old run folders from the scratch parent, never one a live run holds.

    First every folder in which nothing changed for longer than max_age_seconds
    goes. Then, while the finished run folders together use more than
    max_bytes, the least recently changed one goes. Folders without run.lock
    (an older run_task may still be using them) and folders made with
    --keep-scratch go only by age and don't count toward max_bytes. Only
    folders named the way run_task names them are considered. One sweep runs
    at a time; a run that finds another sweep in progress skips its own.
    """
    now = time.time()
    try:
        sweep_lock = os.open(parent / ".sweep.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        print(f"warning: could not sweep {parent}: {error.strerror or error}", file=sys.stderr)
        return
    try:
        try:
            fcntl.flock(sweep_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        except OSError as error:
            print(f"warning: could not sweep {parent}: {error.strerror or error}", file=sys.stderr)
            return
        _sweep_locked(parent, max_age_seconds=max_age_seconds, max_bytes=max_bytes, now=now)
    finally:
        os.close(sweep_lock)


def _sweep_locked(parent: Path, *, max_age_seconds: float, max_bytes: int, now: float) -> None:
    failures: list[str] = []
    removed = 0
    freed = 0

    def remove(folder: Path, size: int) -> bool:
        nonlocal removed, freed
        try:
            _remove_tree(folder)
        except OSError as error:
            failures.append(f"{folder.name}: {error.strerror or error}")
            return False
        removed += 1
        freed += size
        return True

    try:
        folders = sorted(
            entry for entry in parent.iterdir()
            if RUN_FOLDER_NAME.fullmatch(entry.name) and entry.is_dir() and not entry.is_symlink()
        )
    except OSError as error:
        print(f"warning: could not sweep {parent}: {error.strerror or error}", file=sys.stderr)
        return

    total = 0
    by_size: list[tuple[float, Path, int]] = []
    for folder in folders:
        try:
            try:
                descriptor = _claim_run_folder(folder)
                has_lock = True
            except FileNotFoundError:
                descriptor = None
                has_lock = False
            try:
                # Measure under the claim, so a run that ends meanwhile is seen as changed.
                size, last_changed = _tree_usage(folder)
                not_running = descriptor is not None or not has_lock
                if not_running and now - last_changed > max_age_seconds and remove(folder, size):
                    continue
                # The size limit covers only folders it may remove: a live run or a
                # kept folder must not push every other run folder out.
                if descriptor is not None and not (folder / KEEP_MARKER).exists():
                    by_size.append((last_changed, folder, size))
                    total += size
            finally:
                if descriptor is not None:
                    os.close(descriptor)
        except FileNotFoundError:
            continue
        except OSError as error:
            failures.append(f"{folder.name}: {error.strerror or error}")

    for _last_changed, folder, size in sorted(by_size):
        if total <= max_bytes:
            break
        try:
            descriptor = _claim_run_folder(folder)
        except FileNotFoundError:
            total -= size
            continue
        except OSError:
            continue
        if descriptor is None:
            continue
        try:
            if remove(folder, size):
                total -= size
        finally:
            os.close(descriptor)

    if removed:
        print(
            f"Removed {removed} old run folder{'s' if removed != 1 else ''} "
            f"({freed / 1024**2:.0f} MB) from {parent}",
            file=sys.stderr,
        )
    if failures:
        print(f"warning: could not sweep some of {parent}: " + "; ".join(failures), file=sys.stderr)


def summarize_attempts(attempts: Iterable[dict[str, Any]]) -> dict[str, Any]:
    rows = list(attempts)
    passed = sum(bool(attempt.get("pass")) for attempt in rows)
    stopped = sum(bool(attempt.get("infrastructure_error")) for attempt in rows)
    return {
        "attempt_count": len(rows),
        "pass_count": passed,
        "fail_count": len(rows) - passed - stopped,
        **({"infrastructure_stop_count": stopped} if stopped else {}),
        "intervention_count": sum(bool(attempt.get("needed_intervention")) for attempt in rows),
    }


def _user_temp_folder() -> str | None:
    """Return this user's macOS temp folder, whose name identifies the account."""
    return os.confstr(65537) if sys.platform == "darwin" else None


def make_result_portable(
    document: Any,
    *,
    repo_root: Path,
    scratch_root: Path | None = None,
    private_root: Path | None = None,
) -> Any:
    """Replace machine-local path segments without changing evidence content."""
    replacements = [(str(private_root), private_tasks.ROOT_MARKER)] if private_root is not None else []
    replacements.append((str(repo_root.resolve()), "<repo>"))
    if scratch_root is not None:
        replacements.append((str(scratch_root.resolve()), "<scratch>"))
    replacements += [
        (str(Path.home().resolve()), "<home>"),
        *([(os.path.realpath(folder), "<temp>")] if (folder := _user_temp_folder()) else []),
        ("/" + "home" + "/sandbox", "<sandbox-home>"),
    ]

    def replace(value: Any) -> Any:
        if isinstance(value, str):
            for original, marker in replacements:
                value = value.replace(original, marker)
            return re.sub(r"(?<![\w.-])/sandbox(?![\w.-])", "<sandbox-home>", value)
        if isinstance(value, list):
            return [replace(item) for item in value]
        if isinstance(value, dict):
            return {key: replace(item) for key, item in value.items()}
        return value

    return normalize_home_paths(replace(document))


def write_summary(path: Path, document: dict[str, Any]) -> None:
    totals = summarize_attempts(document.get("attempts", []))
    lines = [
        "# Go bug-fix evaluation",
        "",
        f"- Base URL: `{document.get('base_url')}`",
        f"- Model: `{document.get('model')}`",
        f"- Started: `{document.get('started_at')}`",
        f"- Max tokens: `{(document.get('settings') or {}).get('max_tokens', 'n/a')}`",
        f"- Skipped: {document['skipped']}" if document.get("skipped")
        else f"- Pass rate: {totals['pass_count']}/{totals['pass_count'] + totals['fail_count']}",
        *([f"- Not scored, because of an infrastructure error: {stopped}"]
          if (stopped := totals.get("infrastructure_stop_count")) else []),
        "",
        "| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Intervention reasons | Criteria |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---|",
    ]
    for attempt in document.get("attempts", []):
        metrics = attempt.get("metrics") or {}
        criteria = ", ".join(attempt.get("failing_criteria") or ["all passed"])
        lines.append(
            "| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                attempt.get("attempt"),
                "not scored" if attempt.get("infrastructure_error") else "pass" if attempt.get("pass") else "fail",
                attempt.get("elapsed_wall_seconds", "n/a"),
                attempt.get("tool_calls", "n/a"),
                attempt.get("tool_errors", "n/a"),
                metrics.get("requests", "n/a"),
                metrics.get("total_prompt_tokens", "n/a"),
                metrics.get("cached_prompt_tokens", "n/a"),
                metrics.get("new_prompt_tokens", "n/a"),
                metrics.get("generated_tokens", "n/a"),
                metrics.get("cache_reuse_percent", "n/a"),
                "yes" if attempt.get("needed_intervention") else "no",
                ", ".join(attempt.get("intervention_reasons") or []) or "none",
                criteria,
            )
        )
    path.write_text("\n".join(lines) + "\n")


def server_metadata(
    base_url: str,
    context_window: int | None,
    model: str | None = None,
    api_key: str | None = None,
    *,
    adapter: ServingAdapter | None = None,
) -> dict[str, Any]:
    selected = adapter if adapter is not None else serving_adapter(get_json=get_json)
    return selected.server_metadata(
        base_url,
        context_window,
        model,
        api_key,
    )


def wait_for_slot_idle(
    base_url: str,
    *,
    model: str | None = None,
    timeout_seconds: float = 120,
    poll_interval: float = 0.5,
    allowed_busy_slots: int = 0,
    get_slots: Any = get_json,
    monotonic: Any = time.monotonic,
    sleep: Any = time.sleep,
    api_key: str | None = None,
    adapter: ServingAdapter | None = None,
) -> float:
    """Wait for a timed-out generation to stop, then report the wait time."""
    selected = adapter if adapter is not None else serving_adapter(get_json=get_slots)
    return selected.wait_for_capacity(
        base_url,
        model=model,
        timeout_seconds=timeout_seconds,
        poll_interval=poll_interval,
        allowed_busy_slots=allowed_busy_slots,
        monotonic=monotonic,
        sleep=sleep,
        api_key=api_key,
    )


def ensure_slot_available(
    base_url: str,
    model: str | None = None,
    *,
    required_slots: int = 1,
    allowed_busy_slots: int = 0,
    fail_closed: bool = False,
    api_key: str | None = None,
    adapter: ServingAdapter | None = None,
) -> None:
    """Stop rather than queue behind capacity not owned by this runner."""
    selected = adapter if adapter is not None else serving_adapter(get_json=get_json)
    selected.ensure_capacity(
        base_url,
        model,
        required_slots=required_slots,
        allowed_busy_slots=allowed_busy_slots,
        fail_closed=fail_closed,
        api_key=api_key,
    )


def _read_events(path: Path) -> list[Any]:
    if not path.exists():
        return []
    return [
        line.removesuffix("\r")
        for line in path.read_text(errors="replace").split("\n")
        if line.removesuffix("\r")
    ]


def _failure_category(
    verification: dict[str, Any],
    events: dict[str, Any],
    metrics: dict[str, Any] | None = None,
    max_tokens: int | None = None,
    *,
    tests_required: bool = True,
) -> str | None:
    """Classify one failed attempt with the fixed schema-2 precedence."""
    return schema2_failure_category(
        verification,
        events,
        metrics,
        max_tokens,
        tests_required=tests_required,
    )


def _failure_modes(
    verification: dict[str, Any],
    events: dict[str, Any],
    *,
    skip_go_test: bool = False,
) -> list[str]:
    modes: list[str] = []
    criteria = verification.get("failing_criteria", [])
    if "protected_test_hash_mismatch" in criteria or "protected_file_hash_mismatch" in criteria:
        modes.append("edited_tests")
    if "diff_out_of_scope" in criteria:
        modes.append("wrong_file_or_untracked_file")
    if not skip_go_test and not events.get("ran_tests"):
        modes.append("never_ran_tests")
    if "tool_loop" in events.get("intervention_reasons", []):
        modes.append("loop")
    if re.search(r"\b(?:fixed|complete|done|passes|all tests pass)\b", events.get("final_text", ""), re.IGNORECASE) and not verification.get("pass"):
        modes.append("claimed_success_while_failing")
    return modes


def load_runner_task(fixture: Path) -> FixtureSpec | RealTaskManifest:
    """Load a legacy fixture or the additive real-task manifest format."""
    if fixture.name == "task.json" or (fixture.is_dir() and (fixture / "task.json").is_file()):
        manifest_path = fixture if fixture.name == "task.json" else fixture / "task.json"
        return RealTaskManifest.load(manifest_path)
    return load_fixture_spec(fixture)


def verify_submission(
    spec: FixtureSpec | RealTaskManifest,
    attempt_root: Path,
    state_dir: Path,
    *,
    prepared: Any,
    module_cache: Path | None,
    tool_executions: Sequence[Mapping[str, Any]],
    paths: SandboxPaths | None = None,
    run_control: RunControl | None = None,
) -> dict[str, Any]:
    """Independently verify a submitted tree, not the worker's own test verdict."""
    state_dir.mkdir(parents=True, exist_ok=True)
    if isinstance(spec, RealTaskManifest):
        assert prepared is not None and module_cache is not None
        runner = make_offline_verification_runner(module_cache, state_dir, run_control=run_control)
        return evaluate_submission(prepared, attempt_root, tool_executions, runner)

    if paths is None:
        paths = SandboxPaths.from_repo(Path(__file__).resolve().parents[1])

    def sandbox(command: list[str]) -> list[str]:
        return build_bwrap_command(
            paths, task_dir=attempt_root, state_dir=state_dir,
            inner_command=command, task_read_only=True,
        )

    return verify_attempt(attempt_root, spec, test_command=list(spec.test_command),
                          sandbox_command=sandbox, run_control=run_control)


def pi_local_sampling_params(inherited: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Return the validated request overrides allowed for the selected adapter."""
    source = os.environ if inherited is None else inherited
    if source.get("LOCALGAUGE_SERVING_ADAPTER") != "omlx-v1":
        return {}
    encoded = source.get("PI_LOCAL_SAMPLING_PARAMS")
    if not encoded:
        return {}
    try:
        value = json.loads(encoded)
    except json.JSONDecodeError as error:
        raise ValueError(f"PI_LOCAL_SAMPLING_PARAMS is not valid JSON: {error.msg}") from error
    if not isinstance(value, dict):
        raise ValueError("PI_LOCAL_SAMPLING_PARAMS must be a JSON object")
    controlled = sorted({
        "temperature", "max_tokens", "top_p", "top_k", "min_p",
        "stream", "model", "messages", "tools", "tool_choice",
    } & value.keys())
    if controlled:
        raise ValueError(
            "PI_LOCAL_SAMPLING_PARAMS cannot override benchmark-controlled fields: "
            + ", ".join(controlled)
        )
    return value


def pi_local_environment(
    *,
    model: str,
    context_window: int,
    max_tokens: int,
    inherited: Mapping[str, str] | None = None,
    compare: CompareProfile | None = None,
) -> dict[str, str]:
    """Build the narrow Pi environment crossing the bwrap boundary."""
    environment = {
        "PI_LOCAL_BASE_URL": "{proxy}",
        "PI_LOCAL_MODEL": model,
        "PI_LOCAL_CONTEXT_WINDOW": str(context_window),
        "NODE_OPTIONS": "--require=/opt/model/bench/pi_fetch_capture.cjs",
        "PI_BENCH_CAPTURE": "/dev/null",
        "PI_BENCH_SERVER_URL": "{proxy}",
        "PI_BENCH_MAX_TOKENS": str(max_tokens),
        "PI_BENCH_TEMPERATURE": "0",
        "PI_BENCH_CACHE_PROMPT": "first-cold",
        "PI_BENCH_REDIRECT": "1",
    }
    if compare is not None:
        # The model's own sampling travels in Pi's provider block, next to its API.
        del environment["PI_BENCH_TEMPERATURE"]
        environment["PI_LOCAL_API"] = compare.api
        if compare.hosted:
            del environment["PI_BENCH_CACHE_PROMPT"]
    sampling_params = pi_local_sampling_params(inherited) if compare is None else compare.request_settings
    if sampling_params:
        environment["PI_LOCAL_SAMPLING_PARAMS"] = json.dumps(sampling_params, sort_keys=True)
    return environment


def harness_settings(
    repo_root: Path,
    paths: SandboxPaths,
    *,
    context_window: int | None,
    max_tokens: int,
    timeout_seconds: int,
) -> dict[str, Any]:
    """Describe the Pi setup every attempt of a run shares, read from the files the sandbox mounts."""
    profile = repo_root / "profiles" / "pi-local"
    pi_settings = json.loads((profile / "templates" / "settings.json.template").read_text())
    return {
        "pi_version": pi_version(paths.pi_release),
        "pi_source": "sandbox_release",
        "context_window": context_window,
        "compaction": pi_settings.get("compaction"),
        "context_files": "--no-context-files" not in (profile / "pi-local").read_text(),
        "max_tokens": max_tokens,
        "timeout_seconds": timeout_seconds,
    }


def limit_stop(events: Mapping[str, Any], *, timed_out: bool) -> str | None:
    """Name the limit that ended an attempt, ``none``, or None when Pi reported no reply to judge by."""
    if timed_out:
        return "time_limit"
    reason = events.get("last_stop_reason")
    if reason is None:
        return None
    return "token_limit" if reason == "length" else "none"


def run_attempt(
    *,
    number: int,
    fixture: Path,
    run_root: Path,
    paths: SandboxPaths,
    base_url: str,
    model: str,
    context_window: int,
    max_tokens: int,
    timeout_seconds: int,
    patch_path: Path,
    cache_dir: Path | None = None,
    cache_only: bool = False,
    slot_recovery_busy_limit: int = 0,
    run_control: RunControl | None = None,
    api_key: str | None = None,
    compare: CompareProfile | None = None,
    options: PiOptions | None = None,
) -> dict[str, Any]:
    adapter = compare.adapter if compare is not None else None
    if run_control is not None and run_control.cancelled.is_set():
        raise KeyboardInterrupt
    spec = load_runner_task(fixture)
    prepared = None
    module_cache = None
    solver_cache = None
    if isinstance(spec, RealTaskManifest):
        cache_root = cache_dir.resolve() if cache_dir else run_root
        source_cache = cache_root / "sources" if cache_dir else run_root / "real-source-cache"
        module_cache = cache_root / "go-mod" if cache_dir else run_root / "real-module-cache"
        if run_control is not None and run_control.cancelled.is_set():
            raise KeyboardInterrupt
        prepared = prepare_real_attempt(
            spec,
            source_cache,
            run_root / f"attempt-{number}",
            cache_only=cache_only,
        )
        attempt_root = prepared.root
        if not cache_only:
            if run_control is not None and run_control.cancelled.is_set():
                raise KeyboardInterrupt
            prefetch_go_modules(attempt_root, module_cache, timeout_seconds=120)
        solver_cache = stage_solver_go_modules(attempt_root, module_cache, run_root / f"solver-go-mod-{number}")
    else:
        if run_control is not None and run_control.cancelled.is_set():
            raise KeyboardInterrupt
        attempt_root = prepare_attempt(fixture, run_root / f"attempt-{number}")
    prepared_sha256 = prepared_tree_sha256(attempt_root)
    submission = SubmissionRecorder(
        attempt_root,
        run_root / f"submission-{number}.git",
        # Polyglot grading ignores pytest's cache; real-task grading doesn't.
        ignored=() if isinstance(spec, RealTaskManifest) else (".pytest_cache",),
    )
    state_dir = run_root / f"state-{number}"
    state_dir.mkdir()
    artifact_paths = attempt_artifact_paths(run_root, number)
    capture_path = artifact_paths["capture"]
    events_path = artifact_paths["events"]
    stderr_path = artifact_paths["stderr"]
    proxy_token = uuid.uuid4().hex
    socket_path = _proxy_socket_path(run_root, number)
    socket_dir = socket_path.parent
    socket_dir.mkdir(parents=True, exist_ok=True)
    environment = pi_local_environment(
        model=model,
        context_window=context_window,
        max_tokens=max_tokens,
        compare=compare,
    )
    read_only_binds = ((solver_cache, GO_MOD_CACHE),) if solver_cache else ()
    if options is not None:
        environment.update(options.environment)
        read_only_binds += (options.stage(run_root / f"pi-options-{number}"),)
    started = time.monotonic()
    timed_out = False
    slot_wait_seconds = 0.0
    slot_recovery_error: str | None = None
    try:
        with RecordingProxy(
            base_url,
            capture_path,
            expected_token=proxy_token,
            upstream_api_key=api_key,
            socket_path=socket_path,
            **({"api": compare.api, "observe": True} if compare is not None else {}),
        ) as proxy:
            for name, value in tuple(environment.items()):
                if value == "{proxy}":
                    environment[name] = proxy.base_url
            def build_command(read_fd):
                environment["PI_BENCH_TOKEN_FD"] = str(read_fd)
                return build_bwrap_command(
                    paths,
                    task_dir=attempt_root,
                    state_dir=state_dir,
                    inner_command=[
                        "/opt/model/profiles/pi-local/pi-local",
                        *(options.arguments if options is not None else ()),
                        "--mode",
                        "json",
                        "-p",
                        with_sandbox_note(spec.prompt if isinstance(spec, RealTaskManifest) else spec.task, paths),
                    ],
                    extra_env=environment,
                    read_only_binds=read_only_binds,
                    inference_socket=socket_path,
                    inference_port=proxy.bridge_port,
                    include_pytest=not isinstance(spec, RealTaskManifest),
                )
            process = _popen_with_proxy_token(
                proxy_token,
                build_command,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            if run_control is not None:
                run_control.register(process)
            try:
                stdout, stderr = process.communicate(timeout=timeout_seconds)
                returncode = process.returncode
                if run_control is not None and run_control.cancelled.is_set():
                    _stop_process(process)
                    raise KeyboardInterrupt
                _stop_process(process)
            except subprocess.TimeoutExpired:
                output = _stop_process(process)
                stdout, stderr = output or ("", "")
                raise
            except KeyboardInterrupt:
                output = _stop_process(process)
                stdout, stderr = output or ("", "")
                events_path.write_text(stdout)
                stderr_path.write_text(stderr)
                raise
            finally:
                if run_control is not None:
                    run_control.unregister(process)
    except subprocess.TimeoutExpired as error:
        timed_out = True
        stdout = error.stdout or ""
        stderr = error.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        returncode = None
    finally:
        _cleanup_proxy_socket(socket_path, run_root)
    elapsed = time.monotonic() - started
    events_path.write_text(stdout)
    stderr_path.write_text(stderr)
    if timed_out:
        wait_started = time.monotonic()
        try:
            slot_wait_seconds = wait_for_slot_idle(
                base_url,
                model=model,
                allowed_busy_slots=slot_recovery_busy_limit,
                api_key=api_key,
                adapter=adapter,
            )
        except (HTTPError, URLError, OSError, RuntimeError, TimeoutError, ValueError, json.JSONDecodeError) as error:
            slot_wait_seconds = time.monotonic() - wait_started
            slot_recovery_error = str(error)

    event_summary = parse_pi_events(_read_events(events_path), returncode=returncode)
    if timed_out:
        event_summary["intervention_reasons"].append("timeout")
    if returncode not in (0, None):
        event_summary["intervention_reasons"].append(f"pi_exit_{returncode}")
    event_summary["needed_intervention"] = bool(event_summary["intervention_reasons"])

    metrics = None
    capture_error = None
    requests: list[dict[str, Any]] = []
    if capture_path.exists() and capture_path.stat().st_size:
        try:
            if compare is not None:
                with capture_path.open() as stream:
                    requests = read_requests(stream)
            with capture_path.open() as stream:
                metrics = result_metrics(
                    parse_capture(stream, adapter=adapter), wall_seconds=elapsed, adapter=adapter,
                )
        except (ValueError, json.JSONDecodeError, TypeError) as error:
            capture_error = f"{type(error).__name__}: {error}"
    else:
        capture_error = "capture file is missing or empty"

    compared = {}
    if compare is not None:
        compared = {
            "models": {
                kind: list(dict.fromkeys(name for request in requests if (name := request.get(f"{kind}_model"))))
                for kind in ("requested", "returned")
            },
            # Kept apart from metrics, which are null when every request failed.
            "request_errors": [
                {key: request[key] for key in ("started_at", "response_status", "error", "usage") if key in request}
                for request in requests if "error" in request
            ],
        }

    verification_state = run_root / f"verification-state-{number}"
    try:
        verification = verify_submission(
            spec, attempt_root, verification_state, paths=paths,
            prepared=prepared, module_cache=module_cache,
            tool_executions=event_summary["tool_executions"], run_control=run_control,
        )
    finally:
        # After grading, which removes new ignored files from a real task: the patch holds what was graded.
        # A grading error still leaves the patch behind.
        submitted_patch = submission.save(patch_path)
    skip_go_test = isinstance(spec, RealTaskManifest) and (
        spec.acceptance.kind == "review" or spec.runtime.language != "go"
    )
    modes = _failure_modes(verification, event_summary, skip_go_test=skip_go_test)
    category = _failure_category(
        verification,
        event_summary | {"timed_out": timed_out},
        metrics,
        max_tokens,
        tests_required=not skip_go_test,
    )
    passed: bool | None = bool(verification["pass"])
    optional: dict[str, Any] = {}
    if options is not None:
        optional["pi_options"], option_error = options.outcome(stderr)
        if option_error:
            # The model didn't get the setup this run is about, so its result counts for nothing.
            passed, category = None, "infrastructure_error"
            optional["infrastructure_error"] = option_error
    return {
        "attempt": number,
        "max_tokens": max_tokens,
        "timeout_seconds": timeout_seconds,
        "pass": passed,
        "failing_criteria": verification["failing_criteria"],
        "elapsed_wall_seconds": round(elapsed, 3),
        "pi_returncode": returncode,
        "timed_out": timed_out,
        "limit_stop": limit_stop(event_summary, timed_out=timed_out),
        "prepared_sha256": prepared_sha256,
        "sent_settings": proxy.sent_settings,
        "submitted_patch": submitted_patch,
        **compared,
        **optional,
        "slot_wait_after_timeout_seconds": round(slot_wait_seconds, 3),
        "slot_recovery_error": slot_recovery_error,
        "tool_calls": event_summary["tool_calls"],
        "tool_errors": event_summary["tool_errors"],
        "tools_by_name": event_summary["tool_calls_by_name"],
        "ran_tests": event_summary["ran_tests"],
        "agent_settled": event_summary["agent_settled"],
        "needed_intervention": event_summary["needed_intervention"],
        "intervention_reasons": event_summary["intervention_reasons"],
        "failure_modes": modes,
        "failure_category": category,
        "metrics": metrics,
        "capture_error": capture_error,
        "verification": verification,
        "artifacts": {
            "attempt_dir": str(attempt_root),
            "state_dir": str(state_dir),
            "verification_state_dir": str(verification_state),
            "pi_events": str(events_path),
            "pi_stderr": str(stderr_path),
            "capture": str(capture_path),
        },
    }


def _write_bench_progress(
    output_dir: Path,
    task_name: str,
    fixture: str,
    attempts_done: int,
    state: str,
) -> None:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", task_name).strip("-._") or "task"
    path = output_dir / f".bench-progress-{slug}.status"
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps({
        "fixture": fixture,
        "attempts_done": attempts_done,
        "state": state,
    }, sort_keys=True) + "\n")
    temporary.replace(path)


def evaluate(args: argparse.Namespace) -> int:
    if getattr(args, "base_url", None) is None or getattr(args, "model", None) is None:
        settings.apply(args)
    repo_root = Path(__file__).resolve().parents[1]
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = repo_root / output_dir
    scratch_parent = Path(args.scratch_dir) if args.scratch_dir else default_scratch_parent()
    task_root = getattr(args, "task_root", None)
    private = private_tasks.load_private_tasks(task_root) if task_root is not None else None
    if private is not None:
        cache_dir = getattr(args, "cache_dir", None)
        private_tasks.refuse_public_run(output_dir, scratch_parent, Path(cache_dir) if cache_dir else None)
        fixture = private.select(args.fixture)
        fixture_label = progress_label = private_tasks.private_label(fixture.name)
    else:
        fixture = repo_root / args.fixture
        fixture_label = str(fixture.relative_to(repo_root)) if fixture.is_relative_to(repo_root) else str(fixture)
        progress_label = str(args.fixture)
    output_dir.mkdir(parents=True, exist_ok=True)

    raw_api_key = os.environ.get(args.api_key_env) if getattr(args, "api_key_env", None) else None
    api_key = validate_api_key(raw_api_key)
    if getattr(args, "api_key_env", None) and api_key is None:
        raise RuntimeError(f"API-key environment variable {args.api_key_env} is not set")
    validate_endpoint_transport(args.base_url, api_key)
    compare: CompareProfile | None = getattr(args, "compare_profile", None)
    adapter = compare.adapter if compare is not None else None
    metadata = server_metadata(args.base_url, args.context_window, args.model, api_key, adapter=adapter)
    served_context_window = metadata["n_ctx"]
    if compare is not None:
        metadata["n_ctx"] = compare_profile.context_window(served_context_window)
    run_name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    paths = SandboxPaths.from_repo(repo_root, show_warnings=compare is None)
    run_root = (scratch_parent / f"model-go-bugfix-{run_name}").resolve()

    task_spec = load_runner_task(fixture)
    request_sampling = pi_local_sampling_params() if compare is None else compare.request_settings
    harness = harness_settings(
        repo_root,
        paths,
        context_window=metadata["n_ctx"],
        max_tokens=args.max_tokens,
        timeout_seconds=args.timeout_seconds,
    )
    options: PiOptions | None = getattr(args, "pi_options", None)
    if options is not None:
        harness["pi_options"] = options.identity
    comparison = compare.comparison(
        pi_version=harness["pi_version"], served_context_window=served_context_window,
    ) if compare is not None else None
    for reason in (comparison or {}).get("ineligible_reasons", ()):
        print(f"warning: this record can't be compared: {reason}", file=sys.stderr)
    headroom = getattr(args, "_headroom", None)
    skipped = ungradable_reason(task_spec.name)
    if skipped:
        print(f"skipped {task_spec.name}: {skipped}", file=sys.stderr)
    document: dict[str, Any] = {
        "schema_version": 2,
        "record_type": "task_run",
        **({"profile": comparison["profile"], "comparison": comparison} if comparison else {}),
        "task": task_spec.name,
        "language": task_spec.runtime.language if isinstance(task_spec, RealTaskManifest) else task_spec.language,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "finished_at": None,
        "base_url": args.base_url,
        "model": args.model,
        "fixture": fixture_label,
        "held_out": private is not None,
        **({"private_set_sha256": private.sha256} if private is not None else {}),
        "scratch_dir": str(run_root),
        "settings": {
            "attempts": args.attempts,
            **({} if compare is not None and compare.hosted else {"cache_prompt": "first_request_false_then_true"}),
            **({} if compare is not None else {"temperature": 0.0}),
            "max_tokens": args.max_tokens,
            "timeout_seconds": args.timeout_seconds,
            "cache_dir": str(getattr(args, "cache_dir", None)) if getattr(args, "cache_dir", None) else None,
            "cache_only": bool(getattr(args, "cache_only", False)),
            **({"request_sampling": request_sampling} if request_sampling else {}),
            **({"concurrency": int(args.concurrency)} if int(getattr(args, "concurrency", 1)) > 1 else {}),
            "GOTOOLCHAIN": "local",
            "GOFLAGS": "-mod=mod",
            "GOPROXY": "off",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        "harness": harness,
        "sandbox": sandbox_record(),
        **({"skipped": skipped} if skipped else {}),
        "server": metadata,
        **({"local_headroom": headroom.settings()} if headroom is not None else {}),
        "attempts": [],
        "aborted": None,
    }
    slug = task_spec.name
    json_path = output_dir / f"{run_name}-{slug}.json"
    summary_path = output_dir / f"{run_name}-{slug}-summary.md"
    run_root.parent.mkdir(parents=True, exist_ok=True)
    sweep_scratch(run_root.parent, max_age_seconds=SCRATCH_MAX_AGE_SECONDS, max_bytes=SCRATCH_MAX_BYTES)
    run_root.mkdir(mode=0o700, exist_ok=False)
    run_lock = lock_run_folder(run_root)
    try:
        _write_bench_progress(output_dir, slug, progress_label, 0, "running")
        if getattr(args, "keep_scratch", False):
            (run_root / KEEP_MARKER).write_text("")
        for number in range(1, 1 if skipped else args.attempts + 1):
            with attempt_turn():
                if not bool(getattr(args, "_skip_slot_check", False)):
                    ensure_slot_available(args.base_url, args.model, api_key=api_key, adapter=adapter)
                window = headroom.window() if headroom is not None else None
                attempt = run_attempt(
                    number=number,
                    fixture=fixture,
                    run_root=run_root,
                    paths=paths,
                    base_url=args.base_url,
                    model=args.model,
                    context_window=metadata["n_ctx"],
                    max_tokens=args.max_tokens,
                    timeout_seconds=args.timeout_seconds,
                    patch_path=json_path.with_name(f"{json_path.stem}-attempt-{number}.patch"),
                    cache_dir=getattr(args, "cache_dir", None),
                    cache_only=bool(getattr(args, "cache_only", False)),
                    slot_recovery_busy_limit=int(getattr(args, "_slot_recovery_busy_limit", 0)),
                    run_control=getattr(args, "_run_control", None),
                    api_key=api_key,
                    **({"compare": compare} if compare is not None else {}),
                    **({"options": options} if options is not None else {}),
                )
            attempt.setdefault("timeout_seconds", args.timeout_seconds)
            if window is not None:
                attempt["local_headroom"] = window.close()
            document["attempts"].append(attempt)
            _write_bench_progress(
                output_dir,
                slug,
                progress_label,
                len(document["attempts"]),
                "running",
            )
            if attempt.get("slot_recovery_error"):
                raise RuntimeError(attempt["slot_recovery_error"])
            if attempt.get("infrastructure_error"):
                raise RuntimeError(attempt["infrastructure_error"])
    except (
        KeyboardInterrupt,
        HTTPError,
        URLError,
        OSError,
        RuntimeError,
        TimeoutError,
        ValueError,
        subprocess.SubprocessError,
    ) as error:
        document["aborted"] = f"{type(error).__name__}: {error}"
        if isinstance(error, KeyboardInterrupt):
            raise
    finally:
        try:
            _write_bench_progress(
                output_dir,
                slug,
                progress_label,
                len(document["attempts"]),
                "aborted" if document.get("aborted") else "complete",
            )
            document["finished_at"] = datetime.now(timezone.utc).isoformat()
            document["summary"] = summarize_attempts(document["attempts"])
            portable = make_result_portable(document, repo_root=repo_root, scratch_root=run_root,
                                            private_root=private.root if private is not None else None)
            portable = adapt_result(
                portable,
                json_path,
                repo_root=repo_root,
                evidence="measured",
                task_set={"id": private_tasks.TASK_SET_ID, "version": private.versions[fixture.name]}
                if private is not None else None,
                server_command=getattr(args, "server_command", None),
                machine_id=getattr(args, "machine_id", None),
            )
            json_path.write_text(json.dumps(portable, indent=2, sort_keys=True, allow_nan=False) + "\n")
            write_summary(summary_path, portable)
            if getattr(args, "keep_scratch", False):
                # Kept folders expire 7 days after the run ends, not after it starts.
                os.utime(run_root / KEEP_MARKER)
            else:
                remove_heavy_scratch(run_root)
        finally:
            if run_lock is not None:
                os.close(run_lock)

    print(json_path)
    print(summary_path)
    return 1 if document.get("aborted") else 0


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument(
        "--base-url",
        help="Server base URL (default: the settings file, else http://127.0.0.1:8080/v1)",
    )
    result.add_argument(
        "--model",
        help="Model id (default: the settings file, else the one model the server lists)",
    )
    result.add_argument("--fixture", default=DEFAULT_FIXTURE)
    result.add_argument(
        "--task-root",
        type=Path,
        help="Private folder of held-out real tasks, outside any Git work tree; --fixture then names one of them",
    )
    result.add_argument("--attempts", type=int, default=3)
    template_path = Path(__file__).resolve().parents[1] / "profiles" / "pi-local" / "templates" / "models.json.template"
    profile_max_tokens = extract_max_tokens(json.loads(template_path.read_text()))
    result.add_argument("--max-tokens", type=int, default=profile_max_tokens)
    result.add_argument("--timeout-seconds", type=int, default=900)
    result.add_argument("--context-window", type=int)
    result.add_argument(
        "--server-command",
        help="Optional exact inference-server launch command when /props does not expose all flags",
    )
    result.add_argument("--machine-id", help="Machine id from scripts/probe_machine.py")
    result.add_argument("--api-key-env", help="Environment variable holding the upstream Bearer key")
    result.add_argument(
        "--scratch-dir",
        type=Path,
        help="Folder for attempt working folders (default: ~/.cache/localgauge/scratch)",
    )
    result.add_argument(
        "--keep-scratch",
        action="store_true",
        help="Keep each attempt's sandbox state and module caches after the result is written (for 7 days)",
    )
    result.add_argument(
        "--cache-dir",
        type=Path,
        help="Existing real-task cache containing sources/ and go-mod/",
    )
    result.add_argument(
        "--cache-only",
        action="store_true",
        help="Never fetch source or Go modules while preparing real tasks",
    )
    result.add_argument("--output-dir", default="results")
    pi_options.add_arguments(result)
    return result


def main() -> int:
    args = parser().parse_args()
    if args.attempts < 1:
        parser().error("--attempts must be positive")
    if args.max_tokens < 1:
        parser().error("--max-tokens must be positive")
    if args.timeout_seconds < 1:
        parser().error("--timeout-seconds must be positive")
    if args.cache_only and args.cache_dir is None:
        parser().error("--cache-only requires --cache-dir")
    if args.context_window is not None and args.context_window < 1:
        parser().error("--context-window must be positive")
    try:
        args.pi_options = pi_options.from_args(args)
        settings.apply(args)
        return evaluate(args)
    except (
        HTTPError,
        URLError,
        OSError,
        RuntimeError,
        TimeoutError,
        ValueError,
        subprocess.SubprocessError,
        TypeError,
        json.JSONDecodeError,
    ) as error:
        print(f"evaluation stopped: {type(error).__name__}: {error}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
