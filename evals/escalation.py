"""Policy for `localgauge delegate --escalate`: local first, then one approved hosted executor.

The delegate runs the local attempt and grades it as usual. Only a graded failure goes to the
hosted executor, which starts from the same baseline with the in-scope part of the local change.
This module holds the preflight, the hand-over note and the record fields; `evals.delegate` runs
both legs.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evals.capture_store import Store, _git_environment, classify_source, normalize_https_remote
from evals.hosted_executor import TOKEN_FIELDS, HostedExecutor
from evals.routes import HOSTED_EXECUTOR_PROFILE, load_route

REPO_ROOT = Path(__file__).resolve().parents[1]
HOSTED_OK_ENV = "LOCALGAUGE_HOSTED_OK_REPOS"
POLICY_SCHEMA = 1
# A larger or binary local change is not handed over; the hosted leg starts from the baseline.
MAX_HANDOFF_BYTES = 200_000
CHECK_TAIL_LINES = 40
# Below this share, the lines that still match are often just common ones such as `import re`.
KEPT_MIN_SHARE = 0.2
NOTE_OPENING = "An earlier attempt by another model did not pass the host check."
NOTE_OPENING_SCOPE = ("An earlier attempt by another model changed files outside the allowed paths. "
                      "The host check passed once those files were left out.")
NOTE_OPENING_TIMEOUT = "An earlier attempt by another model ran out of time. The host check passed on the change it left."
NOTE_OPENING_NO_CHANGE = "An earlier attempt by another model made no change."
NOTE_CHECK_PASSES_UNCHANGED = "The host check already passes on the original files, so passing it does not show that the task is done."
NOTE_APPLIED = "Its change to the allowed paths is already applied to this workspace. Keep what is right and fix what is wrong."
NOTE_NOT_APPLIED = {
    "empty": "It changed no allowed file, so the workspace starts from the original files.",
    "dropped_too_large": "Its change was too large to hand over, so the workspace starts from the original files.",
    "dropped_binary": "Its change has binary content, so the workspace starts from the original files.",
}
NOTE_DROPPED = "These files from that attempt are outside the allowed paths and were not applied: "
NOTE_SCOPE = "Change only the allowed paths listed above."


@dataclass(frozen=True)
class Escalation:
    """A prepared hosted leg, or the reason there is none."""

    hosted: HostedExecutor | None
    timeout_seconds: int | None
    max_tokens: int | None
    route_sha256: str | None
    # The `--repo` value this escalation was checked for; delegate refuses any other source.
    repo: str
    include_check_output: bool = False
    unavailable: dict[str, Any] | None = None


def _hosted_ok_entries(source_root: Path | None = None) -> tuple[set[Path], set[str]]:
    filename = os.environ.get(HOSTED_OK_ENV)
    if not filename:
        return set(), set()
    try:
        path = Path(filename)
        resolved = path.resolve(strict=True)
        if not path.is_absolute() or resolved.is_relative_to(REPO_ROOT) or not resolved.is_file():
            raise ValueError
        # The source must not grant itself permission.
        if source_root is not None and resolved.is_relative_to(source_root):
            raise ValueError
        paths: set[Path] = set()
        remotes: set[str] = set()
        for line in resolved.read_text().splitlines():
            entry = line.strip()
            if not entry or entry.startswith("#"):
                continue
            if entry.startswith("https://"):
                remote = normalize_https_remote(entry)
                if remote is None:
                    raise ValueError
                remotes.add(remote)
            elif Path(entry).is_absolute():
                paths.add(Path(entry).resolve())
            else:
                raise ValueError
        return paths, remotes
    except (OSError, ValueError, UnicodeDecodeError):
        raise ValueError(f"{HOSTED_OK_ENV} must name a readable list outside this checkout and the source") from None


def _repository_root(repo: str | Path) -> Path | None:
    path = Path(repo).expanduser()
    if not path.is_dir():
        return None
    completed = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=path, env=_git_environment(), capture_output=True, text=True,
        check=False, timeout=30,
    )
    return Path(completed.stdout.strip()).resolve() if completed.returncode == 0 else path.resolve()


def source_may_go_hosted(repo: str | Path, store: Store | None = None) -> bool:
    """Sources listed as hosted-ok, and public URLs as the capture store classifies them.

    A local checkout escalates only when listed: it can hold commits its public remote does not.
    A URL source is exported from that public URL, so the store's public rule is enough.
    """
    text = str(repo)
    remote = normalize_https_remote(text) if "://" in text or text.startswith("git@") else None
    root = _repository_root(repo) if remote is None else None
    paths, remotes = _hosted_ok_entries(root)
    if remote is not None and remote in remotes:
        return True
    if root is not None and root in paths:
        return True
    return remote is not None and store is not None and classify_source(store, repo).visibility == "public"


def prepare_escalation(
    manifest: Path, budget_file: Path, *, repo: str | Path, store: Store | None = None,
    include_check_output: bool = False, denylist: Path | None = None,
) -> Escalation:
    """Check the source and resolve the hosted binding before any model call. Never raises."""

    def without(status: str, reason: str, detail: str, route_sha256: str | None = None) -> Escalation:
        return Escalation(None, None, None, route_sha256, str(repo), include_check_output,
                          {"status": status, "reason": reason, "detail": detail})

    try:
        if not source_may_go_hosted(repo, store):
            return without("skipped", "private_source", "the source is private and not listed as hosted-ok")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return without("unavailable", "preflight", str(error))
    route_sha256 = None
    try:
        # Imported here: the hybrid runner imports the delegate, which imports this module.
        from evals.run_hybrid import prepare_route_bindings

        route = load_route(manifest)
        route_sha256 = route.sha256
        executor = route.roles["executor"]
        if route.id != "implement" or executor.profile != HOSTED_EXECUTOR_PROFILE:
            raise ValueError(f"escalation needs an implement route with the {HOSTED_EXECUTOR_PROFILE} profile")
        hosted = prepare_route_bindings(
            route, budget_file=budget_file, budget_limit=route.hosted_request_budget, denylist=denylist,
            private_model_names=route.private_model_names,
        )["executor"]
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        detail = str(error)
        for path in {str(manifest), str(Path(manifest).resolve()), str(budget_file), str(Path(budget_file).resolve())}:
            detail = detail.replace(path, Path(path).name)
        return without("unavailable", "preflight", detail, route_sha256)
    assert executor.max_tokens is not None  # Required for the executor by the route loader.
    return Escalation(hosted, executor.timeout_seconds, executor.max_tokens, route_sha256, str(repo), include_check_output)


def skip_reason(local_status: str, independent: Mapping[str, Any] | None = None) -> str | None:
    """Why a graded local attempt does not escalate, or None when it does."""
    independent = independent or {}
    if local_status == "passed":
        return "local_passed"
    if local_status == "error":
        return "local_error"
    # No check ran, by request or because it could not start: there is no failure signal.
    if local_status == "unverified" or independent.get("skipped"):
        return "no_check"
    if independent.get("check_error"):
        return "check_error"
    return None


def check_tail(independent: Mapping[str, Any]) -> str:
    text = "\n".join(str(independent.get(key) or "").rstrip("\n") for key in ("stdout", "stderr")).strip("\n")
    return "\n".join(text.splitlines()[-CHECK_TAIL_LINES:])


def note_opening(local: Mapping[str, Any]) -> str:
    """Say what failed in the local attempt. The check is blamed only when it ran and failed."""
    passed = (local.get("independent_tests") or {}).get("passed") is True
    reason = local.get("failure_reason")
    if reason == "no_change":
        return f"{NOTE_OPENING_NO_CHANGE} {NOTE_CHECK_PASSES_UNCHANGED}" if passed else NOTE_OPENING_NO_CHANGE
    if passed and reason == "out_of_scope":
        return NOTE_OPENING_SCOPE
    if passed and reason == "timeout":
        return NOTE_OPENING_TIMEOUT
    return NOTE_OPENING


def handoff_note(
    handoff: Mapping[str, Any], diff: str, *, opening: str = NOTE_OPENING, tail: str | None = None,
) -> str:
    """`tail` is the output of a failed check; leave it out when the check passed."""
    lines = ["", opening]
    if handoff["status"] == "applied":
        lines.append(NOTE_APPLIED)
    else:
        lines.append(NOTE_NOT_APPLIED[handoff["status"]])
    lines.append(NOTE_SCOPE)
    if handoff["dropped_out_of_scope"]:
        lines.append(NOTE_DROPPED + ", ".join(handoff["dropped_out_of_scope"]))
    if handoff["status"] == "applied":
        lines += ["", "The earlier change:", "```diff", diff.rstrip("\n"), "```"]
    if tail:
        lines += ["", "The last lines of the failed host check:", "```", tail, "```"]
    return "\n".join(lines) + "\n"


def _changed_lines(diff: str, sign: str) -> Counter[str]:
    """Changed lines that hold a letter or digit. Blank lines and lone brackets match in unrelated code.

    Indentation is kept: without it, short lines such as `return true` match in unrelated code too.
    """
    return Counter(
        line[1:] for line in diff.splitlines()
        if line.startswith(sign) and not line.startswith(sign * 3) and any(map(str.isalnum, line))
    )


def local_diff_fate(handoff_status: str, handoff_diff: str, final_diff: str, *, hosted_changed: bool) -> dict[str, Any]:
    """How much of the handed-over local change survives in the hosted attempt's final change."""
    if handoff_status != "applied":
        return {"kind": "not_handed_over", "kept_share": None}
    if not hosted_changed:
        return {"kind": "used_as_is", "kept_share": 1.0}
    sign = "+" if _changed_lines(handoff_diff, "+") else "-"
    local, final = _changed_lines(handoff_diff, sign), _changed_lines(final_diff, sign)
    # Records without `counted` compared every line, blank lines and brackets included.
    counted = {"counted": "lines_with_text"}
    if not local:
        return {"kind": "unknown", "kept_share": None, **counted}
    share = round(sum((local & final).values()) / sum(local.values()), 3)
    # Records without `kept_min_share` were labelled `kept` at any share above 0.
    kind = "kept" if share >= KEPT_MIN_SHARE else "discarded"
    return {"kind": kind, "kept_share": share, "kept_min_share": KEPT_MIN_SHARE, **counted}


def policy_version(escalation: Escalation, local_caps: Mapping[str, Any] | None) -> str:
    policy = {
        "schema": POLICY_SCHEMA,
        "local_caps": dict(local_caps) if local_caps else None,
        "route_sha256": escalation.route_sha256,
        "model": escalation.hosted.record_model if escalation.hosted else None,
        "max_handoff_bytes": MAX_HANDOFF_BYTES,
        "check_output": escalation.include_check_output,
        "check_tail_lines": CHECK_TAIL_LINES,
        "note": [NOTE_OPENING, NOTE_OPENING_SCOPE, NOTE_OPENING_TIMEOUT, NOTE_OPENING_NO_CHANGE,
                 NOTE_CHECK_PASSES_UNCHANGED, NOTE_APPLIED, NOTE_NOT_APPLIED, NOTE_DROPPED, NOTE_SCOPE],
    }
    return hashlib.sha256(json.dumps(policy, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def escalation_block(
    escalation: Escalation, local_caps: Mapping[str, Any] | None, *, status: str, reason: str | None,
    tokens: Mapping[str, Any] | None = None, **fields: Any,
) -> dict[str, Any]:
    tokens = tokens or {}
    block = {
        "status": status,
        "reason": reason,
        "requests": int(tokens.get("requests") or 0),
        "tokens": {field: tokens.get(field) for field in TOKEN_FIELDS},
        "retryable_later": False,
        "local_diff_fate": None,
        "handoff": None,
        "model": escalation.hosted.record_model if escalation.hosted else None,
        "route_sha256": escalation.route_sha256,
        "policy_version": policy_version(escalation, local_caps),
    }
    block.update(fields)
    return block


def _attempt_summary(result: Mapping[str, Any], step: str, number: int) -> dict[str, Any]:
    attempts = result.get("attempts") or [{}]
    diff = result.get("diff") or ""
    scope = result.get("scope") or {}
    summary = dict(attempts[0])
    if "attempt_id" in summary:
        summary["attempt_id"] = f"{result.get('run_id')}/{number}"
    return {
        **summary,
        "attempt": number,
        "route_step": step,
        "status": result.get("status"),
        "failure_reason": result.get("failure_reason"),
        "endpoint_class": "hosted" if step == "escalation" else "local",
        "model": result.get("model"),
        "files_changed": list(result.get("files_changed") or ()),
        "within_allowed_paths": scope.get("within_allowed_paths"),
        "independent_tests_passed": (result.get("independent_tests") or {}).get("passed"),
        "diff_sha256": hashlib.sha256(diff.encode()).hexdigest() if diff else None,
    }


def combine(local: Mapping[str, Any], hosted: Mapping[str, Any] | None, block: Mapping[str, Any]) -> dict[str, Any]:
    """One record for both legs. The top level is the passing attempt, or the local one."""
    status = block["status"]
    if hosted is None:
        final = dict(local)
        attempts = [_attempt_summary(local, "local", 1)]
        route = "local_only_hosted_unavailable" if status == "unavailable" else "local"
    else:
        final = dict(hosted if hosted.get("status") == "passed" else local)
        attempts = [_attempt_summary(local, "local", 1), _attempt_summary(hosted, "escalation", 2)]
        route = "local_then_hosted"
        # Diffs of both legs stay with the printed record. The capture store moves them to the transcript.
        final["attempt_diffs"] = {"local": local.get("diff") or "", "escalation": hosted.get("diff") or ""}
    final.update({
        "attempts": attempts,
        "route": route,
        "escalation": dict(block),
        "capped": local.get("capped"),
        "local_caps": local.get("local_caps"),
    })
    return final

