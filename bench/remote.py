"""Validated public plans for remote-endpoint benchmark runs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shlex
import socket
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from evals.run_suite import FROZEN_CONCURRENCY_FIXTURES


class RemotePlanError(ValueError):
    """A remote run plan is unsafe, incomplete or inconsistent."""


@dataclass(frozen=True)
class RemotePlan:
    """Validated immutable inputs shared by remote lifecycle commands."""

    document: dict[str, Any]
    plan_sha256: str
    run_id: str


@dataclass
class RemoteRun:
    """Private run state; never included in public result records verbatim."""

    plan: RemotePlan
    run_dir: Path
    key_path: Path
    host_ref: str
    remote_root: str

    @property
    def state_path(self) -> Path:
        return self.run_dir / "state.json"

    def load_state(self) -> dict[str, Any]:
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        if state.get("schema_version") != 1:
            raise RuntimeError("remote run state schema mismatch")
        return state

    def save_state(self, state: dict[str, Any]) -> None:
        temporary = self.state_path.with_suffix(".json.tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(descriptor, (json.dumps(state, indent=2, sort_keys=True, allow_nan=False) + "\n").encode())
        finally:
            os.close(descriptor)
        temporary.replace(self.state_path)

    def set_generation(self, fingerprint: Mapping[str, Any]) -> None:
        state = self.load_state()
        previous = state.get("endpoint_generation")
        if previous is not None and previous != fingerprint and state.get("completed_steps"):
            raise RuntimeError("endpoint generation changed; completed steps cannot resume across it")
        state["endpoint_generation"] = fingerprint
        self.save_state(state)

    def mark_step(self, name: str) -> None:
        state = self.load_state()
        steps = state.setdefault("completed_steps", [])
        if name not in steps:
            steps.append(name)
        state["updated_at"] = datetime.now(timezone.utc).isoformat()
        self.save_state(state)

    def select_local_port(self, requested: int | None) -> int:
        """Pin the forwarded port so suite resume keeps the same base URL."""
        state = self.load_state()
        previous = state.get("local_port")
        if requested is not None and previous is not None and requested != previous:
            raise RuntimeError("run already uses a different local port; resume requires the same base URL")
        if requested is not None:
            selected = requested
        elif previous is not None:
            selected = previous
        else:
            selected = choose_local_port()
        state["local_port"] = selected
        self.save_state(state)
        return selected

    def teardown_complete(self) -> bool:
        teardown = self.load_state().get("teardown") or {}
        return all((teardown.get(item) or {}).get("confirmed") for item in ("instance", "volumes", "keys"))


_HEX_40 = re.compile(r"^[0-9a-f]{40}$")
_HEX_64 = re.compile(r"^[0-9a-f]{64}$")
_PORTABLE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
_HOST_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_TOP_LEVEL_KEYS = frozenset({
    "schema_version", "id", "machine", "runtime", "model", "server",
    "fit", "speed", "coding", "teardown",
})
_REQUIRED_FIT_ROWS = (
    ("1x64k", 1, 65536),
    ("2x64k", 2, 65536),
    ("4x32k", 4, 32768),
    ("4x64k", 4, 65536),
)
_METAL_RESIDENCY_FIT_ROWS = (
    ("1x32k", 1, 32768),
    ("1x64k", 1, 65536),
    ("2x32k", 2, 32768),
    ("2x64k", 2, 65536),
)
_OMLX_C1_FIT_ROWS = (
    ("1x32k", 1, 32768),
    ("1x64k", 1, 65536),
)


def _mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RemotePlanError(f"{label} must be an object")
    return value


def _keys(value: Mapping[str, Any], label: str, required: Sequence[str], optional: Sequence[str] = ()) -> None:
    unknown = sorted(set(value) - set(required) - set(optional))
    if unknown:
        raise RemotePlanError(f"unknown field: {label}.{unknown[0]}")
    missing = sorted(set(required) - set(value))
    if missing:
        raise RemotePlanError(f"missing field: {label}.{missing[0]}")


def _text(value: Any, label: str, *, maximum: int = 256) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise RemotePlanError(f"{label} must be a nonempty printable string")
    return value


def _integer(value: Any, label: str, *, minimum: int = 1, maximum: int | None = None) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise RemotePlanError(f"{label} must be an integer >= {minimum}")
    if maximum is not None and value > maximum:
        raise RemotePlanError(f"{label} must be <= {maximum}")
    return value


def _boolean(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise RemotePlanError(f"{label} must be a boolean")
    return value


def _integer_list(value: Any, label: str, *, expected: Sequence[int] | None = None) -> list[int]:
    if not isinstance(value, list) or not value or any(not isinstance(item, int) or isinstance(item, bool) for item in value):
        raise RemotePlanError(f"{label} must be a nonempty integer list")
    result = list(value)
    if expected is not None and result != list(expected):
        raise RemotePlanError(f"{label} must equal {list(expected)}")
    if len(result) != len(set(result)) or any(item < 1 for item in result):
        raise RemotePlanError(f"{label} must contain unique positive integers")
    return result


def _validate_machine(document: dict[str, Any]) -> None:
    value = _mapping(document["machine"], "machine")
    _keys(value, "machine", ("id", "class", "backend"))
    identifier = _text(value["id"], "machine.id", maximum=64)
    if not _PORTABLE_ID.fullmatch(identifier):
        raise RemotePlanError("machine.id must be a portable lowercase identifier")
    _text(value["class"], "machine.class")
    backend = value["backend"]
    if backend not in {"cuda", "rocm", "vulkan", "metal", "mlx"}:
        raise RemotePlanError("machine.backend must be cuda, rocm, vulkan, metal or mlx")


def _validate_runtime(document: dict[str, Any]) -> None:
    value = _mapping(document["runtime"], "runtime")
    _keys(value, "runtime", ("engine", "build", "revision", "sha256", "source"), ("adapter", "executable_sha256"))
    if value["engine"] not in {"llama.cpp", "mlx-lm", "omlx"}:
        raise RemotePlanError("runtime.engine must be llama.cpp, mlx-lm or omlx")
    adapter = value.get("adapter")
    if adapter is not None and adapter not in {"llama-v1", "omlx-v1"}:
        raise RemotePlanError("runtime.adapter is unsupported")
    if value["engine"] == "omlx" and adapter != "omlx-v1":
        raise RemotePlanError("oMLX runtime.adapter is required and must be omlx-v1")
    if value["engine"] != "omlx" and adapter == "omlx-v1":
        raise RemotePlanError("omlx-v1 cannot be selected for a non-oMLX runtime")
    _text(value["build"], "runtime.build")
    revision = _text(value["revision"], "runtime.revision")
    if not _HEX_40.fullmatch(revision):
        raise RemotePlanError("runtime.revision must be a full immutable commit")
    checksum = _text(value["sha256"], "runtime.sha256")
    if not _HEX_64.fullmatch(checksum):
        raise RemotePlanError("runtime.sha256 must be 64 lowercase hex characters")
    if value["source"] not in {"prebuilt", "source"}:
        raise RemotePlanError("runtime.source must be prebuilt or source")
    executable = value.get("executable_sha256")
    if executable is not None and not _HEX_64.fullmatch(_text(executable, "runtime.executable_sha256")):
        raise RemotePlanError("runtime.executable_sha256 must be 64 lowercase hex characters")


def _validate_model(document: dict[str, Any]) -> None:
    value = _mapping(document["model"], "model")
    _keys(value, "model", ("repository", "revision", "files"))
    repository = _text(value["repository"], "model.repository")
    if repository.startswith("/") or ".." in Path(repository).parts:
        raise RemotePlanError("model.repository must be a public repository name")
    revision = _text(value["revision"], "model.revision")
    if not _HEX_40.fullmatch(revision):
        raise RemotePlanError("model.revision must be a full immutable revision")
    files = value["files"]
    if not isinstance(files, list) or not files:
        raise RemotePlanError("model.files must be a nonempty list")
    paths: set[str] = set()
    total = 0
    for index, item in enumerate(files):
        file_record = _mapping(item, f"model.files[{index}]")
        _keys(file_record, f"model.files[{index}]", ("path", "sha256", "size_bytes"))
        relative = _text(file_record["path"], f"model.files[{index}].path", maximum=500)
        filename = Path(relative)
        if filename.is_absolute() or ".." in filename.parts or not filename.parts or relative in paths:
            raise RemotePlanError(f"model.files[{index}].path must be a unique public relative path")
        paths.add(relative)
        checksum = _text(file_record["sha256"], f"model.files[{index}].sha256")
        if not _HEX_64.fullmatch(checksum):
            raise RemotePlanError(f"model.files[{index}].sha256 must be 64 lowercase hex characters")
        size = _integer(file_record["size_bytes"], f"model.files[{index}].size_bytes")
        total += size
    if total > 20 * 1024 ** 3 and document["machine"]["backend"] == "mlx":
        raise RemotePlanError("MLX model files must be no larger than 20 GiB")


def _validate_server(document: dict[str, Any]) -> None:
    value = _mapping(document["server"], "server")
    _keys(value, "server", ("port", "model_alias", "args"))
    _integer(value["port"], "server.port", minimum=1024, maximum=65535)
    _text(value["model_alias"], "server.model_alias")
    args = _mapping(value["args"], "server.args")
    engine = document.get("runtime", {}).get("engine")
    if engine == "omlx":
        _keys(args, "server.args", ("parallel", "ctx_size", "max_concurrent_requests"))
        if args["parallel"] != 1 or args["max_concurrent_requests"] != 1:
            raise RemotePlanError("oMLX C1 requires parallel and max_concurrent_requests to equal 1")
        _integer(args["ctx_size"], "server.args.ctx_size")
        return
    _keys(args, "server.args", (
        "parallel", "ctx_size", "batch_size", "ubatch_size", "cache_type_k",
        "cache_type_v", "gpu_layers", "cpu_moe", "flash_attention", "mtp",
    ), optional=(
        ("chat_template_kwargs",)
        if engine == "llama.cpp" and document.get("machine", {}).get("backend") != "mlx"
        else ()
    ))
    if "chat_template_kwargs" in args:
        kwargs = args["chat_template_kwargs"]
        if not isinstance(kwargs, dict) or any(
            not isinstance(key, str)
            or not isinstance(item, (str, int, float, bool))
            for key, item in kwargs.items()
        ):
            raise RemotePlanError("server.args.chat_template_kwargs must be a flat object")
        if "enable_thinking" in kwargs and not isinstance(kwargs["enable_thinking"], bool):
            raise RemotePlanError("server.args.chat_template_kwargs.enable_thinking must be true or false")
    for key in ("parallel", "ctx_size", "batch_size", "ubatch_size", "gpu_layers"):
        _integer(args[key], f"server.args.{key}")
    _integer(args["cpu_moe"], "server.args.cpu_moe", minimum=0)
    _integer(args["mtp"], "server.args.mtp", minimum=0)
    if args["cache_type_k"] not in {"f16", "q8_0", "q4_0"}:
        raise RemotePlanError("server.args.cache_type_k is unsupported")
    if args["cache_type_v"] not in {"f16", "q8_0", "q4_0"}:
        raise RemotePlanError("server.args.cache_type_v is unsupported")
    _boolean(args["flash_attention"], "server.args.flash_attention")


def _validate_fit(document: dict[str, Any]) -> None:
    expected_matrices = {_REQUIRED_FIT_ROWS}
    if document.get("machine", {}).get("backend") == "metal":
        expected_matrices.add(_METAL_RESIDENCY_FIT_ROWS)
    engine = document.get("runtime", {}).get("engine")
    if engine == "omlx":
        expected_matrices = {_OMLX_C1_FIT_ROWS}
    rows = document["fit"]
    if not isinstance(rows, list) or not rows:
        raise RemotePlanError("fit must contain a supported capacity matrix")
    observed = []
    for index, item in enumerate(rows):
        row = _mapping(item, f"fit[{index}]")
        _keys(row, f"fit[{index}]", ("id", "slots", "context_tokens"))
        observed.append((
            _text(row["id"], f"fit[{index}].id"),
            _integer(row["slots"], f"fit[{index}].slots"),
            _integer(row["context_tokens"], f"fit[{index}].context_tokens"),
        ))
    if tuple(observed) not in expected_matrices:
        orders = " or ".join(", ".join(row[0] for row in matrix) for matrix in sorted(expected_matrices))
        raise RemotePlanError(f"fit rows must be {orders} in order")


def _validate_speed(document: dict[str, Any]) -> None:
    value = _mapping(document["speed"], "speed")
    _keys(value, "speed", (
        "prompt_token_targets", "repetitions", "max_tokens", "batch_streams",
        "interference_prompt_tokens", "interference_repetitions",
    ))
    _integer_list(value["prompt_token_targets"], "speed.prompt_token_targets", expected=(5000, 20000, 32000))
    expected_batch = (1,) if document.get("runtime", {}).get("engine") == "omlx" else (1, 2, 4)
    _integer_list(value["batch_streams"], "speed.batch_streams", expected=expected_batch)
    _integer(value["repetitions"], "speed.repetitions", minimum=3)
    _integer(value["max_tokens"], "speed.max_tokens")
    _integer(value["interference_prompt_tokens"], "speed.interference_prompt_tokens", minimum=20000, maximum=20000)
    _integer(value["interference_repetitions"], "speed.interference_repetitions", minimum=3)


def _validate_coding(document: dict[str, Any], repo_root: Path) -> None:
    value = _mapping(document["coding"], "coding")
    _keys(value, "coding", ("fixtures", "attempts", "concurrency", "max_tokens", "timeout_seconds"))
    fixtures = value["fixtures"]
    if not isinstance(fixtures, list) or fixtures != list(FROZEN_CONCURRENCY_FIXTURES):
        raise RemotePlanError("coding.fixtures must be the fixed public Polyglot concurrency set")
    for fixture in fixtures:
        resolved = (repo_root / fixture).resolve()
        public_root = (repo_root / "evals" / "tasks" / "polyglot").resolve()
        if not resolved.is_relative_to(public_root) or not (resolved / "acceptance.json").is_file():
            raise RemotePlanError("coding.fixtures must name existing public Polyglot fixtures")
    _integer(value["attempts"], "coding.attempts", minimum=3, maximum=3)
    if document.get("runtime", {}).get("engine") == "omlx":
        if value["concurrency"] != [1]:
            raise RemotePlanError("oMLX coding.concurrency must be C1 only: [1]")
    else:
        _integer_list(value["concurrency"], "coding.concurrency", expected=(1, 2, 4))
    _integer(value["max_tokens"], "coding.max_tokens", minimum=8192, maximum=8192)
    _integer(value["timeout_seconds"], "coding.timeout_seconds", minimum=900, maximum=900)


def _validate_teardown(document: dict[str, Any]) -> None:
    value = _mapping(document["teardown"], "teardown")
    _keys(value, "teardown", ("required",))
    if value["required"] != ["instance", "volumes", "keys"]:
        raise RemotePlanError("teardown.required must be instance, volumes and keys")


def load_remote_plan(path: str | Path, *, repo_root: str | Path) -> RemotePlan:
    """Load a strict, portable public plan without resolving operator-private inputs."""
    source = Path(path)
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RemotePlanError(f"cannot read remote plan: {type(error).__name__}") from error
    document = _mapping(raw, "plan")
    unknown = sorted(set(document) - _TOP_LEVEL_KEYS)
    if unknown:
        raise RemotePlanError(f"unknown field: {unknown[0]}")
    missing = sorted(_TOP_LEVEL_KEYS - set(document))
    if missing:
        raise RemotePlanError(f"missing field: {missing[0]}")
    if document["schema_version"] != 1:
        raise RemotePlanError("plan.schema_version must be 1")
    run_id = _text(document["id"], "id", maximum=64)
    if not _PORTABLE_ID.fullmatch(run_id):
        raise RemotePlanError("id must be a portable lowercase identifier")
    _validate_machine(document)
    _validate_runtime(document)
    _validate_model(document)
    _validate_server(document)
    _validate_fit(document)
    _validate_speed(document)
    _validate_coding(document, Path(repo_root).resolve())
    _validate_teardown(document)
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return RemotePlan(document=document, plan_sha256=hashlib.sha256(canonical).hexdigest(), run_id=run_id)


def prepare_run(
    plan_path: str | Path,
    *,
    output_root: str | Path,
    host_ref: str,
    remote_root: str,
    repo_root: str | Path,
) -> RemoteRun:
    """Create a private run with a random key and immutable public-plan snapshot."""
    if not isinstance(host_ref, str) or not _HOST_REF.fullmatch(host_ref) or host_ref.startswith("-"):
        raise RemotePlanError("host ref must be a single opaque SSH alias")
    if not isinstance(remote_root, str) or not remote_root.startswith("/") or "\0" in remote_root:
        raise RemotePlanError("remote root must be an absolute private path")
    plan = load_remote_plan(plan_path, repo_root=repo_root)
    root = Path(output_root).resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    run_dir = root / f"{plan.run_id}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"
    run_dir.mkdir(mode=0o700)
    run_dir.chmod(0o700)
    plan_target = run_dir / "plan.json"
    plan_target.write_bytes(Path(plan_path).read_bytes())
    plan_target.chmod(0o600)
    key_path = run_dir / "api-key"
    key = secrets.token_urlsafe(32)
    descriptor = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(descriptor, key.encode())
    finally:
        os.close(descriptor)
    state_path = run_dir / "state.json"
    state = {
        "schema_version": 1,
        "plan_sha256": plan.plan_sha256,
        "plan_id": plan.run_id,
        "host_ref": host_ref,
        "remote_root": remote_root,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "completed_steps": [],
        "endpoint_generation": None,
        "teardown": {
            item: {"confirmed": False}
            for item in ("instance", "volumes", "keys")
        },
        "cost": {"paid_start": None, "paid_stop": None, "notes": []},
    }
    descriptor = os.open(state_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(descriptor, (json.dumps(state, indent=2, sort_keys=True) + "\n").encode())
    finally:
        os.close(descriptor)
    return RemoteRun(plan, run_dir, key_path, host_ref, remote_root)


def load_run(run_dir: str | Path, *, repo_root: str | Path) -> RemoteRun:
    """Load a private run and re-validate its immutable plan hash."""
    directory = Path(run_dir).resolve()
    plan_path = directory / "plan.json"
    key_path = directory / "api-key"
    plan = load_remote_plan(plan_path, repo_root=repo_root)
    state = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    if state.get("plan_sha256") != plan.plan_sha256:
        raise RuntimeError("private run plan hash changed")
    return RemoteRun(plan, directory, key_path, str(state["host_ref"]), str(state["remote_root"]))


def confirm_teardown(run: RemoteRun, item: str, *, receipt: str, at: str) -> None:
    """Record one explicit operator teardown confirmation with private evidence."""
    if item not in {"instance", "volumes", "keys"}:
        raise RemotePlanError("teardown item must be instance, volumes or keys")
    if not isinstance(receipt, str) or not receipt.strip():
        raise RemotePlanError("teardown receipt must name absence or deletion evidence")
    state = run.load_state()
    state["teardown"][item] = {"confirmed": True, "at": at, "receipt": receipt}
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    run.save_state(state)


def build_ssh_argv(host_ref: str, remote_argv: Sequence[str]) -> tuple[list[str], str]:
    """Build SSH argv without ever embedding a host ref in a remote shell command."""
    if not isinstance(host_ref, str) or not _HOST_REF.fullmatch(host_ref) or host_ref.startswith("-"):
        raise RemotePlanError("host ref must be a single opaque SSH alias")
    if not remote_argv or any(not isinstance(item, str) or not item for item in remote_argv):
        raise RemotePlanError("remote command must contain nonempty string argv")
    command = shlex.join(tuple(remote_argv))
    port = os.environ.get("LOCALGAUGE_REMOTE_SSH_PORT")
    identity_file = os.environ.get("LOCALGAUGE_REMOTE_SSH_IDENTITY_FILE")
    if port is not None:
        if not port.isdigit() or not 1 <= int(port) <= 65535:
            raise RemotePlanError("LOCALGAUGE_REMOTE_SSH_PORT must be a valid port")
    argv = [
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
        "-o", "ExitOnForwardFailure=yes",
    ]
    if identity_file is not None:
        argv.extend((
            "-F", "/dev/null",
            "-o", "IdentityAgent=none",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-i", identity_file,
        ))
    if port is not None:
        argv.extend(("-p", port))
    argv.extend((host_ref, command))
    return argv, command


def portable_host_ref(_host_ref: str) -> str:
    """Return the only host representation allowed in public records."""
    return "opaque-ssh-host"


_REMOTE_INSTALL_SOURCE = r'''import os, pathlib, stat, sys
path = pathlib.Path(sys.argv[1])
mode = int(sys.argv[2], 8)
path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
os.chmod(path.parent, 0o700)
data = sys.stdin.buffer.read()
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
try:
    os.write(fd, data)
finally:
    os.close(fd)
os.chmod(path, mode)
'''


def ssh_run(
    host_ref: str,
    remote_argv: Sequence[str],
    *,
    input_bytes: bytes | None = None,
    timeout: int = 120,
    allowed_returncodes: tuple[int, ...] = (0,),
) -> bytes:
    """Run fixed remote argv through SSH; caller input never enters command text."""
    argv, _command = build_ssh_argv(host_ref, remote_argv)
    completed = subprocess.run(argv, input=input_bytes, capture_output=True, timeout=timeout, check=False)
    if completed.returncode not in allowed_returncodes:
        detail = completed.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise RuntimeError(f"remote command failed: {' '.join(detail[-1:]) or 'ssh exited nonzero'}")
    return completed.stdout


def install_remote_file(host_ref: str, remote_path: str, content: bytes, *, mode: int = 0o600) -> None:
    """Install one file over SSH stdin with an exact mode and no shell data."""
    if not remote_path.startswith("/") or ".." in Path(remote_path).parts:
        raise RemotePlanError("remote file path must be absolute and normalized")
    ssh_run(host_ref, ["python3", "-c", _REMOTE_INSTALL_SOURCE, remote_path, oct(mode)[2:]], input_bytes=content)


def stream_remote_script(
    host_ref: str,
    source: bytes,
    arguments: Sequence[str],
    *,
    timeout: int = 120,
    allowed_returncodes: tuple[int, ...] = (0,),
) -> bytes:
    """Execute a self-contained public script over SSH stdin."""
    return ssh_run(
        host_ref,
        ["python3", "-", *arguments],
        input_bytes=source,
        timeout=timeout,
        allowed_returncodes=allowed_returncodes,
    )


def install_remote_run(run: RemoteRun, *, repo_root: Path) -> dict[str, str]:
    """Send only the public plan/scripts and this run's random key."""
    remote = Path(run.remote_root)
    paths = {
        "plan": str(remote / "plan.json"),
        "key": str(remote / "api-key"),
        "serve": str(remote / "serve.py"),
        "serve_mlx": str(remote / "serve_mlx.py"),
        "serve_omlx": str(remote / "serve_omlx.py"),
        "mlx_proxy": str(remote / "mlx_auth_proxy.py"),
        "paging": str(remote / "paging_probe.py"),
        "batched": str(remote / "batched_probe.py"),
        "manifest": str(remote / "manifest-probe.py"),
    }
    install_remote_file(run.host_ref, paths["plan"], (run.run_dir / "plan.json").read_bytes())
    install_remote_file(run.host_ref, paths["key"], run.key_path.read_bytes(), mode=0o600)
    scripts = Path(repo_root) / "scripts"
    install_remote_file(run.host_ref, paths["serve"], (scripts / "remote" / "serve.py").read_bytes(), mode=0o700)
    install_remote_file(run.host_ref, paths["serve_mlx"], (scripts / "remote" / "serve_mlx.py").read_bytes(), mode=0o700)
    install_remote_file(run.host_ref, paths["serve_omlx"], (scripts / "remote" / "serve_omlx.py").read_bytes(), mode=0o700)
    install_remote_file(run.host_ref, paths["mlx_proxy"], (scripts / "remote" / "mlx_auth_proxy.py").read_bytes(), mode=0o700)
    install_remote_file(run.host_ref, paths["paging"], (scripts / "remote" / "paging_probe.py").read_bytes(), mode=0o700)
    install_remote_file(run.host_ref, paths["batched"], (scripts / "remote" / "batched_probe.py").read_bytes(), mode=0o700)
    install_remote_file(run.host_ref, paths["manifest"], (scripts / "probe_machine.py").read_bytes(), mode=0o700)
    return paths


def start_remote_server(
    run: RemoteRun,
    *,
    repo_root: Path,
    binary: str,
    model_root: str,
    plan_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Start a run-owned remote server and return only portable receipt facts."""
    paths = install_remote_run(run, repo_root=repo_root)
    if plan_override is not None:
        install_remote_file(
            run.host_ref,
            paths["plan"],
            (json.dumps(plan_override, indent=2, sort_keys=True) + "\n").encode(),
            mode=0o600,
        )
    remote = Path(run.remote_root)
    try:
        if run.plan.document["runtime"]["engine"] == "omlx":
            source = (Path(repo_root) / "scripts" / "remote" / "serve_omlx.py").read_bytes()
            stream_remote_script(
                run.host_ref,
                source,
                [
                    "--plan", paths["plan"],
                    "--python", binary,
                    "--model-root", model_root,
                    "--api-key-file", paths["key"],
                    "--base-path", str(remote / "omlx-data"),
                    "--log", str(remote / "omlx-server.log"),
                    "--pid-file", str(remote / "server.pid"),
                    "--receipt", str(remote / "server-receipt.json"),
                ],
                timeout=60 * 60,
            )
        elif run.plan.document["machine"]["backend"] == "mlx":
            source = (Path(repo_root) / "scripts" / "remote" / "serve_mlx.py").read_bytes()
            stream_remote_script(
                run.host_ref,
                source,
                [
                    "--plan", paths["plan"],
                    "--python", binary,
                    "--proxy-script", paths["mlx_proxy"],
                    "--model-root", model_root,
                    "--api-key-file", paths["key"],
                    "--mlx-log", str(remote / "mlx-server.log"),
                    "--proxy-log", str(remote / "proxy.log"),
                    "--pid-file", str(remote / "server.pid"),
                    "--receipt", str(remote / "server-receipt.json"),
                ],
                timeout=60 * 60,
            )
        else:
            source = (Path(repo_root) / "scripts" / "remote" / "serve.py").read_bytes()
            output = stream_remote_script(
                run.host_ref,
                source,
                [
                    "--plan", paths["plan"],
                    "--binary", binary,
                    "--model-root", model_root,
                    "--api-key-file", paths["key"],
                    "--log", str(remote / "server.log"),
                    "--pid", str(remote / "server.pid"),
                    "--receipt", str(remote / "server-receipt.json"),
                ],
                timeout=60 * 60,
            )
            if not output.startswith(b"server pid "):
                raise RuntimeError("remote server launcher did not report its owned PID")
        receipt = json.loads(ssh_run(run.host_ref, ["cat", str(remote / "server-receipt.json")]).decode("utf-8"))
        local_receipt = run.run_dir / "server-receipt.json"
        local_receipt.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
        local_receipt.chmod(0o600)
        return receipt
    except BaseException:
        try:
            stop_remote_server(run)
        except Exception:
            pass
        raise


def stop_remote_server(run: RemoteRun) -> None:
    """Terminate only the server PID owned and recorded by this run."""
    pid_path = str(Path(run.remote_root) / "server.pid")
    source = r'''import os, pathlib, signal, sys, time
path = pathlib.Path(sys.argv[1])
text = path.read_text().strip()
try:
    records = __import__('json').loads(text)
    pids = [int(item['pid']) for item in records]
except (ValueError, TypeError, __import__('json').JSONDecodeError):
    pids = [int(text)]
for pid in pids:
    try: os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError: pass
for _ in range(50):
    live = []
    for pid in pids:
        try: os.kill(pid, 0); live.append(pid)
        except ProcessLookupError: pass
    if not live: raise SystemExit(0)
    time.sleep(.1)
for pid in live:
    try: os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError: pass
'''
    ssh_run(run.host_ref, ["python3", "-c", source, pid_path], timeout=30)


def run_remote_batched_step(
    run: RemoteRun,
    *,
    repo_root: Path,
    server_binary: str,
    model_root: str,
) -> dict[str, Any]:
    """Run fixed 512/8192 prompt rows at npl 1/2/4 without the HTTP server."""
    paths = install_remote_run(run, repo_root=repo_root)
    batched_binary = str(Path(server_binary).with_name("llama-batched-bench"))
    remote_output = str(Path(run.remote_root) / "batched.jsonl")
    source = (Path(repo_root) / "scripts" / "remote" / "batched_probe.py").read_bytes()
    output = stream_remote_script(
        run.host_ref,
        source,
        [
            "--plan", paths["plan"],
            "--binary", batched_binary,
            "--model-root", model_root,
            "--paging-script", paths["paging"],
            "--output", remote_output,
        ],
        timeout=4 * 60 * 60,
    )
    document = json.loads(output.decode("utf-8"))
    local_summary = run.run_dir / "batched.json"
    local_summary.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")
    local_summary.chmod(0o600)
    raw = ssh_run(run.host_ref, ["cat", remote_output], timeout=120)
    local_raw = run.run_dir / "batched.jsonl"
    local_raw.write_bytes(raw)
    local_raw.chmod(0o600)
    if any(row.get("returncode") != 0 for row in document.get("rows") or []):
        raise RuntimeError("remote batched benchmark returned a nonzero row")
    run.mark_step("batched")
    return document


def remote_paging_snapshot(run: RemoteRun, *, repo_root: Path, server_started: bool = True) -> dict[str, Any]:
    """Capture host paging plus optional process footprint before/while running."""
    pid = "0"
    if server_started:
        raw_pid = ssh_run(run.host_ref, ["cat", str(Path(run.remote_root) / "server.pid")]).decode().strip()
        try:
            records = json.loads(raw_pid)
            pid = str(next(item["pid"] for item in records if item.get("name") in {"mlx", "omlx"}))
        except (json.JSONDecodeError, StopIteration, TypeError, KeyError):
            pid = raw_pid
    output = stream_remote_script(
        run.host_ref,
        (Path(repo_root) / "scripts" / "remote" / "paging_probe.py").read_bytes(),
        ["--pid", pid],
        timeout=120,
    )
    snapshot = json.loads(output.decode("utf-8"))
    if not isinstance(snapshot, dict):
        raise RuntimeError("remote paging probe returned a non-object")
    return snapshot


def choose_local_port() -> int:
    """Choose an available loopback port; the SSH process performs the final bind."""
    import socket
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])
