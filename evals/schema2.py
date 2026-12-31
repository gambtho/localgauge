"""Canonical helpers for Localgauge schema-2 result records."""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from evals.compare_profile import NAME as COMPARE_PROFILE

REPO_ROOT = Path(__file__).resolve().parents[1]

RECORD_TYPES = frozenset({
    "task_run",
    "suite_summary",
    "speed_probe",
    "fit_probe",
    "hybrid_comparison",
    "delegation_result",
})

LAUNCH_KEYS = (
    "build",
    "alias",
    "n_ctx",
    "slots",
    "kv_type_k",
    "kv_type_v",
    "cpu_moe",
    "gpu_layers",
    "batch",
    "ubatch",
    "flash_attention",
    "draft",
    "mtp",
    "reasoning_budget",
)


def _slug(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-")


def normalize_launch(launch: Mapping[str, Any]) -> dict[str, Any]:
    """Fill missing standard launch keys with null; preserve extra launch facts."""
    normalized = {key: launch.get(key) for key in LAUNCH_KEYS}
    normalized.update({key: value for key, value in launch.items() if key not in normalized})
    return normalized


def sandbox_name(record: Mapping[str, Any]) -> str:
    """Name where a record's tasks ran. Records without the field came from Bubblewrap on Linux."""
    sandbox = record.get("sandbox") or {}
    return f"{sandbox.get('os') or 'linux'}/{sandbox.get('backend') or 'bubblewrap'}"


def build_setup(
    *,
    model: str,
    quant: str | None,
    context: int | None,
    profile: str | None,
    sampling: Mapping[str, Any],
    launch: Mapping[str, Any],
    route: Mapping[str, str] | None = None,
    roles: Mapping[str, Mapping[str, str]] | None = None,
    sandbox: Mapping[str, str] | None = None,
    pi_options: Mapping[str, Any] | None = None,
    pi_version: str | None = None,
) -> dict[str, Any]:
    """Return a deterministic setup identity from all setup-changing facts."""
    identity = {
        "model": model,
        "quant": quant,
        "context": context,
        "launch": normalize_launch(launch),
        "profile": profile,
        "sampling": dict(sampling),
    }
    route_identity = {"route": dict(route)} if route is not None else {}
    role_identity = {"roles": {name: dict(role) for name, role in roles.items()}} if roles is not None else {}
    identity.update(route_identity)
    identity.update(role_identity)
    # Another sandbox is another setup, so its results never pool. Bubblewrap on Linux keeps its old ids.
    sandbox_identity = {"sandbox": dict(sandbox)} if sandbox_name({"sandbox": sandbox}) != sandbox_name({}) else {}
    identity.update(sandbox_identity)
    # So are each Pi option and Pi version.
    pi_identity = {**({"pi_options": dict(pi_options)} if pi_options else {}),
                   **({"pi_version": pi_version} if pi_version else {})}
    identity.update(pi_identity)
    encoded = json.dumps(
        identity,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode()
    model_parts = [part for part in model.split("/") if part]
    model_name = model_parts[-1] if model_parts else model
    suffix = model_name.split(":", 1)[1] if ":" in model_name else ""
    if suffix:
        model_name = model_name.split(":", 1)[0]
    model_name = model_name.removesuffix("-GGUF")
    readable = "-".join(filter(None, (
        model_name.removesuffix(":" + suffix) if suffix else model_name,
        suffix,
        str(context) if context is not None else None,
        profile,
    )))
    return {
        "id": hashlib.sha256(encoded).hexdigest(),
        "slug": _slug(readable),
        "model": model,
        "quant": quant,
        "context": context,
        "profile": profile,
        "sampling": dict(sampling),
        **route_identity,
        **role_identity,
        **sandbox_identity,
        **pi_identity,
    }


def run_id_from_path(path: str | Path) -> str:
    """Derive the stable run id from the complete JSON filename stem."""
    filename = Path(path).name
    if not filename.endswith(".json"):
        raise ValueError("schema-2 run id requires a JSON filename")
    return filename[:-5]


def attempt_id(run_id: str, number: int) -> str:
    """Build a stable attempt id inside one run."""
    if number < 1:
        raise ValueError("attempt number must be positive")
    return f"{run_id}/{number}"


def _command_options(command: str | None) -> dict[str, list[str] | None]:
    if not command:
        return {}
    words = shlex.split(command)
    options: dict[str, list[str] | None] = {}
    index = 0
    while index < len(words):
        word = words[index]
        if not word.startswith("--"):
            index += 1
            continue
        name, separator, inline = word.partition("=")
        values: list[str] = []
        if separator:
            values.append(inline)
            index += 1
        else:
            index += 1
            while index < len(words) and not words[index].startswith("--"):
                values.append(words[index])
                index += 1
        options[name] = values or None
    return options


def _option_int(options: Mapping[str, list[str] | None], *names: str) -> int | None:
    for name in names:
        values = options.get(name)
        if values:
            try:
                return int(values[0])
            except ValueError:
                return None
    return None


def _option_text(options: Mapping[str, list[str] | None], *names: str) -> str | None:
    for name in names:
        values = options.get(name)
        if values:
            return values[0]
    return None


def _option_bool(options: Mapping[str, list[str] | None], *names: str) -> bool | None:
    for name in names:
        if name not in options:
            continue
        values = options[name]
        if values is None:
            return True
        return values[0].lower() not in {"0", "false", "off", "no", "disabled"}
    return None


def parse_server_launch(
    props: Mapping[str, Any] | None,
    command: str | None = None,
) -> dict[str, Any]:
    """Merge observed endpoint props with explicitly supplied launch flags."""
    observed: dict[str, Any] = dict(props) if props is not None else {}
    options = _command_options(command)
    generation_value = observed.get("default_generation_settings")
    generation: Mapping[str, Any] = generation_value if isinstance(generation_value, Mapping) else {}
    n_ctx = generation.get("n_ctx", observed.get("n_ctx"))
    if not isinstance(n_ctx, int) or isinstance(n_ctx, bool):
        n_ctx = _option_int(options, "--ctx-size", "--n-ctx")
    slots = observed.get("total_slots", observed.get("slots"))
    if not isinstance(slots, int) or isinstance(slots, bool):
        slots = _option_int(options, "--parallel")

    def value_or_props(value: Any, *keys: str) -> Any:
        if value is not None:
            return value
        return next((observed.get(key) for key in keys if observed.get(key) is not None), None)

    launch: dict[str, Any] = {
        "build": observed.get("build_info") or observed.get("build"),
        "alias": observed.get("model_alias") or observed.get("alias"),
        "n_ctx": n_ctx,
        "slots": slots,
        "kv_type_k": _option_text(options, "--cache-type-k") or observed.get("cache_type_k") or observed.get("kv_type_k"),
        "kv_type_v": _option_text(options, "--cache-type-v") or observed.get("cache_type_v") or observed.get("kv_type_v"),
        "cpu_moe": value_or_props(_option_int(options, "--n-cpu-moe"), "n_cpu_moe", "cpu_moe"),
        "gpu_layers": value_or_props(_option_int(options, "--gpu-layers"), "gpu_layers"),
        "batch": value_or_props(_option_int(options, "--batch-size"), "batch_size", "batch"),
        "ubatch": value_or_props(_option_int(options, "--ubatch-size"), "ubatch_size", "ubatch"),
        "flash_attention": value_or_props(_option_bool(options, "--flash-attn"), "flash_attention"),
        "draft": value_or_props(_option_int(options, "--draft-max"), "draft"),
        "mtp": value_or_props(_option_int(options, "--mtp"), "mtp"),
        "reasoning_budget": value_or_props(_option_int(options, "--reasoning-budget"), "reasoning_budget"),
    }
    # Template switches such as enable_thinking change the setup. Record them only when
    # set, so setups launched without the flag keep their existing identity.
    template_kwargs = _option_text(options, "--chat-template-kwargs")
    if template_kwargs:
        try:
            template_kwargs = json.dumps(json.loads(template_kwargs), sort_keys=True, separators=(",", ":"))
        except json.JSONDecodeError:
            pass
        launch["chat_template_kwargs"] = template_kwargs
    # Controlled-hybrid switches: a lazily read Engram/PLE shard and MTP speculative
    # decoding change what the server reads from disk and how fast it decodes.
    # Like the template switch, they join the identity only when set. Shard paths
    # are reduced to file names so no local path enters the record.
    shards = [
        Path(shard).name
        for name in ("--ple", "--shard")
        for joined in (options.get(name) or [])
        for shard in joined.split(",") if shard
    ]
    if shards:
        launch["ple"] = ",".join(shards)
    lazy_mode = _option_text(options, "--lazy-mode")
    if lazy_mode:
        launch["lazy_mode"] = lazy_mode
    spec_type = _option_text(options, "--spec-type")
    if spec_type:
        launch["spec_type"] = spec_type
        draft_max = _option_int(options, "--spec-draft-n-max")
        if draft_max is not None:
            launch["spec_draft_n_max"] = draft_max
    return launch


def failure_category(
    verification: Mapping[str, Any],
    events: Mapping[str, Any],
    metrics: Mapping[str, Any] | None = None,
    max_tokens: int | None = None,
    *,
    tests_required: bool = True,
) -> str | None:
    """Apply the fixed schema-2 precedence to one failed attempt."""
    if verification.get("pass"):
        return None
    criteria = set(verification.get("failing_criteria") or ())
    if criteria.intersection({"protected_test_hash_mismatch", "protected_file_hash_mismatch"}):
        return "edited_tests"
    if "diff_out_of_scope" in criteria:
        return "out_of_scope"
    if events.get("timed_out") or "test_timed_out" in criteria:
        return "timeout"
    reasons = set(events.get("intervention_reasons") or ())
    if criteria.intersection({"ran_out_of_tokens_or_turns"}) or reasons.intersection({
        "missing_agent_settled",
        "ran_out_of_tokens",
        "ran_out_of_tokens_or_turns",
    }):
        return "out_of_tokens"
    for request in (metrics or {}).get("server_requests", []):
        usage = (request.get("payload") or {}).get("usage") or {}
        if max_tokens and usage.get("completion_tokens") == max_tokens:
            return "out_of_tokens"
    if events.get("tool_errors"):
        return "tool_error"
    if "no_implementation_diff" in criteria or (tests_required and not events.get("ran_tests", True)):
        return "no_edit"
    if criteria.intersection({"test_failed", "behavioral_test_failed"}):
        return "wrong_fix"
    if not tests_required and criteria.intersection({
        "missing_required_finding",
        "unexpected_findings",
        "review_findings_mismatch",
    }):
        return "missed_review_finding"
    for request in (metrics or {}).get("server_requests", []):
        status = request.get("response_status", request.get("status"))
        if isinstance(status, int) and 500 <= status < 600 and not events.get("timed_out"):
            return "server_error"
    return None


def _file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def real_task_digest(manifest_path: Path) -> dict[str, str]:
    """Hash a real task's manifest and each file it names: the prompt and every patch."""
    document = json.loads(manifest_path.read_text())
    files = {"task.json": manifest_path}
    prompt = document.get("prompt_file")
    if isinstance(prompt, str):
        files[prompt] = manifest_path.parent / prompt
    patches = document.get("patches")
    if isinstance(patches, dict):
        for path in patches.values():
            if isinstance(path, str):
                files[path] = manifest_path.parent / path
    for relative, path in files.items():
        resolved = path.resolve()
        if not resolved.is_relative_to(manifest_path.parent.resolve()) or not resolved.is_file():
            raise ValueError(f"real task references invalid file: {relative}")
    return {
        relative: hashlib.sha256(path.read_bytes()).hexdigest()
        for relative, path in sorted(files.items())
    }


def real_task_version(manifest_path: Path) -> str | None:
    """Version one real task by its manifest and the files it names, so a changed patch changes it."""
    if manifest_path.is_dir():
        manifest_path /= "task.json"
    if not manifest_path.is_file():
        return None
    try:
        digest = real_task_digest(manifest_path)
    except (OSError, ValueError):
        return None
    return hashlib.sha256(json.dumps(digest, sort_keys=True).encode()).hexdigest()


def _record_type(source: Mapping[str, Any]) -> str:
    if source.get("record_type") in RECORD_TYPES:
        return str(source["record_type"])
    if "provider" in source and ("attempt" in source or "profile" in source):
        return "task_run"
    if "attempt" in source and "task" in source:
        return "task_run"
    if "attempts" in source and "task" in source:
        return "task_run"
    if "benchmark_commit" in source and "tasks" in source:
        return "suite_summary"
    if "frontier_model" in source and "tasks" in source:
        return "hybrid_comparison"
    if "fixed_subset" in source and "models" in source:
        return "hybrid_comparison"
    if "runs" in source and "medians" in source:
        return "speed_probe"
    if "fit_probe" in source or "effective_context" in source or "configuration" in source:
        return "fit_probe"
    if source.get("status") in {"passed", "unverified", "failed", "error"} and "independent_tests" in source:
        return "delegation_result"
    raise ValueError("unrecognised legacy result shape")


def _model_from_source(source: Mapping[str, Any], record_type: str) -> str | None:
    model = source.get("model")
    if isinstance(model, str) and model:
        return model
    models = source.get("models")
    if isinstance(models, dict):
        for key in ("local", "frontier"):
            candidate = models.get(key)
            if isinstance(candidate, str):
                return candidate
    if record_type == "hybrid_comparison":
        candidate = source.get("local_model") or source.get("frontier_model")
        return candidate if isinstance(candidate, str) else None
    if record_type == "suite_summary":
        filename_hint = source.get("_source_filename", "").lower()
        if "q3-k-xl" in filename_hint:
            return "unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL"
        if "iq4-xs" in filename_hint:
            return "unsloth/Inkling-2-Mini-GGUF:UD-IQ4_XS"
        if "caveling" in filename_hint:
            return "caveman-so/caveling-2-mini-GGUF:Q4_K_M"
        if "q4-k-m" in filename_hint:
            return "unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M"
    return None


def _quant(model: str | None, source: Mapping[str, Any]) -> str | None:
    explicit = source.get("model_quant")
    if isinstance(explicit, str):
        return explicit
    if model and ":UD-" in model:
        return model.split(":UD-", 1)[1]
    return None


def _launch_commands(repo_root: Path) -> list[str]:
    notes = repo_root / "machines" / "personal-4060ti" / "README.md"
    if not notes.is_file():
        return []
    chunks = re.findall(r"```bash\n(.*?)\n```", notes.read_text(), flags=re.DOTALL)
    return [re.sub(r"\\\s*\n\s*", " ", chunk).strip() for chunk in chunks]


def _reference_launch(
    source: Mapping[str, Any],
    model: str | None,
    context: int | None,
    *,
    repo_root: Path,
) -> tuple[dict[str, Any], str | None]:
    server = dict(source.get("server") or {})
    supplied = next(
        (
            server.get(key)
            for key in ("command", "best_attempted_command")
            if isinstance(server.get(key), str)
        ),
        None,
    )
    commands = [supplied] if supplied else _launch_commands(repo_root)
    quant = _quant(model, source)
    budget = server.get("reasoning_budget")
    selected: str | None = None
    for command in commands:
        if not supplied and model and model not in command:
            continue
        if quant and quant.lower().replace("_", "-") not in command.lower().replace("_", "-"):
            continue
        if context is not None and str(context) not in command:
            continue
        if budget is not None and f"--reasoning-budget {budget}" not in command:
            continue
        selected = command
        break
    launch = parse_server_launch(server, selected)
    if selected and launch["build"] is None:
        machine_path = repo_root / "machines" / "personal-4060ti.json"
        if machine_path.is_file():
            launch["build"] = json.loads(machine_path.read_text()).get("llama_cpp_build")
    if launch["alias"] is None:
        restored = server.get("lane8_final_restore") or {}
        props = restored.get("props") if isinstance(restored, Mapping) else None
        if isinstance(props, Mapping):
            launch["alias"] = props.get("model_alias")
    return launch, selected


def _task_set(source: Mapping[str, Any], record_type: str, repo_root: Path) -> dict[str, str | None]:
    fixture = source.get("fixture")
    tasks = source.get("tasks")
    real_fixtures = [
        task.get("fixture")
        for task in tasks if isinstance(task, Mapping) and "/real/" in str(task.get("fixture") or "")
    ] if isinstance(tasks, list) else []
    if real_fixtures:
        version = source.get("benchmark_commit")
        return {
            "id": "real-tasks",
            "version": str(version) if isinstance(version, str) else _file_sha256(repo_root / real_fixtures[0]),
        }
    if isinstance(fixture, str) and "/polyglot/" in fixture:
        metadata = repo_root / "evals" / "tasks" / "polyglot" / "metadata.json"
        if metadata.is_file():
            document = json.loads(metadata.read_text())
            return {"id": "polyglot-10", "version": document.get("benchmark_commit")}
    if isinstance(source.get("benchmark_commit"), str):
        return {"id": "polyglot-10", "version": source["benchmark_commit"]}
    if record_type == "hybrid_comparison" or source.get("profile") == "pi-frontier":
        path = repo_root / "evals" / "tasks" / "frontier-subset.json"
        return {"id": "frontier-subset-8", "version": _file_sha256(path)}
    if isinstance(fixture, str) and "/real/" in fixture:
        return {"id": "real-tasks", "version": real_task_version(repo_root / fixture)}
    if record_type == "speed_probe":
        question = str(source.get("question") or "").encode()
        return {"id": "speed-probe", "version": hashlib.sha256(question).hexdigest()}
    if record_type == "fit_probe":
        configuration = json.dumps(
            source.get("configuration"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode()
        return {"id": "fit-probe", "version": hashlib.sha256(configuration).hexdigest()}
    if record_type == "delegation_result":
        return {"id": "delegation", "version": None}
    return {"id": "unclassified", "version": None}


def task_version(fixture: str, repo_root: str | Path = REPO_ROOT) -> str | None:
    """Return the version a task result made from ``fixture`` would record today.

    It uses the same rule as the ``task_set`` stamped on each task result, so an old
    result can be checked against the current checkout. Returns None when the task
    is not in this checkout.
    """
    root = Path(repo_root).resolve()
    path = root / fixture
    if path.name == "task.json":
        path = path.parent
    if not ((path / "task.json").is_file() or (path / "acceptance.json").is_file()):
        return None
    relative = path.relative_to(root).as_posix() if path.is_relative_to(root) else fixture
    return _task_set({"fixture": relative}, "task_run", root)["version"]


def _token_source(source: Mapping[str, Any]) -> str | None:
    setup = source.get("setup")
    server = source.get("server")
    engine = server.get("engine") if isinstance(server, Mapping) else None
    profile = source.get("profile") or (setup.get("profile") if isinstance(setup, Mapping) else None)
    if source.get("frontier_model") and source.get("local_model"):
        return None
    if engine == "omlx":
        return "omlx"
    if engine == "hosted":
        return "provider"
    if source.get("provider") or profile in ("pi-frontier", "pi-hosted-executor"):
        return "provider"
    if source.get("models") or source.get("fixed_subset"):
        return None
    return "llama.cpp"


def _normalise_failure(attempt: Mapping[str, Any]) -> str | None:
    old = attempt.get("failure_category")
    if old == "ran_out_of_tokens_or_turns":
        return "out_of_tokens"
    if old in {"edited_tests", "out_of_scope", "timeout", "out_of_tokens", "tool_error", "no_edit", "wrong_fix", "missed_review_finding", "server_error", "infrastructure_error"}:
        return str(old)
    return None


def _adapt_attempts(source: Mapping[str, Any], run_id: str, token_source: str | None) -> list[dict[str, Any]]:
    values = source.get("attempts")
    if isinstance(values, list):
        rows = values
    elif isinstance(source.get("attempt"), Mapping):
        rows = [source["attempt"]]
    elif isinstance(source.get("runs"), list):
        rows = [
            {
                "attempt": index,
                "pass": None,
                "configuration": row.get("name") or row.get("configuration"),
                "metrics": row.get("metrics"),
                "status": row.get("status"),
                "error": row.get("error"),
            }
            for index, row in enumerate(source["runs"], 1)
            if isinstance(row, Mapping)
        ]
    elif _record_type(source) == "hybrid_comparison" and isinstance(source.get("tasks"), list):
        rows = [
            {
                "attempt": index,
                "pass": row.get("pass"),
                "task": row.get("task"),
                "comparison": row,
                **({"metrics": row["metrics"]} if "metrics" in row else {}),
            }
            for index, row in enumerate(source["tasks"], 1)
            if isinstance(row, Mapping)
        ]
    else:
        rows = []
    adapted: list[dict[str, Any]] = []
    for index, row in enumerate(rows, 1):
        if not isinstance(row, Mapping):
            continue
        candidate = row.get("attempt")
        number = int(candidate) if isinstance(candidate, int) and not isinstance(candidate, bool) else index
        item = dict(row)
        item["attempt"] = number
        item["attempt_id"] = attempt_id(run_id, number)
        if item.get("pass") is None:
            item.setdefault("pass", None)
        item["failure_category"] = _normalise_failure(item)
        item["token_source"] = token_source
        metrics = item.get("metrics")
        token_groups = (
            (("total_prompt_tokens", "input_tokens"), ("generated_tokens", "output_tokens"))
            if token_source in {"llama.cpp", "omlx"}
            else (("input_tokens",), ("output_tokens", "generated_tokens")) if token_source == "provider" else ()
        )
        tokens_missing = not isinstance(metrics, Mapping) or any(
            not any(metrics.get(field) is not None for field in group)
            for group in token_groups
        )
        if token_source is None:
            item["token_unknown_reason"] = "record contains more than one token source"
        elif tokens_missing:
            item["token_unknown_reason"] = str(item.get("capture_error") or "token counters were not reported reliably")
        adapted.append(item)
    return adapted


def delegation_pass_kind(record: Mapping[str, Any]) -> str | None:
    """Return `verified`, `unverified` or None (not a pass) for a delegation record.

    Records written before `pass_kind` existed have no such field. For them a `passed`
    record counts as verified unless its independent rerun says it was skipped.
    """
    if "pass_kind" in record:
        value = record["pass_kind"]
        return str(value) if value in {"verified", "unverified"} else None
    status = record.get("status")
    if status == "unverified":
        return "unverified"
    if status != "passed":
        return None
    independent = record.get("independent_tests")
    skipped = isinstance(independent, Mapping) and independent.get("skipped") is True
    return "unverified" if skipped else "verified"


def adapt_result(
    source: Mapping[str, Any],
    source_path: str | Path,
    *,
    repo_root: str | Path = REPO_ROOT,
    evidence: str = "derived",
    run_id: str | None = None,
    task_set: Mapping[str, str | None] | None = None,
    server_command: str | None = None,
    machine_id: str | None = "personal-4060ti",
    use_reference_launch: bool = True,
    route: Mapping[str, str] | None = None,
    roles: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    """Normalize a record; only the writer supplies route and role identity for a new setup."""
    root = Path(repo_root)
    document = dict(source)
    document["_source_filename"] = Path(source_path).name
    if document.get("schema_version") == 2 and "machine_id" in document and machine_id == "personal-4060ti":
        machine_id = document["machine_id"]
    record_type = _record_type(document)
    if record_type == "delegation_result" and "pass_kind" not in document:
        document["pass_kind"] = delegation_pass_kind(document)
    run_id = str(run_id or document.get("run_id") or run_id_from_path(source_path))
    model = _model_from_source(document, record_type)
    server_value = document.get("server")
    server: dict[str, Any] = dict(server_value) if isinstance(server_value, Mapping) else {}
    is_schema2 = document.get("schema_version") == 2
    existing_setup = document.get("setup")
    existing_launch = server.get("launch")
    context = server.get("n_ctx")
    if not isinstance(context, int):
        effective = document.get("effective_context")
        context = effective.get("n_ctx") if isinstance(effective, Mapping) else None
    if is_schema2 and isinstance(existing_setup, Mapping):
        setup = dict(existing_setup)
        model = str(existing_setup.get("model")) if existing_setup.get("model") is not None else model
        context_value = existing_setup.get("context")
        if isinstance(context_value, int) and not isinstance(context_value, bool):
            context = context_value
    else:
        setup = None
    if is_schema2 and isinstance(existing_launch, Mapping):
        launch = dict(existing_launch)
    else:
        command_source = (
            {**document, "server": {**server, "command": server_command}}
            if server_command
            else document
        )
        if use_reference_launch:
            launch, _command = _reference_launch(command_source, model, context, repo_root=root)
        else:
            local_command = server_command
            if local_command is None:
                local_command = server.get("command") or server.get("best_attempted_command")
            launch = parse_server_launch(server, local_command if isinstance(local_command, str) else None)
    settings_value = document.get("settings")
    settings = dict(settings_value) if isinstance(settings_value, Mapping) else {}
    concurrency = settings.get("concurrency")
    if isinstance(concurrency, int) and not isinstance(concurrency, bool) and concurrency > 1:
        launch["concurrency"] = concurrency
    if server.get("engine") == "hosted":
        # The same model over another API or provider route is another setup.
        launch.update({key: server.get(key) for key in ("api", "route")})
    if context is None:
        context = launch.get("n_ctx")
    if setup is None:
        profile = document.get("profile") or ("pi-frontier" if document.get("provider") else "pi-local")
        sampling = {
            key: settings[key]
            for key in ("temperature", "max_tokens", "top_p", "top_k", "min_p", "cache_prompt")
            if key in settings
        }
        request_sampling = settings.get("request_sampling")
        if isinstance(request_sampling, Mapping):
            sampling.update(request_sampling)
        setup = build_setup(
            model=model or "unknown",
            quant=_quant(model, document),
            context=context,
            profile=str(profile),
            sampling={key: value for key, value in sampling.items() if value is not None},
            launch=launch,
            route=route,
            roles=roles,
            sandbox=document.get("sandbox"),
            pi_options=(document.get("harness") or {}).get("pi_options"),
            # compare-1 accepts only one Pi version, so its ids stay as they were.
            pi_version=(document.get("harness") or {}).get("pi_version") if profile != COMPARE_PROFILE else None,
        )
    token_source = _token_source(document)
    unknown_reasons: dict[str, str] = dict(document.get("unknown_reasons") or {}) if is_schema2 else {}
    if model is None and "setup.model" not in unknown_reasons:
        unknown_reasons["setup.model"] = "historical result does not identify one model"
    if machine_id is None and "machine_id" not in unknown_reasons:
        unknown_reasons["machine_id"] = "writer did not receive a machine id from a completed probe"
    for key, value in (launch.items() if not is_schema2 else ()):
        if value is None and key not in {"draft", "mtp", "reasoning_budget"}:
            unknown_reasons[f"server.launch.{key}"] = (
                "not reported by the historical result or matching machine note"
            )
    if token_source is None and "token_source" not in unknown_reasons:
        unknown_reasons["token_source"] = "record combines local llama.cpp and provider measurements"
    existing_task_set = document.get("task_set")
    if task_set is not None:
        resolved_task_set = dict(task_set)
    elif isinstance(existing_task_set, Mapping):
        resolved_task_set = dict(existing_task_set)
    else:
        resolved_task_set = _task_set(document, record_type, root)
    if resolved_task_set["version"] is None:
        unknown_reasons["task_set.version"] = "no stable task-set manifest is available"
    resolved_evidence = (
        str(document["evidence"])
        if is_schema2 and isinstance(document.get("evidence"), str)
        else evidence
    )
    server_unknown = (
        dict(server.get("unknown_reasons") or {})
        if is_schema2 and isinstance(server.get("unknown_reasons"), Mapping)
        else {
            key.removeprefix("server.launch."): reason
            for key, reason in unknown_reasons.items()
            if key.startswith("server.launch.")
        }
    )
    attempts = _adapt_attempts(document, run_id, token_source)
    record = {
        **document,
        "schema_version": 2,
        "record_type": record_type,
        "run_id": run_id,
        "attempts": attempts,
        "setup": setup,
        "machine_id": machine_id,
        "task_set": resolved_task_set,
        "server": {
            **server,
            "launch": launch,
            "evidence": resolved_evidence,
            "unknown_reasons": server_unknown,
        },
        "evidence": resolved_evidence,
        "token_source": token_source,
        "unknown_reasons": unknown_reasons,
    }
    record.pop("_source_filename", None)
    return record


def reconcile_suite_setups(
    records: list[dict[str, Any]],
    *,
    source_paths: Mapping[int, Path] | None = None,
    repo_root: str | Path = REPO_ROOT,
) -> list[dict[str, Any]]:
    """Use a suite's complete member task runs to restore missing setup identity facts."""
    root = Path(repo_root).resolve()
    by_run_id = {str(record.get("run_id")): record for record in records}
    by_source = {
        Path(source_paths[id(record)]).resolve(): record
        for record in records
        if source_paths and id(record) in source_paths
    }

    def member_for(suite: Mapping[str, Any], task: Mapping[str, Any]) -> dict[str, Any] | None:
        linked = Path(str(task.get("result") or ""))
        source = source_paths.get(id(suite)) if source_paths else None
        if source is not None:
            candidates = [linked.resolve()] if linked.is_absolute() else [
                (root / linked).resolve(),
                (Path(source).resolve().parent / linked).resolve(),
            ]
            matches = []
            for path in candidates:
                match = by_source.get(path)
                if match is not None and all(match is not existing for existing in matches):
                    matches.append(match)
            if len(matches) == 1:
                return matches[0]
            return None
        return by_run_id.get(linked.stem)
    for suite in records:
        if suite.get("record_type") != "suite_summary":
            continue
        tasks = suite.get("tasks")
        if not isinstance(tasks, list) or not tasks:
            continue
        members: list[dict[str, Any]] = []
        for task in tasks:
            if not isinstance(task, Mapping):
                break
            member = member_for(suite, task)
            if not member or member.get("record_type") != "task_run":
                break
            members.append(member)
        if len(members) != len(tasks):
            continue
        setup_ids = {
            str((member.get("setup") or {}).get("id"))
            for member in members
            if (member.get("setup") or {}).get("id")
        }
        if len(setup_ids) != 1:
            continue
        member = members[0]
        member_setup = member.get("setup")
        member_launch = (member.get("server") or {}).get("launch")
        if not isinstance(member_setup, Mapping) or not isinstance(member_launch, Mapping):
            continue
        if suite.get("setup") == member_setup and (suite.get("server") or {}).get("launch") == member_launch:
            continue

        suite["setup"] = dict(member_setup)
        suite_server = dict(suite.get("server") or {})
        suite_server["launch"] = dict(member_launch)
        suite_server["evidence"] = "derived"
        suite_server["unknown_reasons"] = dict(
            (member.get("server") or {}).get("unknown_reasons") or {}
        )
        suite["server"] = suite_server
        suite["evidence"] = "derived"
        suite_unknown = dict(suite.get("unknown_reasons") or {})
        member_unknown = dict(member.get("unknown_reasons") or {})
        for key in (
            key
            for key in list(suite_unknown)
            if (key in {"setup.model", "setup.context"} or key.startswith("server.launch."))
            and key not in member_unknown
        ):
            suite_unknown.pop(key, None)
        for key, reason in member_unknown.items():
            if key in {"setup.model", "setup.context"} or key.startswith("server.launch."):
                suite_unknown[key] = reason
        suite["unknown_reasons"] = suite_unknown
        suite["setup_reconciliation"] = {
            "evidence": "derived",
            "source": "member_task_runs",
            "member_run_ids": [str(item.get("run_id")) for item in members],
        }
    return records


def coverage_state(record: Mapping[str, Any]) -> str:
    coverage_gaps = list(record.get("unknown_reasons") or {})
    if record.get("token_source") == "provider":
        coverage_gaps = [key for key in coverage_gaps if not key.startswith("server.launch")]
    return "partial" if coverage_gaps else "clean"


def adapt_reference_directory(
    directory: str | Path,
    *,
    repo_root: str | Path = REPO_ROOT,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read all reference JSON files and return a coverage report plus records."""
    paths = sorted(Path(directory).glob("*.json"))
    records: list[dict[str, Any]] = []
    details: list[dict[str, Any]] = []
    successful: list[tuple[dict[str, Any], dict[str, Any], Path]] = []
    failed = 0
    for path in paths:
        try:
            source = json.loads(path.read_text())
            if not isinstance(source, dict):
                raise TypeError("top-level JSON value must be an object")
            record = adapt_result(source, path.name, repo_root=repo_root)
            records.append(record)
            detail = {
                "path": path.name,
                "coverage": coverage_state(record),
                "record_type": record["record_type"],
            }
            details.append(detail)
            successful.append((record, detail, path.resolve()))
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
            failed += 1
            details.append({"path": path.name, "coverage": "failed", "reason": str(error)})
    records = reconcile_suite_setups(
        records,
        source_paths={id(record): path for record, _detail, path in successful},
        repo_root=repo_root,
    )
    for record, detail, _path in successful:
        detail["coverage"] = coverage_state(record)
    by_type: dict[str, int] = {}
    for record in records:
        kind = record["record_type"]
        by_type[kind] = by_type.get(kind, 0) + 1
    return {
        "total": len(paths),
        "clean": sum(detail["coverage"] == "clean" for detail in details),
        "partial": sum(detail["coverage"] == "partial" for detail in details),
        "failed": failed,
        "by_record_type": by_type,
        "files": details,
    }, records
