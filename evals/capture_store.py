#!/usr/bin/env python3
"""Private capture store for live `localgauge delegate` runs.

The store is a Git repository outside every checkout. Each write is one commit.
Every file is scanned for home paths, private terms and secrets before it lands;
a hit moves the files to the ignored `quarantine/` directory and refuses the write.
"""

from __future__ import annotations

import argparse
import base64
import copy
import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
import uuid
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from scripts.check_home_paths import HOME_PATH

STORE_ENV = "LOCALGAUGE_CAPTURE_STORE"
DENYLIST_ENV = "LOCALGAUGE_PUBLIC_DENYLIST"
DEFAULT_STORE = "~/localgauge-capture"
STORE_SCHEMA_VERSION = 1
CAPTURE_SCHEMA_VERSION = 1
WRITER = f"localgauge capture {CAPTURE_SCHEMA_VERSION}"
TRAINING = "excluded"
BASE64_DIFF_PREFIX = "localgauge-diff-base64-v1:"
IGNORED = ("quarantine/", "transcripts/", "config/private-repos.json")
MARKER = (
    "NOT FOR TRAINING.\n\n"
    "This store holds evaluation tasks, runs and transcripts. Do not use any of it, or any\n"
    "file that contains this store's canary (config/store.json), to train or tune a model.\n"
)
PUBLIC_REMOTES_HEADER = (
    "# Public source repositories, one normalized HTTPS URL per line.\n"
    "# A source is public only if it is listed here and an anonymous git ls-remote succeeds.\n"
)
PRODUCED_BY = re.compile(r"tom|orchestrator:[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
GIT_IDENTITY = ("-c", "user.name=localgauge capture", "-c", "user.email=capture@localgauge.invalid")


class CaptureError(RuntimeError):
    """The store is missing, invalid or in a place it must not be."""


class CaptureRefused(CaptureError):
    """A scan found sensitive content; the files went to quarantine instead."""


# --- scans -----------------------------------------------------------------

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("authorization-header", re.compile(
        r"(?i)\bauthorization\s*[:=]\s*['\"]?(?:basic|bearer|token|digest)\s+[A-Za-z0-9._~+/=-]{8,}"
    )),
    ("bearer-token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    ("private-key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("key-prefix", re.compile(
        r"\b(?:"
        r"sk-[A-Za-z0-9_-]{20,}"
        r"|gh[pousr]_[A-Za-z0-9]{30,}"
        r"|github_pat_[A-Za-z0-9_]{22,}"
        r"|glpat-[A-Za-z0-9_-]{20,}"
        r"|xox[abprs]-[A-Za-z0-9-]{10,}"
        r"|AKIA[0-9A-Z]{16}"
        r"|AIza[0-9A-Za-z_-]{35}"
        r"|hf_[A-Za-z0-9]{30,}"
        r"|(?:sk|rk)_live_[A-Za-z0-9]{20,}"
        r")"
    )),
    ("env-assignment", re.compile(
        r"(?m)^[+\s]*(?:export\s+)?[A-Z][A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)[A-Z0-9_]*"
        r"\s*=\s*['\"]?(?=[^\s'\"]*[0-9])[A-Za-z0-9._~+/=-]{16,}['\"]?\s*$"
    )),
)
_ENTROPY_WORD = re.compile(r"[A-Za-z0-9+/=_-]{32,}")


def _entropy(word: str) -> float:
    counts = Counter(word)
    return -sum(count / len(word) * math.log2(count / len(word)) for count in counts.values())


def secret_findings(text: str) -> list[str]:
    """Return the kinds of secret-like content in text, never the matched values."""
    kinds = [kind for kind, pattern in SECRET_PATTERNS if pattern.search(text)]
    for line in text.splitlines():
        if not line.startswith("+") or line.startswith("+++"):
            continue
        for word in _ENTROPY_WORD.findall(line):
            mixed = any(c.isdigit() for c in word) and any(c.isupper() for c in word) and any(c.islower() for c in word)
            if mixed and _entropy(word) > 4.3:
                kinds.append("high-entropy-diff-line")
                break
    return sorted(set(kinds))


def _denylist_terms(path: Path | None) -> tuple[str, ...]:
    if path is None:
        return ()
    return tuple(
        unicodedata.normalize("NFKC", line.strip()).casefold()
        for line in path.read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    )


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, child in value.items():
            yield str(key)
            yield from _strings(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _strings(child)


def scan_content(content: str | Mapping[str, Any], terms: Sequence[str]) -> list[str]:
    """Kinds of findings for one file's content: home paths, private terms and secrets."""
    kinds: set[str] = set()
    for text in ([content] if isinstance(content, str) else _strings(content)):
        if HOME_PATH.search(text):
            kinds.add("home-path")
        normalized = unicodedata.normalize("NFKC", text).casefold()
        if any(term in normalized for term in terms):
            kinds.add("private-term")
        kinds.update(secret_findings(text))
    return sorted(kinds)


# --- store -----------------------------------------------------------------

def _git_environment() -> dict[str, str]:
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    environment.update({
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_PAGER": "cat",
    })
    return environment


def _git(arguments: Sequence[str], cwd: Path, *, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *arguments], cwd=cwd, env=_git_environment(), text=True,
        capture_output=True, timeout=timeout, check=False,
    )


def store_path(value: str | Path | None = None) -> Path:
    chosen = value or os.environ.get(STORE_ENV) or DEFAULT_STORE
    return Path(chosen).expanduser().resolve()


def _enclosing_work_tree(path: Path) -> Path | None:
    """Git work tree that contains path's parent, if any."""
    probe = path.parent
    while not probe.exists():
        probe = probe.parent
    completed = _git(["rev-parse", "--show-toplevel"], probe)
    if completed.returncode != 0:
        return None
    return Path(completed.stdout.strip()).resolve()


def _refuse_nested(path: Path) -> None:
    enclosing = _enclosing_work_tree(path)
    if enclosing is not None:
        raise CaptureError(
            "capture store must not be inside another Git work tree; "
            f"choose a path outside it with {STORE_ENV}"
        )


def _write_private(root: Path, relative: str, data: bytes) -> None:
    """Write root/relative with mode 0600, refusing symlinks anywhere below root."""
    path = root / relative
    _make_private_dirs(root, path.parent)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(data)


def _refuse_symlinks(root: Path, relative: str) -> None:
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            raise CaptureError(f"refusing a symlink inside the capture store: {current.relative_to(root)}")


def _make_private_dirs(root: Path, path: Path) -> None:
    """Create missing directories from root down to path with mode 0700; refuse symlinks."""
    relative = path.relative_to(root)
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise CaptureError(f"refusing a symlink inside the capture store: {current.relative_to(root)}")
        if not current.exists():
            current.mkdir(mode=0o700)
            os.chmod(current, 0o700)


def _json_bytes(document: Mapping[str, Any]) -> bytes:
    return (json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n").encode()


def _commit(root: Path, paths: Sequence[str], message: str) -> None:
    added = _git(["add", "--", *paths], root)
    if added.returncode != 0:
        raise CaptureError(f"git add failed in the capture store: {added.stderr.strip()}")
    # Commit only these paths, never anything else that happens to be staged.
    committed = _git(
        [*GIT_IDENTITY, "commit", "-q", "--no-gpg-sign", "--no-verify", "-m", message, "--only", "--", *paths], root,
    )
    if committed.returncode != 0:
        raise CaptureError(f"git commit failed in the capture store: {committed.stderr.strip()}")


def init_store(path: Path) -> dict[str, Any]:
    """Create a new store. Adds no Git remote."""
    path = path.resolve()
    _refuse_nested(path)
    if path.exists() and any(path.iterdir()):
        raise CaptureError("capture store path already exists and is not empty")
    path.parent.mkdir(parents=True, exist_ok=True)
    _make_private_dirs(path.parent, path)
    os.chmod(path, 0o700)
    completed = _git(["init", "-q", "--template=", "-b", "main"], path)
    if completed.returncode != 0:
        raise CaptureError(f"git init failed: {completed.stderr.strip()}")
    config = {
        "canary": f"localgauge-capture-{uuid.uuid4()}",
        "created_at": utc_now(),
        "schema_version": STORE_SCHEMA_VERSION,
        "training": TRAINING,
    }
    files = {
        ".gitignore": "".join(f"/{item}\n" for item in IGNORED).encode(),
        "NOT-FOR-TRAINING": MARKER.encode(),
        "config/store.json": _json_bytes(config),
        "config/public-remotes.txt": PUBLIC_REMOTES_HEADER.encode(),
    }
    for relative, data in files.items():
        _write_private(path, relative, data)
    for directory in ("tasks/public", "tasks/private", "runs", "quarantine", "transcripts"):
        _make_private_dirs(path, path / directory)
    _commit(path, list(files), "capture: init store")
    return config


@dataclass(frozen=True)
class Store:
    root: Path
    canary: str

    @classmethod
    def open(cls, path: Path) -> Store:
        path = path.resolve()
        if not (path / "config" / "store.json").is_file() or not (path / ".git").exists():
            raise CaptureError("no capture store here; run `localgauge capture init` first")
        _refuse_nested(path)
        config = json.loads((path / "config" / "store.json").read_text())
        if config.get("schema_version") != STORE_SCHEMA_VERSION:
            raise CaptureError(f"unsupported capture store schema_version: {config.get('schema_version')!r}")
        if config.get("training") != TRAINING or not isinstance(config.get("canary"), str):
            raise CaptureError("capture store config lacks the training marker or canary")
        return cls(path, config["canary"])

    @contextmanager
    def locked(self) -> Iterator[None]:
        with open(self.root / ".git" / "localgauge-capture.lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def public_remotes(self) -> set[str]:
        path = self.root / "config" / "public-remotes.txt"
        if not path.is_file():
            return set()
        remotes = set()
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and (normalized := normalize_https_remote(line)):
                remotes.add(normalized)
        return remotes

    def private_labels(self) -> dict[str, str]:
        """Per-host label -> local path map (ignored by Git, written by the owner)."""
        path = self.root / "config" / "private-repos.json"
        if not path.is_file():
            return {}
        document = json.loads(path.read_text())
        if not isinstance(document, dict):
            raise CaptureError("config/private-repos.json must map labels to paths")
        return {str(label): str(value) for label, value in document.items()}


# --- classification --------------------------------------------------------

def normalize_https_remote(url: str) -> str | None:
    """Canonical HTTPS form, or None for anything that is not credential-free HTTPS."""
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username or parsed.password:
        return None
    if parsed.query or parsed.fragment:
        return None
    host = parsed.hostname.rstrip(".").lower()
    port = f":{parsed.port}" if parsed.port and parsed.port != 443 else ""
    path = parsed.path.rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    if not path.strip("/"):
        return None
    return f"https://{host}{port}{path}"


def anonymous_ls_remote(url: str) -> bool:
    # Run outside any repository so no repository-local auth headers, cookies or URL rewrites apply.
    with tempfile.TemporaryDirectory(prefix="localgauge-ls-remote-") as empty:
        environment = {
            **_git_environment(), "GIT_ASKPASS": "true", "SSH_ASKPASS": "true",
            "GIT_CEILING_DIRECTORIES": str(Path(empty).parent),
        }
        try:
            completed = subprocess.run(
                ["git", "-c", "credential.helper=", "-c", "http.followRedirects=false",
                 "-c", "http.extraHeader=", "-c", "http.cookieFile=",
                 "ls-remote", "--exit-code", url, "HEAD"],
                cwd=empty, env=environment, stdin=subprocess.DEVNULL,
                capture_output=True, timeout=30, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
    return completed.returncode == 0


@dataclass(frozen=True)
class Source:
    visibility: str
    label: str


def classify_source(
    store: Store, repo: str | Path, *, probe: Callable[[str], bool] = anonymous_ls_remote,
) -> Source:
    """Default private. Public only for an allowlisted HTTPS remote that answers anonymously."""
    text = str(repo)
    if urlparse(text).scheme or text.startswith("git@"):
        remote = normalize_https_remote(text)
        local = None
    else:
        local = Path(text).expanduser().resolve()
        top = _git(["rev-parse", "--show-toplevel"], local) if local.is_dir() else None
        if top is not None and top.returncode == 0:
            local = Path(top.stdout.strip()).resolve()
        origin = _git(["config", "--get", "remote.origin.url"], local) if local.is_dir() else None
        remote = normalize_https_remote(origin.stdout) if origin is not None and origin.returncode == 0 else None
    if remote is not None and remote in store.public_remotes() and probe(remote):
        return Source("public", remote)
    if local is not None:
        for label, configured in store.private_labels().items():
            if Path(configured).expanduser().resolve() == local:
                return Source("private", label if label.startswith("private:") else f"private:{label}")
        return Source("private", f"private:{local.name or 'repo'}")
    return Source("private", f"private:url-{hashlib.sha256(text.encode()).hexdigest()[:12]}")


# --- writing runs ----------------------------------------------------------

def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_week(timestamp: str) -> tuple[int, int]:
    moment = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ")
    year, week, _day = moment.isocalendar()
    return year, week


def task_text(task: str, plan: str | None) -> str:
    text = task.strip() + "\n"
    if plan and plan.strip():
        text += "\n## Plan\n\n" + plan.strip() + "\n"
    return text


def task_id(label: str, start_commit: str | None, text: str, allowed_paths: Sequence[str], commands: Sequence[Sequence[str]]) -> str:
    identity = {
        "allowed_paths": sorted(allowed_paths),
        "check_commands": [list(command) for command in commands],
        "repo": label,
        "start_commit": start_commit,
        "task": " ".join(text.split()),
    }
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()[:16]


@dataclass(frozen=True)
class CaptureResult:
    task_id: str
    run_id: str
    visibility: str
    repo: str
    new_task: bool


def _quarantine(store: Store, run_id: str, files: Mapping[str, bytes], findings: Mapping[str, list[str]]) -> Path:
    destination = f"quarantine/{run_id}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"
    for relative, data in files.items():
        _write_private(store.root, f"{destination}/{relative}", data)
    _write_private(store.root, f"{destination}/REASON.json", _json_bytes({
        "findings": {name: kinds for name, kinds in sorted(findings.items())},
        "refused_at": utc_now(),
        "run_id": run_id,
    }))
    return Path(destination)


def record_delegate_run(
    store: Store,
    *,
    repo: str | Path,
    task: str,
    plan: str | None,
    allowed_paths: Sequence[str],
    test_command: Sequence[str],
    timeout_seconds: int,
    record: Mapping[str, Any],
    started_at: str,
    produced_by: str = "tom",
    denylist: Path | None = None,
    probe: Callable[[str], bool] = anonymous_ls_remote,
) -> CaptureResult:
    """Write one candidate task (if new), its run and its transcript as one store commit."""
    if not PRODUCED_BY.fullmatch(produced_by):
        raise CaptureError("produced_by must be `tom` or `orchestrator:<name>`")
    terms = _denylist_terms(denylist)
    source = classify_source(store, repo, probe=probe)
    run_id = str(record["run_id"])
    start_commit = record.get("ref")
    text = task_text(task, plan)
    identifier = task_id(source.label, start_commit, text, allowed_paths, [test_command])
    task_dir = f"tasks/{source.visibility}/{identifier}"
    year, week = _iso_week(started_at)
    run_path = f"runs/{year:04d}/W{week:02d}/{run_id}.json"
    transcript_path = f"transcripts/{run_id}.json"

    run = copy.deepcopy(dict(record))
    diff = run.pop("diff", "") or ""
    diff_encoding = run.pop("diff_encoding", None)
    executions = run.pop("worker_tool_executions", [])
    independent = dict(run.get("independent_tests") or {})
    test_output = {key: independent.pop(key) for key in ("stdout", "stderr") if key in independent}
    run["independent_tests"] = independent
    hosted = (((run.get("setup") or {}).get("roles") or {}).get("executor") or {}).get("endpoint_class") == "hosted"
    run.update({
        "canary": store.canary,
        "capture_schema_version": CAPTURE_SCHEMA_VERSION,
        "diff_sha256": hashlib.sha256(diff.encode()).hexdigest() if diff else None,
        "endpoint_class": "hosted" if hosted or run.get("profile") == "pi-hosted-executor" else "local",
        "outcome": "pending",
        "repo": source.label,
        "started_at": started_at,
        "task_id": identifier,
        "training": TRAINING,
        "visibility": source.visibility,
    })
    transcript = {
        "canary": store.canary,
        "diff": diff,
        "diff_encoding": diff_encoding,
        "independent_test_output": test_output,
        "kind": "delegate-transcript",
        "run_id": run_id,
        "task_id": identifier,
        "training": TRAINING,
        "worker_tool_executions": executions,
    }
    documents: dict[str, str | Mapping[str, Any]] = {run_path: run, transcript_path: transcript}

    with store.locked():
        _refuse_nested(store.root)
        new_task = not (store.root / task_dir / "capture.json").exists()
        if new_task:
            documents[f"{task_dir}/TASK.md"] = text
            documents[f"{task_dir}/capture.json"] = {
                "canary": store.canary,
                "captured_at": utc_now(),
                "captured_by": WRITER,
                "check": "none",
                "delegate_run": run_id,
                "produced_by": produced_by,
                "reference_check": None,
                "repo": source.label,
                "request": {
                    "allowed_paths": list(allowed_paths),
                    "plan": plan,
                    "start_commit": start_commit,
                    "test_command": list(test_command),
                    "timeout_seconds": timeout_seconds,
                },
                "schema_version": CAPTURE_SCHEMA_VERSION,
                "source": "delegate",
                "start_check": None,
                "state": "candidate",
                "task_id": identifier,
                "training": TRAINING,
                "upstream_merged_at": None,
                "visibility": source.visibility,
            }
        files = {
            name: (value.encode() if isinstance(value, str) else _json_bytes(value))
            for name, value in documents.items()
        }
        findings = {name: kinds for name, value in documents.items() if (kinds := scan_content(value, terms))}
        if diff.startswith(BASE64_DIFF_PREFIX):
            # Scan the decoded bytes too, so non-UTF-8 diffs cannot hide text from the scan.
            decoded = base64.b64decode(diff[len(BASE64_DIFF_PREFIX):]).decode("utf-8", errors="replace")
            if kinds := scan_content(decoded, terms):
                findings[transcript_path] = sorted(set(findings.get(transcript_path, [])) | set(kinds))
        if findings:
            where = _quarantine(store, run_id, files, findings)
            summary = "; ".join(f"{name}: {', '.join(kinds)}" for name, kinds in sorted(findings.items()))
            raise CaptureRefused(
                f"capture refused, files left in {where} for review ({summary})"
            )
        for name in files:
            _refuse_symlinks(store.root, name)
            if (store.root / name).exists():
                raise CaptureError(f"capture target already exists: {name}")
        written: list[str] = []
        try:
            for name, data in files.items():
                _write_private(store.root, name, data)
                written.append(name)
            _commit(store.root, [name for name in files if not name.startswith("transcripts/")], f"capture: run {run_id}")
        except BaseException:
            # Leave no half-written capture behind: count and list read files on disk.
            _git(["reset", "-q", "--", *[name for name in written if not name.startswith("transcripts/")]], store.root)
            for name in written:
                (store.root / name).unlink(missing_ok=True)
            raise
    return CaptureResult(identifier, run_id, source.visibility, source.label, new_task)


# --- reading ---------------------------------------------------------------

def _load(path: Path, field: str) -> dict[str, Any]:
    document = json.loads(path.read_text())
    if not isinstance(document, dict) or document.get(field) != CAPTURE_SCHEMA_VERSION:
        raise CaptureError(f"unsupported {field} in {path.name}: {document.get(field) if isinstance(document, dict) else None!r}")
    return document


def load_runs(store: Store) -> list[dict[str, Any]]:
    return [_load(path, "capture_schema_version") for path in sorted((store.root / "runs").glob("*/*/*.json"))]


def load_tasks(store: Store) -> list[dict[str, Any]]:
    return [_load(path, "schema_version") for path in sorted((store.root / "tasks").glob("*/*/capture.json"))]


def list_tasks(store: Store) -> list[dict[str, Any]]:
    runs = Counter(run.get("task_id") for run in load_runs(store))
    rows = []
    for task in load_tasks(store):
        text_path = store.root / "tasks" / task["visibility"] / task["task_id"] / "TASK.md"
        first_line = next((line for line in text_path.read_text().splitlines() if line.strip()), "") if text_path.is_file() else ""
        rows.append({
            "captured_at": task.get("captured_at"),
            "repo": task.get("repo"),
            "runs": runs.get(task["task_id"], 0),
            "state": task.get("state"),
            "task_id": task["task_id"],
            "title": first_line[:72],
            "visibility": task.get("visibility"),
        })
    return sorted(rows, key=lambda row: (row["captured_at"] or "", row["task_id"]))


def count_runs(store: Store, week: str | None = None) -> list[dict[str, Any]]:
    weeks: dict[str, Counter[str]] = {}
    for run in load_runs(store):
        year, number = _iso_week(run["started_at"])
        label = f"{year:04d}-W{number:02d}"
        if week and label != week:
            continue
        counter = weeks.setdefault(label, Counter())
        counter["runs"] += 1
        counter[f"verdict:{run.get('status', 'unknown')}"] += 1
        counter[f"outcome:{run.get('outcome', 'pending')}"] += 1
        counter[f"endpoint:{run.get('endpoint_class', 'local')}"] += 1
    return [
        {
            "week": label,
            "runs": counter["runs"],
            "verdict": {name: counter[f"verdict:{name}"] for name in ("passed", "failed", "error")},
            "outcome": {name: counter[f"outcome:{name}"] for name in ("kept", "reworked", "rejected", "pending")},
            "endpoint": {name: counter[f"endpoint:{name}"] for name in ("local", "hosted")},
        }
        for label, counter in sorted(weeks.items())
    ]


# --- command line ----------------------------------------------------------

def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="localgauge capture", description=__doc__.splitlines()[0])
    result.add_argument("--store", help=f"Store path (default: ${STORE_ENV} or {DEFAULT_STORE})")
    commands = result.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Create a new private store (no remote)")
    listing = commands.add_parser("list", help="List captured tasks")
    listing.add_argument("--json", action="store_true")
    counting = commands.add_parser("count", help="Count runs by ISO week, verdict and outcome")
    counting.add_argument("--week", help="One ISO week, for example 2026-W50")
    counting.add_argument("--json", action="store_true")
    return result


def main(arguments: Sequence[str] | None = None) -> int:
    args = parser().parse_args(arguments)
    if args.command == "count" and args.week and not re.fullmatch(r"\d{4}-W\d{2}", args.week):
        print("--week must look like 2026-W50", file=sys.stderr)
        return 2
    path = store_path(args.store)
    try:
        if args.command == "init":
            init_store(path)
            print(f"created capture store at {path}")
            print("add public HTTPS remotes to config/public-remotes.txt; no Git remote was added")
            return 0
        store = Store.open(path)
        if args.command == "list":
            rows = list_tasks(store)
            if args.json:
                print(json.dumps(rows, indent=2, sort_keys=True))
            elif not rows:
                print("no captured tasks")
            else:
                for row in rows:
                    print(f"{row['task_id']}  {row['visibility']:<7}  {row['state']:<9}  runs {row['runs']:<3}  {row['repo']}  {row['title']}")
            return 0
        rows = count_runs(store, args.week)
        if args.json:
            print(json.dumps(rows, indent=2, sort_keys=True))
        elif not rows:
            print("no captured runs")
        else:
            for row in rows:
                verdict = " ".join(f"{name} {value}" for name, value in row["verdict"].items())
                outcome = " ".join(f"{name} {value}" for name, value in row["outcome"].items())
                endpoint = " ".join(f"{name} {value}" for name, value in row["endpoint"].items())
                print(f"{row['week']}  runs {row['runs']}  | {verdict}  | {outcome}  | {endpoint}")
        return 0
    except (CaptureError, OSError, ValueError) as error:
        print(f"capture: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
