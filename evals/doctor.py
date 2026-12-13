"""Check this machine's Localgauge setup and name the fix for each problem.

``localgauge doctor`` only reads: it runs the sandbox tool checks that every
task run uses, asks each tool for its version, and sends GET requests to the
endpoint's ``/v1/models`` and ``/props``. It never sends a completion, never
touches the server process and writes no files.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import platform
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError

from bench.http import get_json as http_get_json
from bench.http import root_url, validate_api_key, validate_endpoint_transport
from evals import settings
from evals.sandbox import PI_VERSION, SANDBOX_ID, ToolCheck, check_tools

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
            "problem. Reads only; writes nothing."
        ),
        epilog=(
            "examples:\n"
            "  ./localgauge doctor\n"
            "  ./localgauge doctor --base-url http://127.0.0.1:8081/v1 --model my-model\n"
            "  ./localgauge doctor --api-key-env MY_ENDPOINT_KEY --json\n\n"
            "exit status: 0 when nothing failed (warnings allowed), 1 when any check failed, 2 for usage errors."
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
    command.add_argument("--machine-id", metavar="ID", help="a label for this machine, as runs take it")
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


def platform_check(system: str, release: str) -> ToolCheck:
    if system != "Linux":
        return _check(
            "platform", "fail", f"{system or 'this system'} is not Linux; the task sandbox needs Linux with Bubblewrap",
            "Run the model server here and Localgauge on a Linux machine: see docs/remote-benchmarking.md.",
        )
    wsl = " (WSL2)" if "microsoft" in release.lower() else ""
    return _check("platform", "ok", f"Linux {release}{wsl}")


def _with_versions(checks: list[ToolCheck], python_version: str | None, run: Runner) -> list[ToolCheck]:
    """Add each found tool's version, a user-namespace test for bwrap and the Pi version."""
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
        elif check.id == "pi":
            version = _pi_version(Path(path))
            if version and version != PI_VERSION:
                check = _check("pi", "warn", f"{version} {path}; current project checks use Pi {PI_VERSION}",
                               "It may work. For comparable results, install Pi "
                               f"{PI_VERSION} as docs/getting-started.md shows.", **check.detail, version=version)
            else:
                check = _check("pi", "ok", f"{version} {path}" if version else str(path), **check.detail,
                               version=version)
        elif check.id == "pytest":
            check = _check("pytest", "ok", f"pytest in the same install as {check.detail.get('python')}",
                           **check.detail)
        result.append(check)
    return result


def _pi_version(release: Path) -> str | None:
    package = release / "node_modules" / "@earendil-works" / "pi-coding-agent" / "package.json"
    try:
        version = json.loads(package.read_text()).get("version")
    except (OSError, ValueError, AttributeError):
        return None
    return version if isinstance(version, str) else None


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


def suggest_machine_id(run: Runner) -> str | None:
    """Propose a label from the GPU name and memory, else the CPU model."""
    try:
        completed = run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
        line = completed.stdout.strip().splitlines()[0] if completed.returncode == 0 and completed.stdout else ""
    except (OSError, subprocess.SubprocessError, IndexError):
        line = ""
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
            label = ""
    label = re.sub(r"\((r|tm)\)|\bcpu\b|\bprocessor\b|\b\d+-core\b|@.*$", " ", label, flags=re.IGNORECASE)
    slug = re.sub(r"[^a-z0-9.]+", "-", label.lower()).strip("-.")[:64]
    return slug if MACHINE_ID_PATTERN.fullmatch(slug) else None


def machine_check(resolved: settings.Settings, run: Runner) -> ToolCheck:
    machine_id = resolved.machine_id
    where = (f'set "machine_id" in {resolved.config_path}' if resolved.config_path else 'set "machine_id"') \
        + " (docs/getting-started.md, Settings)"
    if machine_id is None:
        suggestion = suggest_machine_id(run)
        hint = f" (suggested: {suggestion})" if suggestion else ""
        return _check("machine", "warn", f"no machine label{hint}; results from different machines won't be told apart",
                      f"Pass --machine-id ID to run_task and run_suite, or {where}.", suggestion=suggestion)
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
) -> dict[str, Any]:
    """Run every check and return the doctor document (the --json output)."""
    environ = os.environ if environ is None else environ
    run = run or _run
    checks = [platform_check(system if system is not None else platform.system(),
                             release if release is not None else platform.release())]
    tools = check_tools(REPO_ROOT, which=which, probe=probe, environ=environ, home=home)
    checks.extend(_with_versions(list(tools.checks), tools.python_version, run))
    resolved, config = _resolve_settings(args, environ)
    checks.append(config)
    endpoint, model = server_checks(resolved, environ, get_json or http_get_json)
    checks.extend(endpoint)
    checks.append(machine_check(resolved, run))
    sources = dict(resolved.sources)
    if model and resolved.model is None:
        sources["model"] = "detected"
    values = {**{name: getattr(resolved, name) for name in settings.FIELDS}, "model": model or resolved.model}
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": not any(check.status == "fail" for check in checks),
        "checks": [check.as_dict() for check in checks],
        "settings": {name: {"value": values[name], "source": sources.get(name, "default")}
                     for name in settings.FIELDS},
        "config_path": resolved.config_path,
        "launcher_python": sys.executable,
    }


def render_text(document: Mapping[str, Any]) -> str:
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
    if failures:
        noun = "problem" if failures == 1 else "problems"
        lines.append(f"{failures} {noun}. Fix {'it' if failures == 1 else 'them'} and run ./localgauge doctor again.")
    elif warnings:
        lines.append(f"No problems; {warnings} warning{'s' if warnings != 1 else ''}. Runs can start.")
    else:
        lines.append("All checks passed. Runs can start.")
    return "\n".join(lines)


def main(arguments: list[str] | None = None, **checks: Any) -> int:
    """Run doctor; ``checks`` passes stand-ins for tests through to ``run_doctor``."""
    args = parser().parse_args(arguments)
    document = run_doctor(args, **checks)
    if args.json:
        print(json.dumps(document, indent=2))
    else:
        print(render_text(document))
    return 0 if document["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
