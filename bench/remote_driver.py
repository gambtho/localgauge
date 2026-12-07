"""Private run orchestration around the existing Localgauge runners."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from bench.remote import RemoteRun


def runner_environment(run: RemoteRun) -> dict[str, str]:
    """Return a host process environment containing the one per-run key."""
    environment = os.environ.copy()
    environment["LOCALGAUGE_REMOTE_API_KEY"] = run.key_path.read_text(encoding="utf-8")
    return environment


def record_cost(run: RemoteRun, *, paid_start: str, paid_stop: str, note: str) -> None:
    """Record operator-entered private timestamps; no provider automation occurs."""
    for value in (paid_start, paid_stop):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("cost timestamps must include a timezone")
    state = run.load_state()
    state["cost"]["paid_start"] = paid_start
    state["cost"]["paid_stop"] = paid_stop
    if note:
        state["cost"]["notes"].append(note)
    run.save_state(state)


def collect_private_run(run: RemoteRun) -> dict[str, Any]:
    """Hash collectable run evidence and refuse any accidental API-key copy."""
    key = run.key_path.read_bytes()
    excluded = {"api-key", "state.json", "plan.json", "collection.json"}
    files = []
    for path in sorted(run.run_dir.rglob("*")):
        if not path.is_file() or path.name in excluded or path.name.endswith(".tmp"):
            continue
        data = path.read_bytes()
        if key and key in data:
            raise RuntimeError("API key leaked into a private run artifact")
        files.append({
            "path": path.relative_to(run.run_dir).as_posix(),
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
        })
    document = {
        "schema_version": 1,
        "record_type": "remote_collection",
        "plan_sha256": run.plan.plan_sha256,
        "endpoint_generation": run.load_state().get("endpoint_generation"),
        "completed_steps": run.load_state().get("completed_steps"),
        "cost": run.load_state().get("cost"),
        "teardown_complete": run.teardown_complete(),
        "files": files,
    }
    path = run.run_dir / "collection.json"
    path.write_text(json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n")
    path.chmod(0o600)
    return document


def run_speed_step(
    run: RemoteRun,
    endpoint: Any,
    *,
    repo_root: Path,
    prompt_token_targets: list[int] | None = None,
    repetitions: int | None = None,
    output_dir: Path | None = None,
    step_name: str = "speed",
) -> Path:
    """Run direct probes through the authenticated local forward."""
    endpoint.assert_unchanged()
    output_dir = output_dir or run.run_dir / "speed"
    output_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    command = [
        sys.executable,
        "-m", "bench.speed_probe",
        "--base-url", endpoint.base_url,
        "--model", run.plan.document["server"]["model_alias"],
        "--machine-id", run.plan.document["machine"]["id"],
        "--api-key-env", "LOCALGAUGE_REMOTE_API_KEY",
        "--prompt-token-targets", *(str(value) for value in (prompt_token_targets or run.plan.document["speed"]["prompt_token_targets"])),
        "--repetitions", str(repetitions or run.plan.document["speed"]["repetitions"]),
        "--max-tokens", str(run.plan.document["speed"]["max_tokens"]),
        "--output-dir", str(output_dir),
    ]
    receipt = run.run_dir / "server-receipt.json"
    if receipt.is_file():
        server = json.loads(receipt.read_text())
        if server.get("command"):
            command.extend(("--server-command", str(server["command"])))
    completed = subprocess.run(
        command,
        cwd=Path(repo_root),
        env=runner_environment(run),
        text=True,
        capture_output=True,
        timeout=8 * 60 * 60,
        check=False,
    )
    endpoint.assert_unchanged()
    if completed.returncode != 0:
        raise RuntimeError(f"speed probe failed: {completed.stderr.strip() or completed.stdout.strip()}")
    run.mark_step(step_name)
    return output_dir


def run_interference_step(run: RemoteRun, endpoint: Any, *, repo_root: Path) -> Path:
    """Run the barrier-started 20K peer probe through the same endpoint."""
    endpoint.assert_unchanged()
    output_dir = run.run_dir / "interference"
    output_dir.mkdir(mode=0o700, exist_ok=True)
    plan = run.plan.document
    command = [
        sys.executable, "-m", "bench.interference_probe",
        "--base-url", endpoint.base_url,
        "--model", plan["server"]["model_alias"],
        "--api-key-env", "LOCALGAUGE_REMOTE_API_KEY",
        "--long-prompt-tokens", str(plan["speed"]["interference_prompt_tokens"]),
        "--repetitions", str(plan["speed"]["interference_repetitions"]),
        "--max-tokens", str(plan["speed"]["max_tokens"]),
        "--machine-id", plan["machine"]["id"],
        "--output-dir", str(output_dir),
    ]
    completed = subprocess.run(
        command,
        cwd=Path(repo_root),
        env=runner_environment(run),
        text=True,
        capture_output=True,
        timeout=8 * 60 * 60,
        check=False,
    )
    endpoint.assert_unchanged()
    if completed.returncode != 0:
        raise RuntimeError(f"interference probe failed: {completed.stderr.strip() or completed.stdout.strip()}")
    run.mark_step("interference")
    return output_dir


def run_coding_smoke(
    run: RemoteRun,
    endpoint: Any,
    *,
    repo_root: Path,
    context_window: int,
) -> Path:
    """Run the first two public tasks once at C1 through the remote tunnel."""
    endpoint.assert_unchanged()
    output_dir = run.run_dir / "coding-smoke"
    output_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    plan = run.plan.document
    command = [
        sys.executable, "-m", "evals.run_suite",
        *plan["coding"]["fixtures"][:2],
        "--base-url", endpoint.base_url,
        "--model", plan["server"]["model_alias"],
        "--api-key-env", "LOCALGAUGE_REMOTE_API_KEY",
        "--attempts", "1",
        "--max-tokens", str(plan["coding"]["max_tokens"]),
        "--timeout-seconds", str(plan["coding"]["timeout_seconds"]),
        "--context-window", str(context_window),
        "--concurrency", "1",
        "--machine-id", plan["machine"]["id"],
        "--output-dir", str(output_dir),
    ]
    receipt = run.run_dir / "server-receipt.json"
    if receipt.is_file():
        command.extend(("--server-command", json.loads(receipt.read_text()).get("command", "")))
    if (output_dir / "suite-run.json").is_file():
        command.append("--resume")
    completed = subprocess.run(
        command,
        cwd=Path(repo_root),
        env=runner_environment(run),
        text=True,
        capture_output=True,
        timeout=4 * 60 * 60,
        check=False,
    )
    endpoint.assert_unchanged()
    if completed.returncode != 0:
        raise RuntimeError(f"coding smoke failed: {completed.stderr.strip() or completed.stdout.strip()}")
    run.mark_step("coding-smoke")
    return output_dir


def run_coding_step(
    run: RemoteRun,
    endpoint: Any,
    *,
    repo_root: Path,
    concurrency: int,
    context_window: int,
) -> Path:
    """Run the fixed public fixture matrix through the existing sandbox path."""
    endpoint.assert_unchanged()
    output_dir = run.run_dir / "coding" / f"c{concurrency}-ctx{context_window}"
    output_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    plan = run.plan.document
    command = [
        sys.executable, "-m", "evals.run_suite",
        *plan["coding"]["fixtures"],
        "--base-url", endpoint.base_url,
        "--model", plan["server"]["model_alias"],
        "--api-key-env", "LOCALGAUGE_REMOTE_API_KEY",
        "--attempts", str(plan["coding"]["attempts"]),
        "--max-tokens", str(plan["coding"]["max_tokens"]),
        "--timeout-seconds", str(plan["coding"]["timeout_seconds"]),
        "--context-window", str(context_window),
        "--concurrency", str(concurrency),
        "--machine-id", plan["machine"]["id"],
        "--output-dir", str(output_dir),
    ]
    receipt = run.run_dir / "server-receipt.json"
    if receipt.is_file():
        command.extend(("--server-command", json.loads(receipt.read_text()).get("command", "")))
    if (output_dir / "suite-run.json").is_file():
        command.append("--resume")
    completed = subprocess.run(
        command,
        cwd=Path(repo_root),
        env=runner_environment(run),
        text=True,
        capture_output=True,
        timeout=24 * 60 * 60,
        check=False,
    )
    endpoint.assert_unchanged()
    if completed.returncode != 0:
        raise RuntimeError(f"coding suite failed: {completed.stderr.strip() or completed.stdout.strip()}")
    run.mark_step(f"coding-c{concurrency}-ctx{context_window}")
    return output_dir
