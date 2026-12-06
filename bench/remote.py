"""Validated public plans for remote-endpoint benchmark runs."""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from dataclasses import dataclass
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
    _keys(value, "runtime", ("engine", "build", "revision", "sha256", "source"))
    if value["engine"] not in {"llama.cpp", "mlx-lm"}:
        raise RemotePlanError("runtime.engine must be llama.cpp or mlx-lm")
    _text(value["build"], "runtime.build")
    revision = _text(value["revision"], "runtime.revision")
    if not _HEX_40.fullmatch(revision):
        raise RemotePlanError("runtime.revision must be a full immutable commit")
    checksum = _text(value["sha256"], "runtime.sha256")
    if not _HEX_64.fullmatch(checksum):
        raise RemotePlanError("runtime.sha256 must be 64 lowercase hex characters")
    if value["source"] not in {"prebuilt", "source"}:
        raise RemotePlanError("runtime.source must be prebuilt or source")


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
    _keys(args, "server.args", (
        "parallel", "ctx_size", "batch_size", "ubatch_size", "cache_type_k",
        "cache_type_v", "gpu_layers", "cpu_moe", "flash_attention", "mtp",
    ))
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
    rows = document["fit"]
    if not isinstance(rows, list) or len(rows) != len(_REQUIRED_FIT_ROWS):
        raise RemotePlanError("fit must contain exactly the four fixed capacity rows")
    observed = []
    for index, item in enumerate(rows):
        row = _mapping(item, f"fit[{index}]")
        _keys(row, f"fit[{index}]", ("id", "slots", "context_tokens"))
        observed.append((
            _text(row["id"], f"fit[{index}].id"),
            _integer(row["slots"], f"fit[{index}].slots"),
            _integer(row["context_tokens"], f"fit[{index}].context_tokens"),
        ))
    if tuple(observed) != _REQUIRED_FIT_ROWS:
        raise RemotePlanError("fit rows must be 1x64k, 2x64k, 4x32k and 4x64k in order")


def _validate_speed(document: dict[str, Any]) -> None:
    value = _mapping(document["speed"], "speed")
    _keys(value, "speed", (
        "prompt_token_targets", "repetitions", "max_tokens", "batch_streams",
        "interference_prompt_tokens", "interference_repetitions",
    ))
    _integer_list(value["prompt_token_targets"], "speed.prompt_token_targets", expected=(5000, 20000, 32000))
    _integer_list(value["batch_streams"], "speed.batch_streams", expected=(1, 2, 4))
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


def build_ssh_argv(host_ref: str, remote_argv: Sequence[str]) -> tuple[list[str], str]:
    """Build SSH argv without ever embedding a host ref in a remote shell command."""
    if not isinstance(host_ref, str) or not _HOST_REF.fullmatch(host_ref) or host_ref.startswith("-"):
        raise RemotePlanError("host ref must be a single opaque SSH alias")
    if not remote_argv or any(not isinstance(item, str) or not item for item in remote_argv):
        raise RemotePlanError("remote command must contain nonempty string argv")
    command = shlex.join(tuple(remote_argv))
    argv = [
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
        "-o", "ExitOnForwardFailure=yes", host_ref, command,
    ]
    return argv, command


def portable_host_ref(_host_ref: str) -> str:
    """Return the only host representation allowed in public records."""
    return "opaque-ssh-host"
