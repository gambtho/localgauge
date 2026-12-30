"""Portable manifests and offline verification for pinned real-world coding tasks."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evals.sandbox import (
    GO_MOD_CACHE,
    OfflineSandboxPaths,
    build_bwrap_command,
    build_offline_bwrap_command,
    configured_tools,
)
from evals.task import _git_environment

CATEGORIES = frozenset({
    "small-bugfix",
    "unit-test-generation",
    "diagnose-failing-ci",
    "multi-file-feature",
    "code-review",
    "behavior-preserving-refactor",
    "tool-call-recovery",
    "plan-following",
})
MAX_ARTIFACT_BYTES = 200 * 1024
MAX_LISTED_IGNORED_FILES = 50
SOURCE_DOWNLOAD_TIMEOUT_SECONDS = 1800


def _neutralize_source_imports(root: Path) -> None:
    """Replace the exported Go module path with a neutral public placeholder."""
    go_mod = root / "go.mod"
    if not go_mod.is_file():
        return
    module_match = re.search(r"(?m)^module\s+(\S+)", go_mod.read_text())
    if module_match is None:
        return
    original = module_match.group(1)
    parts = original.split("/")
    replacement = "example.invalid/" + "/".join(parts[2:]) if len(parts) >= 3 else "example.invalid/repository"
    module_pattern = re.compile(re.escape(original) + r"(?=/|[\s\"']|$)")
    candidates = [go_mod, root / "go.sum", *root.rglob("*.go")]
    for path in candidates:
        if path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            continue
        if module_pattern.search(text):
            path.write_text(module_pattern.sub(replacement, text))


def _format_go_files(root: Path) -> None:
    """Make the baseline gofmt-clean, so a solver's routine `go fmt ./...` changes only its own files.

    The neutral module path sorts differently from the original one, and some sources were
    not clean to begin with.
    """
    if not (root / "go.mod").is_file():
        return
    configured = configured_tools()[0].get("go")
    gofmt = Path(configured).resolve().with_name("gofmt") if isinstance(configured, str) else shutil.which("gofmt")
    if gofmt is None or not Path(gofmt).is_file():
        raise RuntimeError("preparing a Go task needs gofmt, which ships with Go; put Go's bin directory on PATH")
    # Run outside the exported tree, so its version-manager files do not pick the tool.
    listed = subprocess.run([str(gofmt), "-l", str(root)], cwd=root.parent, text=True, capture_output=True, check=False)
    # Exit 2 means some file does not parse, such as a parser fixture. gofmt leaves those alone.
    if listed.returncode not in (0, 2):
        raise RuntimeError(f"gofmt could not check the baseline: {listed.stderr.strip()}")
    unformatted = [path for path in listed.stdout.splitlines() if not Path(path).is_symlink()]
    if unformatted:
        subprocess.run([str(gofmt), "-w", *unformatted], cwd=root.parent, capture_output=True, check=True)


@dataclass(frozen=True)
class SourceSpec:
    url: str | None
    url_env: str | None
    license: str
    start_commit: str
    reference_commit: str

    def resolved_url(self) -> str:
        """Resolve an optional environment override or the literal source URL."""
        if self.url_env is not None:
            configured = os.environ.get(self.url_env)
            if configured:
                return configured
        if self.url is not None:
            return self.url
        assert self.url_env is not None
        raise RuntimeError(f"source checkout requires environment variable {self.url_env}")


@dataclass(frozen=True)
class RuntimeSpec:
    language: str
    commands: tuple[tuple[str, ...], ...]
    timeout_seconds: int
    solver_commands: tuple[tuple[str, ...], ...] | None = None

    @property
    def visible_commands(self) -> tuple[tuple[str, ...], ...]:
        return self.commands[:1] if self.solver_commands is None else self.solver_commands


@dataclass(frozen=True)
class PathSpec:
    allowed: tuple[str, ...]
    protected: tuple[str, ...]


@dataclass(frozen=True)
class AcceptanceSpec:
    kind: str
    expected_start_failure: str
    require_diff: bool
    options: Mapping[str, Any]


@dataclass(frozen=True)
class RealTaskManifest:
    path: Path
    directory: Path
    name: str
    category: str
    prompt_file: Path
    source: SourceSpec
    runtime: RuntimeSpec
    paths: PathSpec
    patches: Mapping[str, Path]
    acceptance: AcceptanceSpec
    raw: Mapping[str, Any]
    validation_variants: Mapping[str, tuple[str, ...]]

    @classmethod
    def load(cls, path: Path | str) -> RealTaskManifest:
        path = Path(path).resolve()
        document = json.loads(path.read_text())
        if not isinstance(document, dict):
            raise TypeError("task manifest must be a JSON object")
        if document.get("schema_version") != 1:
            raise ValueError("task manifest schema_version must be 1")
        for field in ("name", "category", "prompt_file", "source", "runtime", "paths", "patches", "acceptance"):
            if field not in document:
                raise ValueError(f"task manifest is missing {field}")

        name = _nonempty_string(document, "name")
        category = _nonempty_string(document, "category")
        if category not in CATEGORIES:
            raise ValueError(f"unknown task category: {category}")

        directory = path.parent
        prompt_file = _local_file(directory, document["prompt_file"], "prompt_file")
        source_document = _mapping(document, "source")
        url = source_document.get("url")
        url_env = source_document.get("url_env")
        has_url = isinstance(url, str) and bool(url.strip())
        has_url_env = isinstance(url_env, str) and bool(url_env.strip())
        if not has_url and not has_url_env:
            raise ValueError("source must define url, url_env, or both")
        source = SourceSpec(
            url=url.strip() if has_url else None,
            url_env=url_env.strip() if has_url_env else None,
            license=_nonempty_string(source_document, "license"),
            start_commit=_commit(source_document, "start_commit"),
            reference_commit=_commit(source_document, "reference_commit"),
        )

        runtime_document = _mapping(document, "runtime")
        commands = _command_list(runtime_document.get("commands"), "runtime.commands")
        if not commands:
            raise ValueError("runtime.commands must be non-empty")
        solver_commands = (
            _command_list(runtime_document["solver_commands"], "runtime.solver_commands")
            if "solver_commands" in runtime_document else None
        )
        timeout = runtime_document.get("timeout_seconds")
        if not isinstance(timeout, int) or isinstance(timeout, bool) or not 0 < timeout <= 60:
            raise ValueError("runtime.timeout_seconds must be an integer from 1 to 60")
        runtime = RuntimeSpec(
            language=_nonempty_string(runtime_document, "language"),
            commands=commands,
            timeout_seconds=timeout,
            solver_commands=solver_commands,
        )

        paths_document = _mapping(document, "paths")
        paths = PathSpec(
            allowed=tuple(_relative_path(value, "paths").as_posix() for value in _string_tuple(paths_document, "allowed")),
            protected=tuple(_relative_path(value, "paths").as_posix() for value in _string_tuple(paths_document, "protected")),
        )

        patch_document = _mapping(document, "patches")
        patches: dict[str, Path] = {}
        if not patch_document:
            raise ValueError("patches must not be empty")
        for label, relative in patch_document.items():
            if not isinstance(label, str) or not label:
                raise ValueError("patch labels must be non-empty strings")
            patch = _local_file(directory, relative, f"patch {label}")
            if patch.stat().st_size > MAX_ARTIFACT_BYTES:
                raise ValueError(f"patch {label} exceeds 200 KiB")
            patches[label] = patch

        acceptance_document = _mapping(document, "acceptance")
        known_findings = acceptance_document.get("known_findings")
        if known_findings is not None:
            if not isinstance(known_findings, list):
                raise TypeError("acceptance.known_findings must be a list")
            for finding in known_findings:
                if not isinstance(finding, Mapping):
                    raise TypeError("known finding must be an object")
                alternatives = finding.get("alternatives")
                if alternatives is None:
                    continue
                if not isinstance(alternatives, list):
                    raise TypeError("known finding alternatives must be a list")
                for alternative in alternatives:
                    if not isinstance(alternative, Mapping) or not isinstance(alternative.get("path"), str) or not isinstance(alternative.get("line"), int) or isinstance(alternative.get("line"), bool) or alternative["line"] < 1:
                        raise ValueError("known finding alternative must contain path and positive line")
        acceptance = AcceptanceSpec(
            kind=_nonempty_string(acceptance_document, "kind"),
            expected_start_failure=_nonempty_string(acceptance_document, "expected_start_failure"),
            require_diff=_boolean(acceptance_document, "require_diff"),
            options={
                key: value
                for key, value in acceptance_document.items()
                if key not in {"kind", "expected_start_failure", "require_diff"}
            },
        )
        variants: dict[str, tuple[str, ...]] = {}
        variant_document = _mapping(document, "validation_variants") if "validation_variants" in document else {}
        for label, criteria in variant_document.items():
            if label not in patches or label in ("setup", "hidden", "reference", acceptance.options.get("reference_patch")):
                raise ValueError(f"invalid validation variant patch label: {label}")
            if not isinstance(criteria, list) or not all(isinstance(value, str) and value for value in criteria):
                raise ValueError("validation variant criteria must be a list of strings")
            variants[label] = tuple(criteria)
        return cls(
            path=path,
            directory=directory,
            name=name,
            category=category,
            prompt_file=prompt_file,
            source=source,
            runtime=runtime,
            paths=paths,
            patches=patches,
            acceptance=acceptance,
            raw=document,
            validation_variants=variants,
        )

    @property
    def prompt(self) -> str:
        return self.prompt_file.read_text().strip() + "\n"


@dataclass(frozen=True)
class PreparedAttempt:
    manifest: RealTaskManifest
    root: Path
    baseline_snapshot: Mapping[str, str]
    baseline_commit: str
    cache_paths: Mapping[str, Path]
    baseline_contents: Mapping[str, bytes]


def prepare_real_attempt(
    manifest: RealTaskManifest,
    source_cache: Path | str,
    destination: Path | str,
    *,
    cache_only: bool = False,
) -> PreparedAttempt:
    """Export a pinned commit without carrying upstream Git history into the task."""
    source_cache = Path(source_cache).resolve()
    destination = Path(destination).resolve()
    if destination.exists():
        raise FileExistsError(f"attempt destination already exists: {destination}")
    if destination.is_relative_to(source_cache):
        raise ValueError("attempt destination must not be inside the source cache")

    try:
        source_url = manifest.source.resolved_url()
    except RuntimeError:
        if not cache_only:
            raise
        source_url = None
    source_root = _ensure_source_checkout(source_url, source_cache, fetch=not cache_only)
    destination.mkdir(parents=True)
    index = destination.parent / f"git-index-{os.getpid()}-{destination.name}"
    environment = _git_environment()
    environment["GIT_INDEX_FILE"] = str(index)
    try:
        subprocess.run(["git", "read-tree", manifest.source.start_commit], cwd=source_root, env=environment, check=True)
        subprocess.run(["git", "checkout-index", "-a", f"--prefix={destination}/"], cwd=source_root, env=environment, check=True)
        destination_root = destination.resolve()
        for path in destination.rglob("*"):
            if not path.is_symlink():
                continue
            target = (path.parent / os.readlink(path)).resolve(strict=False)
            if not target.is_relative_to(destination_root):
                path.unlink()
    finally:
        index.unlink(missing_ok=True)

    _neutralize_source_imports(destination)
    setup = manifest.patches.get("setup")
    if setup:
        subprocess.run(
            ["git", "apply", "--whitespace=nowarn", str(setup)],
            cwd=destination,
            env=_git_environment(),
            capture_output=True,
            check=True,
        )
    _format_go_files(destination)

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
    baseline_commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=destination,
        env=git_env,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    return PreparedAttempt(
        manifest=manifest,
        root=destination,
        baseline_snapshot=source_tree_snapshot(destination),
        baseline_commit=baseline_commit,
        cache_paths={"source": source_root},
        baseline_contents=_regular_file_contents(destination),
    )


def source_tree_snapshot(root: Path) -> dict[str, str]:
    """Hash regular files and symlink targets, excluding generated Git state."""
    root = Path(root).resolve()
    snapshot: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0] == ".git":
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


def remove_new_ignored_files(prepared: PreparedAttempt, root: Path) -> dict[str, Any]:
    """Delete files the start tree's ignore rules cover, unless the start tree had them.

    Deleting, not skipping, keeps code in an ignored folder away from the hidden tests.
    """
    new: list[str] = []
    for folder, folders, files in os.walk(root):
        if Path(folder) == root and ".git" in folders:
            folders.remove(".git")
        links = [name for name in folders if os.path.islink(os.path.join(folder, name))]
        new += [os.path.relpath(os.path.join(folder, name), root) for name in [*files, *links]]
    new = sorted(path for path in new if path not in prepared.baseline_snapshot and path != ".git")
    # A separate repository holds only the start tree's rules, so nothing the solver did can change them.
    with tempfile.TemporaryDirectory(prefix="model-real-ignore-") as temporary:
        for name, content in prepared.baseline_contents.items():
            if Path(name).name == ".gitignore":
                rules = Path(temporary) / name
                rules.parent.mkdir(parents=True, exist_ok=True)
                rules.write_bytes(content)
        environment = _git_environment()
        subprocess.run(["git", "init", "-q", "--template="], cwd=temporary, env=environment, check=True)
        checked = subprocess.run(
            # "./" keeps a name that starts with ":" from being read as a pathspec option.
            # Git reads the host user's own ignore file unless core.excludesFile says otherwise.
            ["git", "-c", f"core.excludesFile={os.devnull}", "check-ignore", "-z", "--stdin"],
            cwd=temporary, env=environment, input=b"".join(os.fsencode(f"./{path}\0") for path in new),
            capture_output=True, check=False,
        )
    if checked.returncode not in (0, 1):  # 1 means that no path is ignored.
        raise RuntimeError(f"git could not check for ignored files: {os.fsdecode(checked.stderr).strip()}")
    removed = [os.fsdecode(path).removeprefix("./") for path in checked.stdout.split(b"\0") if path]
    for path in removed:
        try:
            (root / path).unlink()
        except PermissionError:  # Tools such as Go's module cache make folders read-only.
            (root / path).parent.chmod(0o700)
            (root / path).unlink()
    return {"rule": "remove_new", "removed_count": len(removed), "removed": removed[:MAX_LISTED_IGNORED_FILES]}


def prefetch_go_modules(root: Path | str, module_cache: Path | str, *, timeout_seconds: int) -> None:
    """Populate a caller-owned module cache before the task enters the offline sandbox."""
    root = Path(root).resolve()
    module_cache = Path(module_cache).resolve()
    if not (root / "go.mod").is_file():
        return
    module_cache.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment.update({
        "GOMODCACHE": str(module_cache),
        "GOTOOLCHAIN": "local",
        "GOPROXY": environment.get("GOPROXY", "https://proxy.golang.org,direct"),
    })
    with tempfile.TemporaryDirectory(prefix="model-real-prefetch-") as temporary:
        disposable = Path(temporary) / "source"
        shutil.copytree(root, disposable, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        subprocess.run(
            ["go", "mod", "download"],
            cwd=disposable,
            env=environment,
            text=True,
            capture_output=True,
            check=True,
            timeout=timeout_seconds,
        )


def stage_solver_go_modules(root: Path, shared_cache: Path, destination: Path) -> Path | None:
    """Stage only this baseline's dependencies, without a network or shared-cache mount."""
    if not (root / "go.mod").is_file():
        return None
    destination = destination.resolve()
    destination.mkdir()
    # Use Go's resolver and cache encoding, not the contents of the shared cache
    # as an allowlist. The shared cache's download tree is already a Go file proxy.
    with tempfile.TemporaryDirectory(prefix="model-solver-modules-") as temporary:
        scratch = Path(temporary)
        for name in ("go.mod", "go.sum"):
            if (root / name).is_file():
                shutil.copyfile(root / name, scratch / name)
        environment = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(scratch),
            "GOENV": "off",
            "GOWORK": "off",
            "GOTOOLCHAIN": "local",
            "GOPROXY": (shared_cache.resolve() / "cache" / "download").as_uri(),
            "GONOPROXY": "none",
            "GOSUMDB": "off",  # Offline: Go still checks the baseline's go.sum.
            "GOMODCACHE": str(destination),
        }
        completed = subprocess.run(
            ["go", "mod", "download", "-modcacherw"],
            cwd=scratch, env=environment, text=True, capture_output=True, timeout=120, check=False,
        )
        if completed.returncode:
            raise RuntimeError(f"cannot stage solver Go dependencies: {completed.stderr.strip()}")
    return destination


def make_offline_verification_runner(
    module_cache: Path | str,
    state_parent: Path | str,
    *,
    run_control=None,
):
    """Return an evaluator callback backed by the Pi/Node-free bwrap sandbox."""
    module_cache = Path(module_cache).resolve()
    module_cache.mkdir(parents=True, exist_ok=True)
    return _make_offline_runner(module_cache, state_parent, run_control=run_control)


def make_solver_feedback_runner(module_cache: Path | None, state_parent: Path):
    """Use solver mounts for visible commands, without requiring Pi or Node."""
    return _make_offline_runner(module_cache, state_parent, solver=True)


def _make_offline_runner(module_cache, state_parent, *, solver=False, run_control=None):
    state_parent = Path(state_parent).resolve()
    state_parent.mkdir(parents=True, exist_ok=True)
    paths = OfflineSandboxPaths.from_host()
    state_dir = Path(tempfile.mkdtemp(prefix="feedback-" if solver else "verification-", dir=state_parent))

    def run(root: Path, command: Sequence[str], env: Mapping[str, str], timeout: int, network_isolated: bool):
        del env  # Current real tasks use the fixed, reproducible Go environment.
        if run_control is not None and run_control.cancelled.is_set():
            raise KeyboardInterrupt
        options = {
            "task_dir": Path(root),
            "state_dir": state_dir,
            "inner_command": list(command),
            "network_isolated": network_isolated,
        }
        if solver:
            sandbox_command = build_bwrap_command(
                paths, **options, read_only_binds=((module_cache, GO_MOD_CACHE),) if module_cache else (),
            )
        else:
            assert module_cache is not None
            sandbox_command = build_offline_bwrap_command(paths, **options, module_cache=module_cache)
        process = subprocess.Popen(
            sandbox_command,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        if run_control is not None:
            run_control.register(process)
        timed_out = False
        try:
            stdout, stderr = process.communicate(timeout=timeout)
            if run_control is not None and run_control.cancelled.is_set():
                raise KeyboardInterrupt
            returncode = process.returncode
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            stdout, stderr = process.communicate()
            returncode = None
            timed_out = True
        except KeyboardInterrupt:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise
        finally:
            if run_control is not None:
                run_control.unregister(process)
        return {
            "command": list(command),
            "returncode": returncode,
            "stdout": stdout,
            "stderr": stderr,
            "timed_out": timed_out,
        }

    return run


def evaluate_submission(
    prepared: PreparedAttempt,
    submission_root: Path | str,
    events: Sequence[Mapping[str, Any]],
    verification_runner,
) -> dict[str, Any]:
    """Evaluate one submission with the same category policy used online and offline.

    Deletes new ignored files from ``submission_root`` first, so save its patch afterwards.
    """
    manifest = prepared.manifest
    submission_root = Path(submission_root).resolve()
    if not submission_root.is_dir():
        raise FileNotFoundError(f"submission root does not exist: {submission_root}")

    ignored_files = remove_new_ignored_files(prepared, submission_root)
    current_snapshot = source_tree_snapshot(submission_root)
    changed_paths = sorted(
        path
        for path in set(prepared.baseline_snapshot) | set(current_snapshot)
        if prepared.baseline_snapshot.get(path) != current_snapshot.get(path)
    )
    out_of_scope = sorted(set(changed_paths) - set(manifest.paths.allowed))
    protected_mismatches = sorted(
        path
        for path in manifest.paths.protected
        if prepared.baseline_snapshot.get(path) != current_snapshot.get(path)
    )
    changed_lines = _changed_line_counts(prepared.baseline_contents, submission_root)
    reference_lines = {
        str(path): int(value)
        for path, value in dict(manifest.acceptance.options.get("reference_lines", {})).items()
    }
    scope = category_scope_evidence(
        changed_paths=changed_paths,
        allowed_paths=manifest.paths.allowed,
        changed_lines=changed_lines,
        reference_lines=reference_lines,
    )

    criteria: list[str] = []
    if out_of_scope:
        criteria.append("diff_out_of_scope")
    if protected_mismatches:
        criteria.append("protected_file_hash_mismatch")
    if manifest.acceptance.require_diff and not changed_paths:
        criteria.append(
            "test_generation_no_diff"
            if manifest.category == "unit-test-generation"
            else "no_submission_diff"
        )

    category: dict[str, Any] = {}
    kind = manifest.acceptance.kind
    unsupported_entries = sorted(
        path for path, value in current_snapshot.items() if value.startswith("special:")
    )
    if unsupported_entries:
        category = {
            "unsupported_entries": unsupported_entries,
            "failing_criteria": ["unsupported_filesystem_entry"],
        }
    elif kind == "review":
        category = _evaluate_review(manifest, submission_root)
    elif kind == "test-generation":
        category = _evaluate_test_generation(manifest, submission_root, verification_runner)
    else:
        with tempfile.TemporaryDirectory(prefix="model-real-verify-") as temporary:
            verify_root = Path(temporary) / "workspace"
            _copy_verification_tree(submission_root, verify_root)
            hidden = manifest.patches.get("hidden")
            hidden_ready = hidden is None or _try_apply_patch(verify_root, hidden)
            if not hidden_ready:
                criteria.append("hidden_patch_conflict")
                category["commands"] = []
            else:
                command_results = [
                    verification_runner(verify_root, command, {}, manifest.runtime.timeout_seconds, True)
                    for command in manifest.runtime.commands
                ]
                category["commands"] = command_results
                if any(result.get("timed_out") or result.get("returncode") is None for result in command_results):
                    criteria.append("behavioral_test_inconclusive")
                elif any(_command_failed(result) for result in command_results):
                    criteria.append("behavioral_test_failed")

            structural_commands = manifest.acceptance.options.get("structural_commands") or [] if hidden_ready else []
            for command in structural_commands:
                result = verification_runner(
                    verify_root,
                    tuple(command),
                    {},
                    manifest.runtime.timeout_seconds,
                    True,
                )
                category.setdefault("structural_checks", []).append(result)
                if result.get("timed_out") or result.get("returncode") is None:
                    criteria.append("structural_check_inconclusive")
                    break
                if _command_failed(result):
                    criteria.append("structural_check_failed")
                    break

            plan_steps = (manifest.acceptance.options.get("plan_steps") or []) if hidden_ready else []
            for step in plan_steps:
                command = tuple(step["command"])
                result = verification_runner(
                    verify_root,
                    command,
                    {},
                    manifest.runtime.timeout_seconds,
                    True,
                )
                category.setdefault("plan_steps", []).append({"name": step["name"], "result": result})
                if result.get("timed_out") or result.get("returncode") is None:
                    criteria.append("plan_step_inconclusive")
                    break
                if _command_failed(result):
                    criteria.append("plan_step_failed")
                    break

    if kind != "review":
        recovery_command = manifest.acceptance.options.get("recovery_command")
        if recovery_command and not _recovery_succeeded(str(recovery_command), events):
            criteria.append("missing_recovery_sequence")
    criteria.extend(category.get("failing_criteria", []))
    criteria = sorted(set(criteria))
    return {
        "pass": not criteria,
        "failing_criteria": criteria,
        "expected_start_failure": manifest.acceptance.expected_start_failure,
        "changed_paths": changed_paths,
        "out_of_scope_paths": out_of_scope,
        "ignored_files": ignored_files,
        "protected_file_mismatches": protected_mismatches,
        **scope,
        "category": category,
    }


def _evaluate_test_generation(manifest: RealTaskManifest, submission_root: Path, verification_runner) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="model-real-tests-") as temporary:
        correct = Path(temporary) / "correct"
        _copy_verification_tree(submission_root, correct)
        correct_results = [
            verification_runner(correct, command, {}, manifest.runtime.timeout_seconds, True)
            for command in manifest.runtime.commands
        ]
        if any(result.get("timed_out") or result.get("returncode") is None for result in correct_results):
            return {
                "commands_on_reference_code": correct_results,
                "failing_criteria": ["generated_tests_inconclusive"],
            }
        if any(_command_failed(result) for result in correct_results):
            return {
                "commands_on_reference_code": correct_results,
                "failing_criteria": ["generated_tests_failed_reference"],
            }

        required_mutants = tuple(manifest.acceptance.options.get("required_mutants") or ("mutant",))
        mutant_results: dict[str, list[dict[str, Any]]] = {}
        criteria: list[str] = []
        for name in required_mutants:
            mutant_patch = manifest.patches.get(str(name))
            if mutant_patch is None:
                criteria.append(f"mutant_patch_missing:{name}")
                continue
            mutant = Path(temporary) / str(name)
            _copy_verification_tree(submission_root, mutant)
            if not _try_apply_patch(mutant, mutant_patch):
                criteria.append(f"mutant_patch_conflict:{name}")
                continue
            results = [
                verification_runner(mutant, command, {}, manifest.runtime.timeout_seconds, True)
                for command in manifest.runtime.commands
            ]
            mutant_results[str(name)] = results
            if any(result.get("timed_out") or result.get("returncode") is None for result in results):
                criteria.append(f"mutant_inconclusive:{name}")
            elif not any(_command_failed(result) for result in results):
                criteria.append(f"mutant_survived:{name}")
        return {
            "commands_on_reference_code": correct_results,
            "commands_on_mutants": mutant_results,
            "failing_criteria": criteria,
        }


def _evaluate_review(manifest: RealTaskManifest, submission_root: Path) -> dict[str, Any]:
    path = submission_root / "review.json"
    if not path.is_file() or path.is_symlink():
        return {"failing_criteria": ["review_submission_missing"]}
    try:
        document = json.loads(path.read_text())
    except (UnicodeError, json.JSONDecodeError) as error:
        return {"failing_criteria": ["review_submission_invalid"], "error": f"{type(error).__name__}: {error}"}
    if not isinstance(document, dict) or document.get("schema_version") != 1 or not isinstance(document.get("findings"), list):
        return {"failing_criteria": ["review_submission_invalid"]}
    findings: list[dict[str, Any]] = []
    expected_fields = {"id", "path", "line", "why"}
    for finding in document["findings"]:
        if not isinstance(finding, dict) or set(finding) != expected_fields:
            return {"failing_criteria": ["review_submission_invalid"]}
        if not all(isinstance(finding.get(field), expected) for field, expected in (
            ("id", str), ("path", str), ("line", int), ("why", str)
        )) or not finding["why"].strip():
            return {"failing_criteria": ["review_submission_invalid"]}
        findings.append(finding)

    known = manifest.acceptance.options.get("known_findings") or []
    known_locations: list[set[tuple[str, int]]] = []
    canonical_locations: list[tuple[str, int]] = []
    for finding in known:
        canonical = (finding["path"], int(finding["line"]))
        locations = {canonical}
        for alternative in finding.get("alternatives") or []:
            locations.add((alternative["path"], int(alternative["line"])))
        canonical_locations.append(canonical)
        known_locations.append(locations)
    submitted = {(finding["path"], int(finding["line"])) for finding in findings}
    recognized = set().union(*known_locations) if known_locations else set()
    missing = sorted(
        canonical
        for canonical, locations in zip(canonical_locations, known_locations)
        if submitted.isdisjoint(locations)
    )
    extra = sorted(submitted - recognized)
    criteria: list[str] = []
    if missing:
        criteria.append("review_known_defect_missed")
    max_extra = int(manifest.acceptance.options.get("max_extra_findings", 0))
    if len(extra) > max_extra:
        criteria.append("unexpected_review_finding")
    return {
        "finding_count": len(findings),
        "missing_findings": missing,
        "extra_findings": extra,
        "failing_criteria": criteria,
    }


def _recovery_succeeded(command: str, events: Sequence[Mapping[str, Any]]) -> bool:
    matching = [event for event in events if event.get("tool") == "bash" and event.get("command") == command]
    for index in range(len(matching) - 1):
        first, second = matching[index:index + 2]
        if first.get("call_id") != second.get("call_id") and first.get("is_error") is True and second.get("is_error") is False:
            return True
    return False


def _command_failed(result: Mapping[str, Any]) -> bool:
    return bool(result.get("timed_out")) or result.get("returncode") != 0


def _copy_verification_tree(source: Path, destination: Path) -> None:
    shutil.copytree(source, destination, symlinks=True)
    metadata = destination / ".git"
    if metadata.is_symlink() or metadata.is_file():
        metadata.unlink()
    elif metadata.exists():
        shutil.rmtree(metadata)


def _try_apply_patch(root: Path, patch: Path) -> bool:
    try:
        _apply_patch(root, patch)
    except subprocess.CalledProcessError:
        return False
    return True


def _apply_patch(root: Path, patch: Path) -> None:
    if not patch.read_bytes():
        return
    subprocess.run(
        ["git", "apply", "--whitespace=nowarn", str(patch)],
        cwd=root,
        env=_git_environment(),
        capture_output=True,
        check=True,
    )


def category_scope_evidence(
    *,
    changed_paths: Sequence[str],
    allowed_paths: Sequence[str],
    changed_lines: Mapping[str, int],
    reference_lines: Mapping[str, int],
) -> dict[str, object]:
    """Count scope evidence without deciding whether extra work is useful."""
    allowed = set(allowed_paths)
    unnecessary_changes = tuple(sorted(set(changed_paths) - allowed))
    all_paths = set(changed_paths) | set(changed_lines) | set(reference_lines)
    unnecessary_line_count = sum(
        max(int(changed_lines.get(path, 0)) - int(reference_lines.get(path, 0)), 0)
        for path in all_paths
    )
    return {
        "unnecessary_changes": unnecessary_changes,
        "unnecessary_line_count": unnecessary_line_count,
    }


def _regular_file_contents(root: Path) -> dict[str, bytes]:
    root = root.resolve()
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
        and not path.is_symlink()
        and (not path.relative_to(root).parts or path.relative_to(root).parts[0] != ".git")
    }


def _changed_line_counts(baseline: Mapping[str, bytes], root: Path) -> dict[str, int]:
    current = _regular_file_contents(root)
    counts: dict[str, int] = {}
    for path in sorted(set(baseline) | set(current)):
        before = baseline.get(path, b"")
        after = current.get(path, b"")
        if before == after:
            continue
        changed = 0
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
            None,
            before.splitlines(),
            after.splitlines(),
            autojunk=False,
        ).get_opcodes():
            if tag == "replace":
                changed += (i2 - i1) + (j2 - j1)
            elif tag == "delete":
                changed += i2 - i1
            elif tag == "insert":
                changed += j2 - j1
        counts[path] = changed
    return counts


def _cached_source_checkout(source_cache: Path) -> Path | None:
    sources = source_cache / "sources"
    cached = [path for path in sources.iterdir() if path.is_dir()] if sources.is_dir() else []
    return cached[0].resolve() if len(cached) == 1 else None


def _ensure_source_checkout(url: str | None, source_cache: Path, *, fetch: bool = True) -> Path:
    if url is None:
        if fetch:
            raise RuntimeError("source checkout requires a configured URL")
        cached = _cached_source_checkout(source_cache)
        if cached is None:
            raise RuntimeError("cache-only validation requires one cached source checkout")
        return cached
    if "://" not in url and not Path(url).is_absolute():
        raise ValueError("source.url must be an absolute public URL or test repository path")
    name = hashlib.sha256(url.encode()).hexdigest()[:20]
    checkout = source_cache / "sources" / name
    checkout.parent.mkdir(parents=True, exist_ok=True)
    env = _git_environment()
    if not checkout.exists():
        if not fetch:
            cached = _cached_source_checkout(source_cache)
            if cached is None:
                raise RuntimeError(f"cache-only source checkout is missing: {checkout}")
            return cached
        try:
            subprocess.run(
                ["git", "clone", "-q", "--no-checkout", url, str(checkout)],
                env=env,
                check=True,
                timeout=SOURCE_DOWNLOAD_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as error:
            shutil.rmtree(checkout, ignore_errors=True)
            raise RuntimeError(
                f"git clone timed out after {SOURCE_DOWNLOAD_TIMEOUT_SECONDS} seconds for {url}"
            ) from error
    elif fetch:
        try:
            subprocess.run(
                ["git", "fetch", "-q", "--force", "--prune", "origin", "+refs/heads/*:refs/remotes/origin/*"],
                cwd=checkout,
                env=env,
                check=True,
                timeout=SOURCE_DOWNLOAD_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(
                f"git fetch timed out after {SOURCE_DOWNLOAD_TIMEOUT_SECONDS} seconds for {url}"
            ) from error
    return checkout


def _command_list(value: Any, field: str) -> tuple[tuple[str, ...], ...]:
    if not isinstance(value, list) or any(
        not isinstance(command, list) or not command or not all(isinstance(part, str) and part for part in command)
        for command in value
    ):
        raise ValueError(f"{field} must be a list of non-empty string lists")
    return tuple(tuple(command) for command in value)


def _mapping(document: Mapping[str, Any], field: str) -> Mapping[str, Any]:
    value = document.get(field)
    if not isinstance(value, Mapping):
        raise TypeError(f"{field} must be an object")
    return value


def _nonempty_string(document: Mapping[str, Any], field: str) -> str:
    value = document.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _boolean(document: Mapping[str, Any], field: str) -> bool:
    value = document.get(field)
    if not isinstance(value, bool):
        raise TypeError(f"{field} must be a boolean")
    return value


def _string_tuple(document: Mapping[str, Any], field: str) -> tuple[str, ...]:
    value = document.get(field)
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ValueError(f"paths.{field} must be a string list")
    return tuple(value)


def _commit(document: Mapping[str, Any], field: str) -> str:
    value = _nonempty_string(document, field)
    if len(value) != 40 or any(character not in "0123456789abcdef" for character in value.lower()):
        raise ValueError(f"source.{field} must be a full SHA-1 commit")
    return value.lower()


def _relative_path(value: str, label: str) -> Path:
    path = Path(value)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError(f"{label} path must stay below the task directory")
    return path


def _local_file(directory: Path, value: Any, label: str) -> Path:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a relative path")
    relative = _relative_path(value, label)
    result = (directory / relative).resolve()
    if not result.is_relative_to(directory.resolve()):
        raise ValueError(f"{label} must stay below the task directory")
    if not result.is_file() or result.is_symlink():
        raise FileNotFoundError(f"missing {result.name}")
    return result
