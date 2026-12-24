"""Check this machine's Localgauge setup and name the fix for each problem.

``localgauge doctor`` runs the sandbox tool checks that every task run uses,
asks each tool for its version, and sends GET requests to the endpoint's
``/v1/models`` and ``/props``. It never sends a completion and never touches
the server process. Only ``--write`` changes anything: when no check failed, it
saves the checked settings and tool paths to the settings file. With the
experimental macOS sandbox it also runs a test in that sandbox, in a temporary
folder.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import platform
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError

from bench.http import get_json as http_get_json
from bench.http import root_url, validate_api_key, validate_endpoint_transport
from evals import settings
from evals.sandbox import BACKEND_ENV, SANDBOX_ID, SEATBELT, ToolCheck, check_tools
from evals.seatbelt_probes import macos_checks

REPO_ROOT = Path(__file__).resolve().parents[1]
HTTP_TIMEOUT_SECONDS = 3
COMMAND_TIMEOUT_SECONDS = 5
SCHEMA_VERSION = 1
MACHINE_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{2,63}")
TESTED = {
    "node": ("22", "26"),
    "go": ("1.26",),
    "python3": ("3.13", "3.14"),
}
WSL_NVIDIA_SMI = "/usr/lib/wsl/lib/nvidia-smi"
TOOL_IDS = ("bwrap", "node", "go", "python3")
SERVER_FIX = (
    "Start the server (docs/getting-started.md, step 1), or pass --base-url with your server's API root. "
    "This is expected until you start the server."
)

Runner = Callable[[list[str]], subprocess.CompletedProcess]


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(
        prog="localgauge doctor",
        description=(
            "Check the tools, the server and the settings Localgauge will use, and print the fix for each "
            "problem. Without --write it changes nothing."
        ),
        epilog=(
            "examples:\n"
            "  ./localgauge doctor\n"
            "  ./localgauge doctor --write\n"
            "  ./localgauge doctor --write --machine-id lab-gpu-1\n"
            "  ./localgauge doctor --base-url http://127.0.0.1:8081/v1 --model my-model\n"
            "  ./localgauge doctor --api-key-env MY_ENDPOINT_KEY --json\n\n"
            "--write saves the settings file (LOCALGAUGE_CONFIG, else ~/.config/localgauge/config.json) only when\n"
            "no check failed. It keeps fields it doesn't set and stores only the key variable's name.\n\n"
            "exit status: 0 when nothing failed (warnings allowed), 1 when any check failed or the file could not\n"
            "be saved, 2 for usage errors."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    command.add_argument("--base-url", help="the server's API root (default: settings file, then "
                         f"{settings.BUILTIN_BASE_URL})")
    command.add_argument("--model", help="the model id to check for (default: settings file, then the one "
                         "model the server lists)")
    command.add_argument("--context-window", type=_positive_int, metavar="N",
                         help="the server's configured context in tokens, when /props doesn't report it")
    command.add_argument("--api-key-env", type=_env_name, metavar="NAME",
                         help="the environment variable that holds the endpoint key (its value is never printed)")
    command.add_argument("--machine-id", type=_machine_id, metavar="ID",
                         help="a label for this machine: 3 to 64 lowercase letters, digits, dots, dashes or "
                         "underscores (default: settings file, then a suggestion from the GPU or CPU)")
    command.add_argument("--write", action="store_true",
                         help="save the checked settings and tool paths when no check failed")
    command.add_argument("--json", action="store_true", help="print one JSON document instead of text")
    return command


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a whole number of tokens, not {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _machine_id(text: str) -> str:
    if not MACHINE_ID_PATTERN.fullmatch(text):
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a portable label; use 3 to 64 lowercase letters, digits, dots, dashes or "
            "underscores, starting with a letter or digit (for example rtx-4090-24gb)")
    return text


def _env_name(text: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", text):
        raise argparse.ArgumentTypeError(f"must be an environment variable name, not {text!r}")
    return text


def _check(check_id: str, status: str, summary: str, fix: str | None = None, **detail: Any) -> ToolCheck:
    return ToolCheck(check_id, status, summary, fix, detail)


def _run(command: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_SECONDS, check=False)


def _version(text: str) -> str | None:
    match = re.search(r"(\d+\.\d+(?:\.\d+)?)", text)
    return match.group(1) if match else None


def _tool_version(command: list[str], run: Runner) -> str | None:
    try:
        completed = run(command)
    except (OSError, subprocess.SubprocessError):
        return None
    return _version(completed.stdout or completed.stderr or "") if completed.returncode == 0 else None


def _tested(name: str, version: str | None) -> bool:
    return version is None or any(version == tested or version.startswith(tested + ".") for tested in TESTED[name])


def platform_check(system: str, release: str, *, macos_sandbox: bool = False) -> ToolCheck:
    if macos_sandbox:
        return _check("platform", "ok", f"macOS (Darwin {release}) with the experimental macOS sandbox")
    if system != "Linux":
        opt_in = (f" Or run tasks here in the experimental, weaker macOS sandbox: read docs/run-on-mac.md, then "
                  f"`export {BACKEND_ENV}={SEATBELT}`." if system == "Darwin" else "")
        return _check(
            "platform", "fail", f"{system or 'this system'} is not Linux; the task sandbox needs Linux with Bubblewrap",
            f"Run the model server here and Localgauge on a Linux machine: see docs/serve-on-mac.md.{opt_in}",
        )
    wsl = " (WSL2)" if "microsoft" in release.lower() else ""
    return _check("platform", "ok", f"Linux {release}{wsl}")


def _with_versions(checks: list[ToolCheck], python_version: str | None, run: Runner) -> list[ToolCheck]:
    """Add each found tool's version, and a user-namespace test for bwrap."""
    result = []
    for check in checks:
        if check.status != "ok":
            result.append(check)
            continue
        path = check.detail.get("resolved") or check.detail.get("path")
        if check.id == "bwrap":
            try:
                # The namespace flags task sandboxes use (build_bwrap_command), with a no-op command.
                sandbox = run([path, "--unshare-user", "--uid", SANDBOX_ID, "--gid", SANDBOX_ID,
                               "--disable-userns", "--ro-bind", "/", "/", "true"])
                ok, reason = sandbox.returncode == 0, (sandbox.stderr or "").strip()
            except (OSError, subprocess.SubprocessError) as error:
                ok, reason = False, str(error)
            version = _tool_version([path, "--version"], run)
            label = f"{version} {path}" if version else str(path)
            if ok:
                check = _check("bwrap", "ok", f"{label}, user namespaces work", **check.detail, version=version)
            else:
                check = _check(
                    "bwrap", "fail", f"a test sandbox failed to start{': ' + reason if reason else ''}",
                    "Unprivileged user namespaces are blocked on this host. Enable them, or use a host that "
                    "allows them (docs/getting-started.md, Prerequisites).",
                    **check.detail, version=version,
                )
        elif check.id in ("node", "go", "python3"):
            if check.id == "python3":
                version = python_version
            else:
                version = _tool_version([path, "version" if check.id == "go" else "--version"], run)
            label = f"{version} {path}" if version else str(path)
            if _tested(check.id, version):
                check = _check(check.id, "ok", label, **check.detail, version=version)
            else:
                tested = " and ".join(TESTED[check.id])
                check = _check(check.id, "warn", f"{label}; not a tested version (tested: {tested})",
                               "It may work. If runs fail, install a tested version.",
                               **check.detail, version=version)
        elif check.id == "pytest":
            check = _check("pytest", "ok", f"pytest in the same install as {check.detail.get('python')}",
                           **check.detail)
        result.append(check)
    return result


def _resolve_settings(args: argparse.Namespace, environ: Mapping[str, str]) -> tuple[settings.Settings, ToolCheck]:
    path = settings.config_path(environ)
    flags = {name: getattr(args, name, None) for name in settings.FIELDS}
    try:
        resolved = settings.resolve(**flags, environ=environ, detect=False)
    except settings.SettingsError as error:
        sources = {name: ("flag" if flags[name] is not None else "default") for name in settings.FIELDS}
        resolved = settings.Settings(
            base_url=flags["base_url"] or settings.BUILTIN_BASE_URL,
            model=flags["model"],
            context_window=flags["context_window"],
            api_key_env=flags["api_key_env"],
            machine_id=flags["machine_id"],
            sources=sources,
            config_path=str(path),
        )
        return resolved, _check("config", "fail", str(error),
                                "Fix the file, or move it aside to run without a settings file.", path=str(path))
    if resolved.sources.get("model") != "config" and flags["model"] is None:
        resolved = settings.Settings(**{**resolved.__dict__, "model": None,
                                        "sources": {**resolved.sources, "model": "default"}})
    if settings.CONFIG_ENV in environ and not path.exists():
        if getattr(args, "write", False):
            return resolved, _check("config", "ok", f"{path} does not exist yet; --write creates it",
                                    path=str(path))
        return resolved, _check(
            "config", "fail", f"{settings.CONFIG_ENV} names {path}, which does not exist",
            f"Create the file there, or unset {settings.CONFIG_ENV} to use the default location.", path=str(path),
        )
    if path.exists():
        return resolved, _check("config", "ok", str(path), path=str(path))
    return resolved, _check("config", "ok", f"no settings file at {path} (optional)", path=str(path))


def _model_ids(document: Any) -> list[str]:
    data = document.get("data") if isinstance(document, dict) else None
    if not isinstance(data, list):
        return []
    return [item["id"] for item in data if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]]


def server_checks(
    resolved: settings.Settings,
    environ: Mapping[str, str],
    get_json: Callable[..., Any],
) -> tuple[list[ToolCheck], str | None]:
    """Check the endpoint with GET requests only. Returns the checks and the model id to use."""
    base_url = resolved.base_url
    config_file = resolved.config_path
    checks: list[ToolCheck] = []

    def skip_rest(reason: str) -> None:
        for check_id in ("model", "context", "slots"):
            checks.append(_check(check_id, "skip", reason))

    api_key = None
    if resolved.api_key_env:
        try:
            api_key = validate_api_key(environ.get(resolved.api_key_env))
        except ValueError as error:
            checks.append(_check("server", "fail", f"the value of {resolved.api_key_env} can't be sent ({error})",
                                 f"Set {resolved.api_key_env} to the key alone, with no line breaks."))
            skip_rest("needs the server")
            return checks, None
        if not api_key:
            checks.append(_check(
                "server", "fail", f"API-key environment variable {resolved.api_key_env} is not set",
                f"Export {resolved.api_key_env} in this shell, or pass --api-key-env with the variable that "
                "holds the key.",
            ))
            skip_rest("needs the server")
            return checks, None
    try:
        validate_endpoint_transport(base_url, api_key)
    except ValueError as error:
        checks.append(_check("server", "fail", f"{error} ({base_url})",
                             "Use an https:// --base-url, or a loopback address such as 127.0.0.1."))
        skip_rest("needs the server")
        return checks, None

    models_url = base_url.rstrip("/") + "/models"
    models: list[str] | None = None
    try:
        models = _model_ids(get_json(models_url, timeout=HTTP_TIMEOUT_SECONDS, api_key=api_key))
    except HTTPError as error:
        error.close()
        if error.code in (401, 403):
            if api_key:
                fix = f"The key in {resolved.api_key_env} was refused; check its value."
            else:
                fix = "The endpoint needs a key: pass --api-key-env NAME, where NAME is the environment variable that holds it."
            checks.append(_check("server", "fail", f"the server at {base_url} refused the request (HTTP {error.code})",
                                 fix, status_code=error.code))
            skip_rest("needs the server")
            return checks, None
        if error.code != 404:
            checks.append(_check("server", "fail", f"{models_url} answered HTTP {error.code}", SERVER_FIX,
                                 status_code=error.code))
            skip_rest("needs the server")
            return checks, None
    except (URLError, OSError, TimeoutError, ValueError, http.client.HTTPException) as error:
        reason = getattr(error, "reason", None) or error
        checks.append(_check("server", "fail", f"nothing answered at {models_url} ({reason})", SERVER_FIX))
        skip_rest("needs the server")
        return checks, None

    props: dict[str, Any] | None = None
    try:
        answer = get_json(root_url(base_url, "/props"), timeout=HTTP_TIMEOUT_SECONDS, api_key=api_key)
        props = answer if isinstance(answer, dict) else None
    except HTTPError as error:
        error.close()
    except (URLError, OSError, TimeoutError, ValueError, http.client.HTTPException):
        pass
    if models is None and props is None:
        checks.append(_check("server", "fail", f"{base_url} answered neither /v1/models nor /props",
                             "Check that --base-url is the API root, ending in /v1."))
        skip_rest("needs the server")
        return checks, None
    checks.append(_check("server", "ok", base_url + ("" if props is not None else " (no /props)")))

    model = resolved.model
    source = resolved.sources.get("model")
    where = f" in {config_file}" if source == "config" else ""
    fix_model = "Pass --model ID" + (f", or set endpoint.model in {config_file}" if config_file else "")
    if models is None:
        if model:
            checks.append(_check("model", "ok", f"{model} ({source}; the server has no model list)"))
        else:
            checks.append(_check("model", "fail", "the server has no /v1/models list to read the model from",
                                 fix_model + "."))
    elif model:
        if model in models:
            checks.append(_check("model", "ok", f"{model} ({source})"))
        else:
            checks.append(_check("model", "fail", f"model {model}{where} is not on the server (it lists: "
                                 f"{', '.join(models) or 'none'})", fix_model + ", using a listed id.",
                                 listed=models))
            model = None
    elif len(models) == 1:
        model = models[0]
        checks.append(_check("model", "ok", f"{model} (detected)"))
    elif not models:
        checks.append(_check("model", "fail", f"the server at {base_url} lists no model",
                             "Load a model on the server, then run doctor again."))
    else:
        checks.append(_check("model", "fail", f"the server lists {len(models)} models ({', '.join(models)})",
                             fix_model + ".", listed=models))

    served = None
    slots = None
    if props is not None:
        served = props.get("n_ctx")
        generation = props.get("default_generation_settings")
        if not isinstance(served, int) and isinstance(generation, Mapping):
            served = generation.get("n_ctx")
        if isinstance(served, bool) or not isinstance(served, int) or served < 1:
            served = None
        slots = props.get("total_slots")
        if isinstance(slots, bool) or not isinstance(slots, int):
            slots = None
    window = resolved.context_window
    if window is not None and served is not None and window != served:
        checks.append(_check("context", "warn", f"{window} tokens ({resolved.sources.get('context_window')}) but "
                             f"/props reports {served}", "Drop --context-window (or endpoint.context_window) to use "
                             "the server's value, or match it."))
    elif window is not None:
        checks.append(_check("context", "ok", f"{window} tokens ({resolved.sources.get('context_window')})"))
    elif served is not None:
        checks.append(_check("context", "ok", f"{served} tokens (from /props)"))
    else:
        checks.append(_check("context", "fail", "the server doesn't report its context size (/props n_ctx)",
                             "Pass --context-window N, where N is the context your server was started with."))
    if props is None:
        checks.append(_check("slots", "skip", "needs /props"))
    elif slots == 1:
        checks.append(_check("slots", "ok", "1 slot"))
    else:
        checks.append(_check("slots", "warn", f"{slots if slots is not None else 'unknown'} slots; Bench queues "
                             "need exactly 1", "Suites still run. To use Bench, start the server with one slot "
                             "(llama.cpp: --parallel 1)."))
    return checks, model


def _mac_label(run: Runner) -> str:
    try:
        chip, memory = run(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string", "hw.memsize"]).stdout.splitlines()
        return f"{chip}-{round(int(memory) / 1024**3)}gb"
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""


def suggest_machine_id(run: Runner) -> str | None:
    """Propose a label from the GPU name and memory, else the CPU model."""
    line = ""
    # WSL puts nvidia-smi in its driver folder, which is not on PATH.
    for command in ("nvidia-smi", WSL_NVIDIA_SMI):
        try:
            completed = run([command, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
            line = completed.stdout.strip().splitlines()[0] if completed.returncode == 0 and completed.stdout else ""
        except (OSError, subprocess.SubprocessError, IndexError):
            line = ""
        if line:
            break
    if "," in line:
        name, memory = (part.strip() for part in line.split(",", 1))
        name = re.sub(r"^(nvidia\s+)?(geforce\s+)?", "", name, flags=re.IGNORECASE)
        try:
            label = f"{name}-{round(int(memory) / 1024)}gb"
        except ValueError:
            label = name
    else:
        try:
            label = next((row.split(":", 1)[1] for row in Path("/proc/cpuinfo").read_text().splitlines()
                          if row.startswith("model name")), "")
        except OSError:
            label = _mac_label(run)
    label = re.sub(r"\((r|tm)\)|\bcpu\b|\bprocessor\b|\b\d+-core\b|@.*$", " ", label, flags=re.IGNORECASE)
    slug = re.sub(r"[^a-z0-9.]+", "-", label.lower()).strip("-.")[:64]
    return slug if MACHINE_ID_PATTERN.fullmatch(slug) else None


def machine_check(resolved: settings.Settings, run: Runner, *, write: bool = False) -> ToolCheck:
    machine_id = resolved.machine_id
    if machine_id is None:
        suggestion = suggest_machine_id(run)
        if suggestion and write:
            return _check("machine", "ok", f"{suggestion} (suggested)", suggestion=suggestion)
        hint = f" (suggested: {suggestion})" if suggestion else ""
        fix = ("Run ./localgauge doctor --write to save the suggested label, or add --machine-id ID to choose "
               "another." if suggestion else "Run ./localgauge doctor --write --machine-id ID to save one.")
        return _check("machine", "warn", f"no machine label{hint}; results from different machines won't be told apart",
                      fix, suggestion=suggestion)
    if not MACHINE_ID_PATTERN.fullmatch(machine_id):
        return _check("machine", "warn", f"machine label {machine_id!r} is not a portable id",
                      "Use 3 to 64 lowercase letters, digits, dots, dashes or underscores.")
    return _check("machine", "ok", f"{machine_id} ({resolved.sources.get('machine_id')})")


def run_doctor(
    args: argparse.Namespace,
    *,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    probe: Callable[..., Mapping[str, Any]] | None = None,
    get_json: Callable[..., Any] | None = None,
    run: Runner | None = None,
    system: str | None = None,
    release: str | None = None,
    home: Path | None = None,
    macos: Callable[..., list[ToolCheck]] = macos_checks,
) -> dict[str, Any]:
    """Run every check and return the doctor document (the --json output)."""
    environ = os.environ if environ is None else environ
    run = run or _run
    tools = check_tools(REPO_ROOT, which=which, probe=probe, environ=environ, home=home)
    macos_sandbox = any(check.id == "sandbox-exec" for check in tools.checks)
    checks = [platform_check(system if system is not None else platform.system(),
                             release if release is not None else platform.release(), macos_sandbox=macos_sandbox)]
    checks.extend(_with_versions(list(tools.checks), tools.python_version, run))
    if macos_sandbox:
        checks.extend(macos(tools.checks, tools.paths))
    resolved, config = _resolve_settings(args, environ)
    checks.append(config)
    endpoint, model = server_checks(resolved, environ, get_json or http_get_json)
    checks.extend(endpoint)
    write = bool(getattr(args, "write", False))
    machine = machine_check(resolved, run, write=write)
    checks.append(machine)
    sources = dict(resolved.sources)
    if model and resolved.model is None:
        sources["model"] = "detected"
    values = {**{name: getattr(resolved, name) for name in settings.FIELDS}, "model": model or resolved.model}
    path = Path(resolved.config_path)
    try:
        current = settings.load_config(path)
    except settings.SettingsError:
        current = {}
    # A saved key variable belongs to the saved endpoint's origin. Saving another
    # origin without --api-key-env clears it, so later runs don't send it there.
    moved_from = (None if getattr(args, "api_key_env", None) is not None
                  else settings.other_key_origin(current, resolved.base_url))
    changes = config_changes(args, resolved, checks, machine.detail.get("suggestion"), clear_key_env=bool(moved_from))
    written = False
    matches = False
    cleared = None
    if not any(check.status == "fail" for check in checks):
        cleared = moved_from
        matches = path.exists() and _same(settings.merge_config(current, changes), current)
        if write:
            try:
                settings.update_config(path, {**changes, "written_by": "localgauge doctor",
                                              "written_at": _now()})
                written = True
            except (OSError, settings.SettingsError) as error:
                cleared = None
                reason = getattr(error, "strerror", None) or error
                checks.append(_check("write", "fail", f"couldn't save {path} ({reason})",
                                     f"Check that you can write to {path.parent}, or set {settings.CONFIG_ENV} "
                                     "to a file you can write."))
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": not any(check.status == "fail" for check in checks),
        "checks": [check.as_dict() for check in checks],
        "settings": {name: {"value": values[name], "source": sources.get(name, "default")}
                     for name in settings.FIELDS},
        "config_path": resolved.config_path,
        "written": written,
        "settings_match": matches,
        "cleared_binding_origin": cleared,
        "launcher_python": sys.executable,
    }


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _same(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    ignored = ("written_by", "written_at")
    return ({key: value for key, value in left.items() if key not in ignored}
            == {key: value for key, value in right.items() if key not in ignored})


def config_changes(
    args: argparse.Namespace,
    resolved: settings.Settings,
    checks: list[ToolCheck],
    suggestion: str | None,
    *,
    clear_key_env: bool = False,
) -> dict[str, Any]:
    """The fields ``--write`` sets: what doctor checked or was given. Never a key value.

    The model is saved only when given with --model, so a server that later
    loads another model is not held to a stale id. The context window is
    saved only when given, since /props reports it otherwise. A Pi release
    found through Pi's own installer folder is not saved, so Pi updates keep
    taking effect. ``clear_key_env`` writes ``api_key_env: null``, for a saved
    key variable that belongs to another origin than the one being saved.
    """
    endpoint: dict[str, Any] = {"base_url": resolved.base_url}
    if clear_key_env:
        endpoint["api_key_env"] = None
    for name in ("model", "context_window", "api_key_env"):
        if getattr(args, name, None) is not None:
            endpoint[name] = getattr(args, name)
    changes: dict[str, Any] = {"schema_version": 1, "endpoint": endpoint}
    machine_id = getattr(args, "machine_id", None) or (None if resolved.machine_id else suggestion)
    if machine_id:
        changes["machine_id"] = machine_id
    tools: dict[str, str] = {}
    for check in checks:
        if check.status not in ("ok", "warn"):
            continue
        if check.id in TOOL_IDS and check.detail.get("path"):
            tools[check.id] = os.path.abspath(check.detail["path"])
        elif check.id == "pi" and check.detail.get("source") in ("PI_EVAL_PI_RELEASE", "config"):
            tools["pi_release"] = check.detail["path"]
    if tools:
        changes["tools"] = tools
    return changes


def write_command(args: argparse.Namespace | None) -> str:
    """The doctor command with the options that were checked, plus --write."""
    words = ["./localgauge", "doctor"]
    for name in ("base_url", "model", "context_window", "api_key_env", "machine_id"):
        value = getattr(args, name, None) if args is not None else None
        if value is not None:
            words.append(shlex.quote(f"--{name.replace('_', '-')}={value}"))
    return " ".join([*words, "--write"])


def render_text(document: Mapping[str, Any], *, write: bool = False, args: argparse.Namespace | None = None) -> str:
    lines = ["Localgauge doctor"]
    width = max(len(check["id"]) for check in document["checks"])
    for check in document["checks"]:
        status = "FAIL" if check["status"] == "fail" else check["status"]
        lines.append(f"{status:<5} {check['id']:<{width}}  {check['summary']}")
        if check.get("fix") and check["status"] in ("fail", "warn"):
            lines.append(f"{'':<5} {'':<{width}}  fix: {check['fix']}")
    failures = sum(check["status"] == "fail" for check in document["checks"])
    warnings = sum(check["status"] == "warn" for check in document["checks"])
    lines.append("")
    write_failed = any(check["id"] == "write" for check in document["checks"])
    if failures and not write_failed:
        noun = "problem" if failures == 1 else "problems"
        again = write_command(args) if write else "./localgauge doctor"
        lines.append(f"{failures} {noun}. Fix {'it' if failures == 1 else 'them'} and run {again} again."
                     + (" Nothing was saved." if write else ""))
        return "\n".join(lines)
    real_warnings = f"No problems; {warnings} warning{'s' if warnings != 1 else ''}." if warnings \
        else "All checks passed."
    if write_failed:
        lines.append("Nothing was saved. Runs can still start with flags.")
    elif document.get("written"):
        lines.append(f"{real_warnings} Runs can start.")
        lines.append(f"Saved {document['config_path']}")
        lines.extend(_cleared_key_lines(document, args, "Cleared"))
    elif document.get("settings_match"):
        lines.append(f"{real_warnings} Settings match {document['config_path']}")
    else:
        lines.append(f"{real_warnings} Save these settings with: {write_command(args)}")
        lines.extend(_cleared_key_lines(document, args, "Saving clears"))
    return "\n".join(lines)


def _cleared_key_lines(document: Mapping[str, Any], args: argparse.Namespace | None, verb: str) -> list[str]:
    old_origin = document.get("cleared_binding_origin")
    if not old_origin:
        return []
    new_origin = settings.origin_text(document["settings"]["base_url"]["value"])
    with_key = argparse.Namespace(**{**(vars(args) if args is not None else {}), "api_key_env": "NAME"})
    return [f"{verb} endpoint.api_key_env: the variable it names holds the key for {old_origin}, "
            f"not {new_origin}.",
            f"If {new_origin} needs a key, save the variable that holds it: {write_command(with_key)}"]


def main(arguments: list[str] | None = None, **checks: Any) -> int:
    """Run doctor; ``checks`` passes stand-ins for tests through to ``run_doctor``."""
    args = parser().parse_args(arguments)
    document = run_doctor(args, **checks)
    if args.json:
        print(json.dumps(document, indent=2))
    else:
        print(render_text(document, write=args.write, args=args))
    return 0 if document["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
