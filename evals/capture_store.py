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
    if path.is_symlink():
        raise CaptureError(f"refusing a symlink inside the capture store: {relative}")
    # Write a temporary file and rename it, so a failed write never truncates the old file.
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(data)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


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


def resolve_start_commit(repo: str | Path, ref: str | None) -> str | None:
    """Commit a delegate run will start from, resolved before any setup step can fail."""
    text = str(repo)
    if urlparse(text).scheme or text.startswith("git@"):
        return ref.lower() if ref and re.fullmatch(r"[0-9a-fA-F]{40}", ref) else None
    path = Path(text).expanduser()
    if not path.is_dir():
        return None
    try:
        completed = _git(["rev-parse", "--verify", "--quiet", f"{ref or 'HEAD'}^{{commit}}"], path)
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


# --- hosted refusal ----------------------------------------------------------

def is_hosted_profile(profile: str) -> bool:
    from evals.routes import RESPONSES_PROFILES

    return profile in RESPONSES_PROFILES or "hosted" in profile.split("-")


def refuse_hosted_private(visibility: str, profile: str) -> None:
    """Private code never reaches a hosted model; refuse before any task preparation."""
    if visibility != "public" and is_hosted_profile(profile):
        raise CaptureError(f"refusing to give a {visibility} task to the hosted profile {profile}")


def task_for_profile(store: Store, identifier: str, profile: str) -> Path:
    """The store's task loader: the task directory, refused for private tasks on hosted profiles."""
    matches = [path for path in (store.root / "tasks").glob(f"*/{identifier}/capture.json")]
    if len(matches) != 1 or not re.fullmatch(r"[0-9a-f]{16}", identifier):
        raise CaptureError(f"no captured task {identifier}")
    task = _load(matches[0], "schema_version")
    refuse_hosted_private(str(task.get("visibility")), profile)
    return matches[0].parent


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
    start_commit: str | None = None,
) -> CaptureResult:
    """Write one candidate task (if new), its run and its transcript as one store commit.

    `start_commit` is the commit resolved before the run. It is used when the record has
    no `ref` (a run that failed during setup), so a retry lands on the same task.
    """
    if not PRODUCED_BY.fullmatch(produced_by):
        raise CaptureError("produced_by must be `tom` or `orchestrator:<name>`")
    source = classify_source(store, repo, probe=probe)
    terms = scan_terms(source.visibility, denylist)
    run_id = str(record["run_id"])
    start_commit = record.get("ref") or start_commit
    text = task_text(task, plan)
    identifier = task_id(source.label, start_commit, text, allowed_paths, [test_command])
    task_dir = f"tasks/{source.visibility}/{identifier}"
    year, week = _iso_week(started_at)
    run_path = f"runs/{year:04d}/W{week:02d}/{run_id}.json"
    transcript_path = f"transcripts/{run_id}.json"

    run = copy.deepcopy(dict(record))
    diff = run.pop("diff", "") or ""
    diff_encoding = run.pop("diff_encoding", None)
    # An escalated run carries the diff of each attempt; those go to the transcript too.
    attempt_diffs = run.pop("attempt_diffs", None)
    executions = run.pop("worker_tool_executions", [])
    independent = dict(run.get("independent_tests") or {})
    test_output = {key: independent.pop(key) for key in ("stdout", "stderr") if key in independent}
    run["independent_tests"] = independent
    hosted = (((run.get("setup") or {}).get("roles") or {}).get("executor") or {}).get("endpoint_class") == "hosted"
    # A run that sent any hosted request is not local, even when the local attempt's diff is the result.
    escalation = run.get("escalation") if isinstance(run.get("escalation"), Mapping) else {}
    hosted = hosted or run.get("route") == "local_then_hosted" or int(escalation.get("requests") or 0) > 0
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
        **({"attempt_diffs": attempt_diffs} if attempt_diffs is not None else {}),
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
        extra: dict[str, str] = {}
        # Scan the decoded bytes too, so non-UTF-8 diffs cannot hide text from the scan.
        decoded = [
            base64.b64decode(value[len(BASE64_DIFF_PREFIX):]).decode("utf-8", errors="replace")
            for value in (diff, *(attempt_diffs or {}).values())
            if isinstance(value, str) and value.startswith(BASE64_DIFF_PREFIX)
        ]
        if decoded:
            extra[transcript_path] = "\n".join(decoded)
        write_documents(
            store, documents, terms=terms, quarantine_id=run_id, message=f"capture: run {run_id}",
            extra_scans=extra,
        )
    return CaptureResult(identifier, run_id, source.visibility, source.label, new_task)


def scan_terms(visibility: str, denylist: Path | None) -> tuple[str, ...]:
    """Publication-denylist terms for a capture of this visibility.

    Private captures can never be published, so they skip the denylist. Home-path and
    secret scans still run on every file; promotion runs the denylist again.
    """
    return _denylist_terms(denylist) if visibility == "public" else ()


def write_documents(
    store: Store,
    documents: Mapping[str, bytes | str | Mapping[str, Any]],
    *,
    terms: Sequence[str],
    quarantine_id: str,
    message: str,
    replace: Sequence[str] = (),
    extra_scans: Mapping[str, str] | None = None,
) -> None:
    """Scan, write and commit documents as one store commit. Call with the store locked.

    A scan hit moves every file to quarantine and raises CaptureRefused. Only paths
    named in `replace` may already exist. Files under transcripts/ are written but not committed.
    """
    files = {
        name: value if isinstance(value, bytes) else value.encode() if isinstance(value, str) else _json_bytes(value)
        for name, value in documents.items()
    }
    findings = {
        name: kinds for name, value in documents.items()
        if (kinds := scan_content(value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value, terms))
    }
    for name, text in (extra_scans or {}).items():
        if kinds := scan_content(text, terms):
            findings[name] = sorted(set(findings.get(name, [])) | set(kinds))
    if findings:
        where = _quarantine(store, quarantine_id, files, findings)
        summary = "; ".join(f"{name}: {', '.join(kinds)}" for name, kinds in sorted(findings.items()))
        raise CaptureRefused(f"capture refused, files left in {where} for review ({summary})")
    previous: dict[str, bytes] = {}
    for name in files:
        _refuse_symlinks(store.root, name)
        if (store.root / name).exists():
            if name not in replace:
                raise CaptureError(f"capture target already exists: {name}")
            previous[name] = (store.root / name).read_bytes()
    written: list[str] = []
    committed = [name for name in files if not name.startswith("transcripts/")]
    try:
        for name, data in files.items():
            _write_private(store.root, name, data)
            written.append(name)
        _commit(store.root, committed, message)
    except BaseException:
        # Leave no half-written capture behind: count and list read files on disk.
        try:
            _git(["reset", "-q", "--", *[name for name in written if name in committed]], store.root)
        except (OSError, subprocess.SubprocessError):
            pass  # Restore the files below even when the index cleanup fails.
        for name in written:
            if name in previous:
                _write_private(store.root, name, previous[name])
            else:
                (store.root / name).unlink(missing_ok=True)
        raise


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


OUTCOMES = ("kept", "reworked", "rejected", "pending", "no-diff")
OVERRIDE_OUTCOMES = ("kept", "reworked", "rejected")
LIVE_SOURCES = ("delegate",)


def record_override(store: Store, run_id: str, outcome: str, reason: str, *, denylist: Path | None = None) -> str:
    """Write overrides/<run_id>-<utc>.json as one store commit; the latest override wins."""
    if outcome not in OVERRIDE_OUTCOMES:
        raise CaptureError(f"--outcome must be one of {', '.join(OVERRIDE_OUTCOMES)}")
    if not reason.strip():
        raise CaptureError("--reason must not be empty")
    runs = {run["run_id"]: run for run in load_runs(store)}
    if run_id not in runs:
        raise CaptureError(f"no captured run {run_id}")
    with store.locked():
        at = utc_now()
        name = f"overrides/{run_id}-{at.replace('-', '').replace(':', '')}.json"
        serial = 1
        while (store.root / name).exists():
            serial += 1
            name = f"overrides/{run_id}-{at.replace('-', '').replace(':', '')}-{serial}.json"
        document = {
            "at": at,
            "by": "tom",
            "canary": store.canary,
            "capture_schema_version": CAPTURE_SCHEMA_VERSION,
            "outcome": outcome,
            "reason": reason.strip(),
            "run_id": run_id,
            "training": TRAINING,
        }
        terms = scan_terms(str(runs[run_id].get("visibility")), denylist)
        write_documents(store, {name: document}, terms=terms, quarantine_id=f"override-{run_id}",
                        message=f"capture: override {run_id}")
    return name


def load_overrides(store: Store) -> dict[str, dict[str, Any]]:
    """Latest override per run, by time and then file name."""
    latest: dict[str, tuple[tuple[str, int], dict[str, Any]]] = {}
    for path in sorted((store.root / "overrides").glob("*.json")):
        document = _load(path, "capture_schema_version")
        suffix = re.search(r"Z-(\d+)\.json$", path.name)
        key = (str(document.get("at")), int(suffix.group(1)) if suffix else 1)
        run_id = str(document.get("run_id"))
        if document.get("outcome") in OVERRIDE_OUTCOMES and (run_id not in latest or key > latest[run_id][0]):
            latest[run_id] = (key, document)
    return {run_id: document for run_id, (_key, document) in latest.items()}


ROUTE_MIX_KEYS = (
    "solved_locally", "solved_after_escalation", "escalation_failed",
    "escalation_skipped_or_unavailable", "hosted", "local_unsolved",
)


def _route_of(run: Mapping[str, Any]) -> str:
    """Which route solved (or failed to solve) one run, in exactly one bucket."""
    escalation = run.get("escalation") if isinstance(run.get("escalation"), Mapping) else {}
    if "route" not in run and not escalation:
        # An old record, written before routes and escalation existed.
        if run.get("endpoint_class") == "hosted":
            return "hosted"
        return "solved_locally" if run.get("status") == "passed" else "local_unsolved"
    if run.get("route") == "hosted":
        return "hosted"
    status = escalation.get("status")
    if status == "passed":
        return "solved_after_escalation"
    if status == "failed":
        return "escalation_failed"
    if run.get("status") == "passed":
        return "solved_locally"
    if status in ("skipped", "unavailable"):
        return "escalation_skipped_or_unavailable"
    return "local_unsolved"


def _hosted_requests(run: Mapping[str, Any]) -> int:
    """Hosted requests one run sent; missing or non-integer counts are zero."""
    escalation = run.get("escalation") if isinstance(run.get("escalation"), Mapping) else None
    if escalation is not None:
        value = escalation.get("requests")
        return value if isinstance(value, int) and not isinstance(value, bool) else 0
    if run.get("endpoint_class") == "hosted":
        tokens = run.get("tokens")
        value = tokens.get("requests") if isinstance(tokens, Mapping) else None
        return value if isinstance(value, int) and not isinstance(value, bool) else 0
    return 0


def count_runs(store: Store, week: str | None = None) -> list[dict[str, Any]]:
    """Runs per ISO week by verdict, outcome and endpoint, plus the N3 number.

    N3 counts distinct tasks with a live, local run that passed and was kept. Overrides
    replace the reconciled outcome. A week is final when no run in it is still pending.

    Each row also carries `route_mix`, putting every run in exactly one of solved_locally,
    solved_after_escalation, escalation_failed, escalation_skipped_or_unavailable, hosted
    or local_unsolved, and `hosted_requests`, the week's total hosted requests.
    """
    with store.locked():
        tasks, overrides, runs = load_tasks(store), load_overrides(store), load_runs(store)
    sources = {task["task_id"]: task.get("source") for task in tasks}
    weeks: dict[str, Counter[str]] = {}
    routes: dict[str, Counter[str]] = {}
    hosted_requests: Counter[str] = Counter()
    counted: dict[str, set[str]] = {}
    for run in runs:
        year, number = _iso_week(run["started_at"])
        label = f"{year:04d}-W{number:02d}"
        if week and label != week:
            continue
        counter = weeks.setdefault(label, Counter())
        override = overrides.get(str(run.get("run_id")))
        outcome = override["outcome"] if override else run.get("outcome", "pending")
        endpoint = run.get("endpoint_class", "local")
        counter["runs"] += 1
        counter[f"verdict:{run.get('status', 'unknown')}"] += 1
        counter[f"outcome:{outcome}"] += 1
        counter[f"endpoint:{endpoint}"] += 1
        counter["overrides"] += 1 if override else 0
        routes.setdefault(label, Counter())[_route_of(run)] += 1
        hosted_requests[label] += _hosted_requests(run)
        if (outcome == "kept" and run.get("status") == "passed" and endpoint == "local"
                and sources.get(run.get("task_id")) in LIVE_SOURCES):
            counted.setdefault(label, set()).add(str(run.get("task_id")))
    rows = []
    for label, counter in sorted(weeks.items()):
        endpoints = {name: counter[f"endpoint:{name}"] for name in ("local", "hosted")}
        rows.append({
            "week": label,
            "runs": counter["runs"],
            "verdict": {name: counter[f"verdict:{name}"] for name in ("passed", "unverified", "failed", "error")},
            "outcome": {name: counter[f"outcome:{name}"] for name in OUTCOMES},
            "endpoint": endpoints,
            "local_share": round(endpoints["local"] / counter["runs"], 3) if counter["runs"] else None,
            "overrides": counter["overrides"],
            "n3": len(counted.get(label, ())),
            "final": counter["outcome:pending"] == 0,
            "route_mix": {name: routes[label][name] for name in ROUTE_MIX_KEYS},
            "hosted_requests": hosted_requests[label],
        })
    return rows


# --- command line ----------------------------------------------------------

def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="localgauge capture", description=__doc__.splitlines()[0])
    result.add_argument("--store", help=f"Store path (default: ${STORE_ENV} or {DEFAULT_STORE})")
    commands = result.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Create a new private store (no remote)")
    listing = commands.add_parser("list", help="List captured tasks")
    listing.add_argument("--json", action="store_true")
    counting = commands.add_parser("count", help="Count runs and the N3 number by ISO week")
    counting.add_argument("--week", help="One ISO week, for example 2026-W50")
    counting.add_argument("--json", action="store_true")
    reconciling = commands.add_parser("reconcile", help="Decide outcomes for pending runs from what landed")
    reconciling.add_argument("--json", action="store_true")
    overriding = commands.add_parser("override", help="Set a run's outcome by hand; the latest override wins")
    overriding.add_argument("run_id")
    overriding.add_argument("--outcome", required=True, choices=OVERRIDE_OUTCOMES)
    overriding.add_argument("--reason", required=True)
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
        denylist = os.environ.get(DENYLIST_ENV)
        if args.command == "override":
            name = record_override(store, args.run_id, args.outcome, args.reason,
                                   denylist=Path(denylist) if denylist else None)
            print(f"recorded {name}")
            return 0
        if args.command == "reconcile":
            from evals.capture_reconcile import reconcile

            report = reconcile(store, denylist=Path(denylist) if denylist else None)
            if args.json:
                print(json.dumps({
                    "changed": [vars(change) for change in report.changes],
                    "skipped": [vars(change) for change in report.skipped],
                }, indent=2, sort_keys=True))
                return 0
            for change in report.changes:
                print(f"{change.run_id}  task {change.task_id}  {change.outcome:<8}  {change.detail}  (task {change.task_state})")
            for change in report.skipped:
                print(f"{change.run_id}  task {change.task_id}  pending   {change.detail}")
            if not report.changes and not report.skipped:
                print("no pending runs")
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
                share = f" (local {row['local_share']:.0%})" if row["local_share"] is not None else ""
                final = "final" if row["final"] else "open"
                mix = row["route_mix"]
                print(f"{row['week']}  runs {row['runs']}  | {verdict}  | {outcome}  | {endpoint}{share}"
                      f"  | overrides {row['overrides']}  | N3 {row['n3']} ({final})"
                      f"  | solved locally {mix['solved_locally']}  after escalation {mix['solved_after_escalation']}"
                      f"  escalation failed {mix['escalation_failed']}"
                      f"  skipped or unavailable {mix['escalation_skipped_or_unavailable']}"
                      f"  hosted {mix['hosted']}  local unsolved {mix['local_unsolved']}"
                      f"  | hosted requests {row['hosted_requests']}")
        return 0
    except (CaptureError, OSError, ValueError) as error:
        print(f"capture: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
