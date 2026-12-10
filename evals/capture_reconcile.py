"""Reconcile captured delegate runs with the change that landed.

For each `pending` run, reconcile looks for the first commit on the source repository's
default branch, after the run started and within 14 days, that touches the run's
`files_changed`. The run is `kept` when that commit's diff on those files has the same
`git patch-id` as the delegate diff (patch-id ignores whitespace), `reworked` when it
differs, and `rejected` when nothing landed within 14 days. A run that produced no diff
gets `no-diff`. The landed change also gives the task its `hidden.patch` (test files) and
`reference.patch` (other files); a task whose hidden tests fail at the start commit and pass
with the reference becomes `ready`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from evals import capture_store
from evals.capture_store import BASE64_DIFF_PREFIX, CaptureError, CaptureRefused, Store

_TEST_DIRS = frozenset({"test", "tests", "__tests__", "spec", "testdata"})

_TEST_DOT_RE = re.compile(r"\.test\.[^.]+$")
_SPEC_DOT_RE = re.compile(r"\.spec\.[^.]+$")


def is_test_path(path: str) -> bool:
    """Return True if *path* (repository-relative POSIX) looks like a test file."""
    p = PurePosixPath(path)
    if any(part in _TEST_DIRS for part in p.parts[:-1]):
        return True
    name = p.name
    if name == "conftest.py":
        return True
    if name.startswith("test_") and name.endswith(".py"):
        return True
    if name.endswith("_test.py") or name.endswith("_test.go"):
        return True
    if name.endswith("Test.java"):
        return True
    if _TEST_DOT_RE.search(name) or _SPEC_DOT_RE.search(name):
        return True
    return False


# --- source repositories ---------------------------------------------------

WINDOW = timedelta(days=14)
SOURCES_DIR = "localgauge-sources"


@dataclass(frozen=True)
class SourceRepo:
    """A local Git repository holding the source, and the ref of its default branch."""

    path: Path
    default_ref: str


SourceResolver = Callable[[Mapping[str, Any]], SourceRepo]
Checker = Callable[[Path, Sequence[str], int], dict[str, Any]]


def _git_bytes(repo: Path, arguments: Sequence[str], *, data: bytes | None = None, timeout: int = 120) -> subprocess.CompletedProcess[bytes]:
    # Literal pathspecs: a captured file name such as `item[1].txt` must not match as a glob.
    return subprocess.run(
        ["git", "--literal-pathspecs", *arguments], cwd=repo, env=capture_store._git_environment(), input=data,
        capture_output=True, timeout=timeout, check=False,
    )


def _git_text(repo: Path, arguments: Sequence[str]) -> str | None:
    completed = _git_bytes(repo, arguments)
    if completed.returncode != 0:
        return None
    return completed.stdout.decode("utf-8", errors="replace").strip()


def _anonymous_git(arguments: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[bytes]:
    environment = {**capture_store._git_environment(), "GIT_ASKPASS": "true", "SSH_ASKPASS": "true"}
    return subprocess.run(
        ["git", "-c", "credential.helper=", "-c", "http.followRedirects=false",
         "-c", "http.extraHeader=", "-c", "http.cookieFile=", *arguments],
        cwd=cwd, env=environment, stdin=subprocess.DEVNULL, capture_output=True, timeout=300, check=False,
    )


def _public_mirror(store: Store, url: str) -> SourceRepo:
    """Anonymous bare copy of a public source, kept inside the store's .git directory."""
    if capture_store.normalize_https_remote(url) != url:
        raise CaptureError(f"public source is not a normalized HTTPS URL: {url}")
    path = store.root / ".git" / SOURCES_DIR / f"{hashlib.sha256(url.encode()).hexdigest()[:16]}.git"
    if not path.exists():
        path.mkdir(parents=True, mode=0o700)
        if _git_bytes(path, ["init", "-q", "--bare", "--template="]).returncode != 0:
            raise CaptureError("could not create the source mirror")
    head = _anonymous_git(["ls-remote", "--symref", url, "HEAD"], path)
    match = re.search(rb"^ref: (refs/heads/\S+)\tHEAD$", head.stdout, re.MULTILINE)
    if head.returncode != 0 or not match:
        raise CaptureError(f"could not read the default branch of {url}")
    fetched = _anonymous_git(["fetch", "--quiet", "--prune", "--no-tags", url, "+refs/heads/*:refs/heads/*"], path)
    if fetched.returncode != 0:
        raise CaptureError(f"anonymous fetch of {url} failed")
    default = match.group(1).decode()
    if not _git_text(path, ["rev-parse", "--verify", "--quiet", f"{default}^{{commit}}"]):
        raise CaptureError(f"the fetched copy of {url} lacks its default branch")
    return SourceRepo(path, default)


def _private_checkout(store: Store, label: str) -> SourceRepo:
    name = label.removeprefix("private:")
    labels = store.private_labels()
    configured = labels.get(label) or labels.get(name)
    if not configured:
        raise CaptureError(f"no local path for {label}; add it to config/private-repos.json")
    path = Path(configured).expanduser().resolve()
    for ref in ("refs/remotes/origin/HEAD", "refs/heads/main", "refs/heads/master"):
        if _git_text(path, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"]):
            return SourceRepo(path, ref)
    raise CaptureError(f"no default branch found for {label}")


def default_resolver(store: Store) -> SourceResolver:
    cache: dict[str, SourceRepo] = {}

    def resolve(task: Mapping[str, Any]) -> SourceRepo:
        label = str(task.get("repo"))
        if label not in cache:
            if task.get("visibility") == "public":
                cache[label] = _public_mirror(store, label)
            else:
                cache[label] = _private_checkout(store, label)
        return cache[label]

    return resolve


# --- finding and comparing the landed change -------------------------------

def _epoch(timestamp: str) -> int:
    return int(datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())


def find_landed(source: SourceRepo, start_commit: str | None, started_at: str, files: Sequence[str]) -> str | None:
    """First first-parent commit on the default branch after the run that touches files, within 14 days."""
    if not files:
        return None
    if _git_text(source.path, ["rev-parse", "--is-shallow-repository"]) != "false":
        raise CaptureError("the source repository is shallow or unreadable; fetch its full history")
    since = _epoch(started_at)
    until = since + int(WINDOW.total_seconds())
    base = None
    if start_commit and _git_text(source.path, ["rev-parse", "--verify", "--quiet", f"{start_commit}^{{commit}}"]):
        base = _git_text(source.path, ["merge-base", start_commit, source.default_ref])
    revisions = [f"{base}..{source.default_ref}"] if base else [source.default_ref, f"--since={since}"]
    listing = _git_text(source.path, [
        "log", "--first-parent", "--format=%H %ct", *revisions, "--", *files,
    ])
    if listing is None:
        raise CaptureError("could not read the default branch history")
    candidates = []
    for line in listing.splitlines():
        commit, _, stamp = line.partition(" ")
        if since <= int(stamp) <= until:
            candidates.append(commit)
    # git log lists the first-parent chain newest first; the landed change is the oldest match.
    return candidates[-1] if candidates else None


def _diff(source: SourceRepo, commit: str, files: Sequence[str]) -> bytes:
    completed = _git_bytes(source.path, [
        "diff", "--binary", "--no-ext-diff", "--no-textconv", f"{commit}^1", commit, "--", *files,
    ])
    if completed.returncode != 0:
        raise CaptureError(f"could not diff landed commit {commit[:12]}")
    return completed.stdout


def patch_id(diff: bytes) -> str | None:
    """`git patch-id --stable`, which ignores whitespace and line numbers."""
    if not diff.strip():
        return None
    with tempfile.TemporaryDirectory(prefix="localgauge-patch-id-") as empty:
        completed = _git_bytes(Path(empty), ["patch-id", "--stable"], data=diff)
    words = completed.stdout.split()
    return words[0].decode() if completed.returncode == 0 and words else None


def delegate_diff(store: Store, run_id: str) -> bytes | None:
    """The run's diff from its transcript, or None when the transcript is gone."""
    path = store.root / "transcripts" / f"{run_id}.json"
    if not path.is_file():
        return None
    diff = json.loads(path.read_text()).get("diff") or ""
    if diff.startswith(BASE64_DIFF_PREFIX):
        return base64.b64decode(diff[len(BASE64_DIFF_PREFIX):])
    return diff.encode()


def compare(landed: bytes, delegated: bytes | None, diff_sha256: str | None) -> str | None:
    """`kept` or `reworked`; None when the delegate diff is gone and the hashes differ."""
    if delegated is None:
        try:
            stored = landed.decode("utf-8")
        except UnicodeDecodeError:
            stored = BASE64_DIFF_PREFIX + base64.b64encode(landed).decode("ascii")
        same = diff_sha256 in {hashlib.sha256(landed).hexdigest(), hashlib.sha256(stored.encode()).hexdigest()}
        return "kept" if same else None
    same = patch_id(landed) is not None and patch_id(landed) == patch_id(delegated)
    return "kept" if same else "reworked"


# --- building the task from the landed change ------------------------------

def _changed_files(source: SourceRepo, commit: str) -> list[str]:
    listing = _git_bytes(source.path, ["diff", "--name-only", "-z", "--no-renames", f"{commit}^1", commit])
    return sorted(name.decode() for name in listing.stdout.split(b"\0") if name)


def _under(path: str, allowed: Sequence[str]) -> bool:
    candidate = PurePosixPath(path)
    return any(candidate == PurePosixPath(base) or PurePosixPath(base) in candidate.parents for base in allowed)


def task_patches(source: SourceRepo, commit: str, files_changed: Sequence[str], allowed_paths: Sequence[str]) -> tuple[bytes, bytes]:
    """(hidden, reference): the landed change on the run's files and allowed paths, split by test files."""
    files = [path for path in _changed_files(source, commit) if path in files_changed or _under(path, allowed_paths)]
    tests = [path for path in files if is_test_path(path)]
    others = [path for path in files if not is_test_path(path)]
    return (_diff(source, commit, tests) if tests else b""), (_diff(source, commit, others) if others else b"")


def sandbox_checker(tree: Path, command: Sequence[str], timeout_seconds: int) -> dict[str, Any]:
    """Run a check command in delegate's read-only, network-isolated sandbox."""
    from evals.delegate import DelegationRequest, _independent_tests

    request = DelegationRequest(
        repo=tree, task="", allowed_paths=(), test_command=tuple(command), timeout_seconds=timeout_seconds,
    )
    result = _independent_tests(tree, tree.parent / f"{tree.name}-state", request)
    return {key: result[key] for key in ("passed", "returncode", "timed_out")}


def _tree(source: SourceRepo, commit: str, patches: Sequence[bytes], destination: Path) -> None:
    from evals.delegate import _materialize_committed_tree

    destination.mkdir(parents=True)
    _materialize_committed_tree(source.path, commit, destination)
    for patch in patches:
        if not patch:
            continue
        applied = subprocess.run(
            ["git", "apply", "--binary", "--whitespace=nowarn", "-"], cwd=destination,
            env=capture_store._git_environment(), input=patch, capture_output=True, timeout=60, check=False,
        )
        if applied.returncode != 0:
            raise CaptureError("a landed patch does not apply at the start commit")


def run_checks(
    source: SourceRepo, base: str, hidden: bytes, reference: bytes, command: Sequence[str], timeout_seconds: int,
    checker: Checker,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(start_check, reference_check) at base with hidden, then with hidden and reference."""
    with tempfile.TemporaryDirectory(prefix="localgauge-reconcile-") as scratch:
        results = []
        for name, patches in (("start", [hidden]), ("reference", [hidden, reference])):
            tree = Path(scratch) / name
            try:
                _tree(source, base, patches, tree)
            except (CaptureError, OSError, ValueError, subprocess.SubprocessError) as error:
                message = str(error) if isinstance(error, CaptureError) else type(error).__name__
                results.append({"passed": False, "returncode": None, "timed_out": False, "error": message})
                continue
            try:
                results.append(checker(tree, command, timeout_seconds))
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                results.append({"passed": False, "returncode": None, "timed_out": False, "error": type(error).__name__})
            shutil.rmtree(tree, ignore_errors=True)
    return results[0], results[1]


# --- reconcile -------------------------------------------------------------

@dataclass
class RunChange:
    run_id: str
    task_id: str
    outcome: str
    detail: str
    task_state: str | None = None


@dataclass
class ReconcileReport:
    changes: list[RunChange] = field(default_factory=list)
    skipped: list[RunChange] = field(default_factory=list)


def _run_paths(store: Store) -> dict[str, Path]:
    return {path.stem: path for path in sorted((store.root / "runs").glob("*/*/*.json"))}


def _task_path(store: Store, task: Mapping[str, Any]) -> str:
    return f"tasks/{task['visibility']}/{task['task_id']}"


def _relative(store: Store, path: Path) -> str:
    return path.relative_to(store.root).as_posix()


def reconcile(
    store: Store,
    *,
    now: datetime | None = None,
    resolver: SourceResolver | None = None,
    checker: Checker = sandbox_checker,
    denylist: Path | None = None,
) -> ReconcileReport:
    """Decide outcomes for pending runs and build patches and checks for their tasks."""
    now = now or datetime.now(timezone.utc)
    resolve = resolver or default_resolver(store)
    report = ReconcileReport()
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    with store.locked():
        tasks = {task["task_id"]: task for task in capture_store.load_tasks(store)}
        paths = _run_paths(store)
        pending: dict[str, list[tuple[Path, dict[str, Any]]]] = {}
        for run_id, path in paths.items():
            run = capture_store._load(path, "capture_schema_version")
            if run.get("outcome", "pending") == "pending":
                pending.setdefault(str(run.get("task_id")), []).append((path, run))
        for identifier, runs in sorted(pending.items()):
            task = tasks.get(identifier)
            if task is None:
                for _path, run in runs:
                    report.skipped.append(RunChange(run["run_id"], identifier, "pending", "task not found"))
                continue
            _reconcile_task(store, task, runs, now, stamp, resolve, checker, denylist, report)
    return report


def _reconcile_task(
    store: Store, task: dict[str, Any], runs: list[tuple[Path, dict[str, Any]]], now: datetime, stamp: str,
    resolve: SourceResolver, checker: Checker, denylist: Path | None, report: ReconcileReport,
) -> None:
    documents: dict[str, bytes | str | Mapping[str, Any]] = {}
    changes: list[RunChange] = []
    source: SourceRepo | None = None
    source_error: str | None = None
    landed_for_task: tuple[str, dict[str, Any]] | None = None
    for path, run in sorted(runs, key=lambda item: str(item[1].get("started_at"))):
        run_id = str(run["run_id"])
        files = [str(name) for name in run.get("files_changed") or []]
        if not files or not run.get("diff_sha256"):
            reason = "setup-error" if run.get("status") == "error" and not run.get("attempts") else "no-diff"
            outcome, detail, landed = "no-diff", reason, None
        else:
            if source is None and source_error is None:
                try:
                    source = resolve(task)
                except (CaptureError, OSError, subprocess.SubprocessError) as error:
                    source_error = str(error)
            if source is None:
                report.skipped.append(RunChange(run_id, task["task_id"], "pending", f"source unavailable: {source_error}"))
                continue
            start = run.get("ref") or (task.get("request") or {}).get("start_commit")
            try:
                landed = find_landed(source, start, str(run["started_at"]), files)
            except CaptureError as error:
                report.skipped.append(RunChange(run_id, task["task_id"], "pending", str(error)))
                continue
            if landed is None:
                if now - datetime.fromtimestamp(_epoch(str(run["started_at"])), timezone.utc) <= WINDOW:
                    report.skipped.append(RunChange(run_id, task["task_id"], "pending", "nothing landed yet"))
                    continue
                outcome, detail = "rejected", "nothing landed within 14 days"
            else:
                decided = compare(_diff(source, landed, files), delegate_diff(store, run_id), run.get("diff_sha256"))
                if decided is None:
                    report.skipped.append(RunChange(
                        run_id, task["task_id"], "pending", f"landed in {landed[:12]}, but the transcript is gone",
                    ))
                    continue
                outcome, detail = decided, f"landed in {landed[:12]}"
                if landed_for_task is None:
                    landed_for_task = (landed, run)
        updated = {**run, "outcome": outcome, "outcome_reason": detail, "reconciled_at": stamp}
        if landed is not None:
            updated["landed_commit"] = landed
        documents[_relative(store, path)] = updated
        changes.append(RunChange(run_id, task["task_id"], outcome, detail))

    task_dir = _task_path(store, task)
    state = task.get("state")
    if landed_for_task is not None and source is not None and not task.get("reference_commit"):
        landed, run = landed_for_task
        request = task.get("request") or {}
        hidden, reference = task_patches(
            source, landed, [str(name) for name in run.get("files_changed") or []],
            [str(name) for name in request.get("allowed_paths") or []],
        )
        updated_task = {**task, "reference_commit": landed, "reconciled_at": stamp}
        if b"\nGIT binary patch\n" in b"\n" + hidden + reference:
            # The scans can't read compressed binary contents, so binary patches are never stored.
            hidden = reference = b""
            updated_task["check_skipped"] = "binary patch"
        if hidden:
            documents[f"{task_dir}/hidden.patch"] = hidden
        if reference:
            documents[f"{task_dir}/reference.patch"] = reference
        start = run.get("ref") or request.get("start_commit")
        base = _git_text(source.path, ["rev-parse", "--verify", "--quiet", f"{start}^{{commit}}"]) if start else None
        if hidden and reference and base is None:
            # Checks prove nothing unless they run at the recorded start; the task stays a candidate.
            updated_task["check_skipped"] = "start commit not in the source repository"
        elif hidden and reference:
            start_check, reference_check = run_checks(
                source, base, hidden, reference,
                [str(part) for part in request.get("test_command") or []],
                int(request.get("timeout_seconds") or 900), checker,
            )
            discriminates = not start_check.get("passed") and not start_check.get("timed_out") and start_check.get("returncode") is not None
            updated_task.update({
                "check": "tests", "start_check": start_check, "reference_check": reference_check, "check_base": base,
            })
            if discriminates and reference_check.get("passed"):
                updated_task["state"] = "ready"
        documents[f"{task_dir}/capture.json"] = updated_task
        state = updated_task.get("state")
    if not documents:
        return
    for change in changes:
        change.task_state = state
    replace = [name for name in documents if (store.root / name).exists()]
    try:
        capture_store.write_documents(
            store, documents, terms=capture_store.scan_terms(str(task.get("visibility")), denylist),
            quarantine_id=f"reconcile-{task['task_id']}", message=f"capture: reconcile {task['task_id']}",
            replace=replace,
        )
    except CaptureRefused as error:
        for change in changes:
            report.skipped.append(RunChange(change.run_id, change.task_id, "pending", str(error)))
        return
    report.changes.extend(changes)
