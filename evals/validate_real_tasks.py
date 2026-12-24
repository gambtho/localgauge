#!/usr/bin/env python3
"""Validate pinned real-world tasks without running a model or inference server."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from evals.real_tasks import (
    RealTaskManifest,
    _apply_patch,
    evaluate_submission,
    make_offline_verification_runner,
    make_solver_feedback_runner,
    prefetch_go_modules,
    prepare_real_attempt,
    stage_solver_go_modules,
)
from evals.sandbox import OfflineSandboxPaths, attempt_turn, build_offline_bwrap_command, ungradable_reason


def discover_real_tasks(repo_root: Path | str, selected: str | None = None) -> list[Path]:
    repo_root = Path(repo_root).resolve()
    corpus = repo_root / "evals" / "tasks" / "real"
    manifests = sorted(corpus.glob("*/task.json")) if corpus.is_dir() else []
    if selected is not None:
        manifests = [path for path in manifests if path.parent.name == selected]
        if not manifests:
            raise ValueError(f"unknown task slug: {selected}")
    return manifests


def _reported_source_url(value: str) -> str:
    scheme_end = value.find("://")
    if scheme_end < 0:
        return value
    authority_start = scheme_end + 3
    authority_end = len(value)
    for separator in "/?#":
        position = value.find(separator, authority_start)
        if position >= 0:
            authority_end = min(authority_end, position)
    authority = value[authority_start:authority_end]
    if "@" not in authority:
        return value
    host = authority.rsplit("@", 1)[1]
    return value[:authority_start] + host + value[authority_end:]


def validation_row(
    name: str,
    category: str,
    start: dict[str, Any],
    reference: dict[str, Any],
    expected_start_failure: str,
) -> dict[str, Any]:
    start_criteria = start.get("failing_criteria") or []
    inconclusive = any("inconclusive" in criterion or criterion.endswith("_timed_out") for criterion in start_criteria)
    expected_red = (
        not bool(start.get("pass"))
        and not inconclusive
        and expected_start_failure in start_criteria
    )
    reference_green = bool(reference.get("pass")) and not reference.get("failing_criteria")
    return {
        "name": name,
        "category": category,
        "valid": expected_red and reference_green,
        "start": {
            "pass": bool(start.get("pass")),
            "expected_red": expected_start_failure,
            "expected_red_observed": expected_red,
            "failing_criteria": start.get("failing_criteria") or [],
            "result": start,
        },
        "reference": {
            "pass": bool(reference.get("pass")),
            "failing_criteria": reference.get("failing_criteria") or [],
            "result": reference,
        },
    }


def _solver_feedback(manifest: RealTaskManifest, root: Path, runner) -> dict[str, Any]:
    # Commands may write files. Keep those writes out of the judged submission,
    # and never overlay the hidden patch in this copy.
    feedback_root = root.with_name(root.name + "-feedback")
    commands = []
    if manifest.runtime.visible_commands:
        shutil.copytree(root, feedback_root, symlinks=True)
        commands = [
            runner(feedback_root, command, {}, manifest.runtime.timeout_seconds, True)
            for command in manifest.runtime.visible_commands
        ]
    return {
        "pass": all(not result.get("timed_out") and result.get("returncode") == 0 for result in commands),
        "commands": commands,
    }


def validate_manifest(
    manifest_path: Path, cache_dir: Path, *, cache_only: bool, check_solver_feedback: bool = False,
) -> dict[str, Any]:
    manifest = RealTaskManifest.load(manifest_path)
    check_feedback = check_solver_feedback or manifest.runtime.solver_commands is not None
    recovery_command = manifest.acceptance.options.get("recovery_command")
    if recovery_command and manifest.validation_variants:
        raise ValueError(f"task {manifest.name}: recovery_command cannot be combined with validation_variants")
    cache_dir = cache_dir.resolve()
    run_root = cache_dir / "validation-runs" / f"{manifest.name}-{uuid.uuid4().hex[:8]}"
    run_root.mkdir(parents=True, exist_ok=False)
    try:
        source_cache = cache_dir / "sources"
        module_cache = cache_dir / "go-mod"
        state_parent = run_root / "states"
        prepared = prepare_real_attempt(
            manifest,
            source_cache,
            run_root / "start",
            cache_only=cache_only,
        )
        if not cache_only:
            prefetch_go_modules(prepared.root, module_cache, timeout_seconds=120)
        elif not module_cache.is_dir():
            raise RuntimeError("cache-only validation requires the prefetched Go module cache")

        solver_cache = None
        if check_feedback and manifest.runtime.visible_commands:
            solver_cache = stage_solver_go_modules(prepared.root, module_cache, run_root / "solver-go-mod")

        # Each call gets its own writable sandbox home. A verifier must not seed
        # feedback or change the outcome of another submission.
        def new_runner():
            return make_offline_verification_runner(module_cache, state_parent)

        start = evaluate_submission(prepared, prepared.root, [], new_runner())

        reference_root = run_root / "reference"
        shutil.copytree(prepared.root, reference_root, symlinks=True)
        patch_label = str(manifest.acceptance.options.get("reference_patch", "reference"))
        reference_patch = manifest.patches.get(patch_label)
        if reference_patch is None:
            raise ValueError(f"task {manifest.name} has no {patch_label} patch")
        _apply_patch(reference_root, reference_patch)

        events: list[dict[str, Any]] = []
        if recovery_command:
            events = _probe_recovery_command(
                reference_root,
                module_cache,
                str(recovery_command),
                manifest.runtime.timeout_seconds,
                state_parent / "recovery-state",
            )
        reference = evaluate_submission(prepared, reference_root, events, new_runner())
        row = validation_row(
            manifest.name,
            manifest.category,
            start,
            reference,
            manifest.acceptance.expected_start_failure,
        )
        if check_feedback:
            feedback = _solver_feedback(manifest, reference_root, make_solver_feedback_runner(solver_cache, state_parent))
            row["reference"]["solver_feedback"] = feedback
            row["valid"] &= feedback["pass"]

        variants = row["variants"] = {}
        for index, (label, expected) in enumerate(manifest.validation_variants.items()):
            variant_root = run_root / f"variant-{index}"
            shutil.copytree(reference_root, variant_root, symlinks=True)
            _apply_patch(variant_root, manifest.patches[label])
            result = evaluate_submission(prepared, variant_root, [], new_runner())
            matched = (
                result["pass"] == (not expected)
                and sorted(result["failing_criteria"]) == sorted(expected)
            )
            variant = variants[label] = {
                "valid": matched,
                "expected_failing_criteria": list(expected),
                "result": result,
            }
            if check_feedback and not expected:
                feedback = _solver_feedback(manifest, variant_root, make_solver_feedback_runner(solver_cache, state_parent))
                variant["solver_feedback"] = feedback
                variant["valid"] &= feedback["pass"]
            row["valid"] &= variant["valid"]

        try:
            configured_url = manifest.source.resolved_url()
        except RuntimeError:
            configured_url = "<configured externally>"
        source_url = configured_url
        if cache_only and not configured_url.startswith("<"):
            used_source = prepared.cache_paths["source"]
            expected_source = source_cache / "sources" / hashlib.sha256(configured_url.encode()).hexdigest()[:20]
            if used_source.resolve() != expected_source.resolve():
                source_url = "<cached source checkout>"
        row["source"] = {
            "url": _reported_source_url(source_url),
            "url_env": manifest.source.url_env,
            "license": manifest.source.license,
            "start_commit": manifest.source.start_commit,
            "reference_commit": manifest.source.reference_commit,
            "cache": str(source_cache),
            **({"configured_url": _reported_source_url(configured_url)} if source_url != configured_url else {}),
        }
        row["prefetch"] = {
            "performed": not cache_only,
            "module_cache": str(module_cache),
            "go_modules": cached_go_modules(module_cache),
        }
        return row
    finally:
        shutil.rmtree(run_root, ignore_errors=True)


def validate_manifests(
    manifests: Iterable[Path],
    cache_dir: Path,
    cache_only: bool,
    *,
    check_solver_feedback: bool = False,
) -> dict[str, Any]:
    rows, skipped = [], {}
    for path in manifests:
        if reason := ungradable_reason(path.parent.name):
            skipped[path.parent.name] = reason
            continue
        with attempt_turn():
            rows.append(validate_manifest(path, Path(cache_dir), cache_only=cache_only,
                                          check_solver_feedback=check_solver_feedback))
    return {
        "pass": bool(rows or skipped) and all(row["valid"] for row in rows),
        **({"skipped": skipped} if skipped else {}),
        "task_count": len(rows),
        "cache_only": cache_only,
        "tasks": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--task")
    parser.add_argument("--cache-only", action="store_true")
    parser.add_argument("--check-solver-feedback", action="store_true",
                        help="also require advertised commands to pass without hidden files")
    args = parser.parse_args()
    try:
        manifests = discover_real_tasks(args.repo_root, args.task)
        if not manifests:
            raise ValueError("no real tasks were found")
        result = validate_manifests(
            manifests, args.cache_dir, args.cache_only, check_solver_feedback=args.check_solver_feedback,
        )
    except (
        FileNotFoundError,
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
    ) as error:
        print(json.dumps({"pass": False, "error": f"{type(error).__name__}: {error}"}, sort_keys=True))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["pass"] else 1


def cached_go_modules(module_cache: Path) -> list[str]:
    """List exact module versions whose metadata was fetched into the cache."""
    download = Path(module_cache) / "cache" / "download"
    if not download.is_dir():
        return []
    modules: list[str] = []
    for path in sorted(download.rglob("*.mod")):
        relative = path.relative_to(download)
        if "@v" not in relative.parts:
            continue
        marker = relative.parts.index("@v")
        escaped_path = "/".join(relative.parts[:marker])
        module_path = _unescape_module_path(escaped_path)
        modules.append(f"{module_path}@{path.name[:-4]}")
    return sorted(set(modules))


def _unescape_module_path(value: str) -> str:
    result: list[str] = []
    index = 0
    while index < len(value):
        if value[index] == "!" and index + 1 < len(value):
            result.append(value[index + 1].upper())
            index += 2
        else:
            result.append(value[index])
            index += 1
    return "".join(result)


def _probe_recovery_command(
    root: Path,
    module_cache: Path,
    command: str,
    timeout: int,
    state_dir: Path,
) -> list[dict[str, Any]]:
    state_dir.mkdir(parents=True, exist_ok=True)
    paths = OfflineSandboxPaths.from_host()
    events: list[dict[str, Any]] = []
    for number in range(1, 3):
        sandbox_command = build_offline_bwrap_command(
            paths,
            task_dir=root,
            state_dir=state_dir,
            module_cache=module_cache,
            inner_command=["/bin/sh", "-c", command],
            network_isolated=True,
        )
        completed = subprocess.run(
            sandbox_command,
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
        events.append({
            "call_id": str(number),
            "tool": "bash",
            "command": command,
            "is_error": completed.returncode != 0,
        })
    return events


if __name__ == "__main__":
    raise SystemExit(main())
