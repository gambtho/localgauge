"""Resolve endpoint settings for the eval commands.

Each value comes from the first source that has it: the command-line flag, an
environment variable (where one exists), the user's settings file, what the
server reports, then the built-in default. The settings file is optional. Only
``localgauge doctor --write`` writes it, through ``update_config``. The file
names the environment variable that holds an API key; the key itself is read
only to authenticate model detection and is never stored or printed. That
variable belongs to the endpoint the file names: when ``--base-url`` points to
another origin, the file's key is not used unless ``--api-key-env`` names one.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from bench.http import get_json, same_origin, validate_api_key, validate_endpoint_transport
from bench.run import DEFAULT_MODEL

CONFIG_ENV = "LOCALGAUGE_CONFIG"
BUILTIN_BASE_URL = "http://127.0.0.1:8080/v1"
BUILTIN_MODEL = DEFAULT_MODEL
DETECT_TIMEOUT_SECONDS = 5

FIELDS = ("base_url", "model", "context_window", "api_key_env", "machine_id")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class SettingsError(ValueError):
    """The settings file or the server's model list can't be used as it is."""


def config_path(environ: Mapping[str, str] | None = None) -> Path:
    """Return the settings file path: LOCALGAUGE_CONFIG, else the XDG location."""
    environ = os.environ if environ is None else environ
    if override := environ.get(CONFIG_ENV):
        return Path(override)
    xdg = environ.get("XDG_CONFIG_HOME")
    if xdg and Path(xdg).is_absolute():
        return Path(xdg) / "localgauge" / "config.json"
    home = environ.get("HOME")
    return (Path(home) if home else Path.home()) / ".config" / "localgauge" / "config.json"


def load_config(path: Path) -> dict[str, Any]:
    """Read and check the settings file. A missing file reads as empty."""
    path = Path(path)
    try:
        text = path.read_text()
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise SettingsError(f"can't read settings file {path}: {error.strerror or error}") from error
    try:
        document = json.loads(text)
    except ValueError as error:
        raise SettingsError(f"settings file {path} is not valid JSON: {error}") from error

    def bad(message: str) -> SettingsError:
        return SettingsError(f"settings file {path}: {message}")

    if not isinstance(document, dict):
        raise bad("the top level must be a JSON object")
    version = document.get("schema_version", 1)
    if isinstance(version, bool) or version != 1:
        raise bad("schema_version must be 1")
    endpoint = document.get("endpoint")
    if endpoint is None:
        endpoint = {}
    if not isinstance(endpoint, dict):
        raise bad("endpoint must be a JSON object")
    for key in ("base_url", "model"):
        value = endpoint.get(key)
        if value is not None and (not isinstance(value, str) or not value):
            raise bad(f"endpoint.{key} must be a non-empty string or null")
    window = endpoint.get("context_window")
    if window is not None and (isinstance(window, bool) or not isinstance(window, int) or window < 1):
        raise bad("endpoint.context_window must be a positive integer or null")
    name = endpoint.get("api_key_env")
    if name is not None and (not isinstance(name, str) or not _ENV_NAME.fullmatch(name)):
        raise bad("endpoint.api_key_env must be the name of an environment variable, or null")
    machine_id = document.get("machine_id")
    if machine_id is not None and (not isinstance(machine_id, str) or not machine_id):
        raise bad("machine_id must be a non-empty string or null")
    return document


def pick(
    flag: Any,
    *,
    env: Any = None,
    config: Any = None,
    detected: Any = None,
    default: Any = None,
) -> tuple[Any, str]:
    """Return (value, source) for the first layer that has a value.

    ``detected`` may be a zero-argument callable; it runs only when no higher
    layer has a value, so detection costs nothing when a flag or file answers.
    """
    for source, value in (("flag", flag), ("env", env), ("config", config)):
        if value is not None:
            return value, source
    value = detected() if callable(detected) else detected
    if value is not None:
        return value, "detected"
    return default, "default"


def _model_ids(document: Any) -> list[str]:
    data = document.get("data") if isinstance(document, dict) else None
    if not isinstance(data, list):
        return []
    return [item["id"] for item in data if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]]


def detect_model(
    base_url: str,
    *,
    api_key: str | None = None,
    config_file: Path | None = None,
    fetch: Callable[..., Any] | None = None,
    withheld_key: tuple[str, str] | None = None,
) -> str | None:
    """Return the one model id the server lists.

    Returns None when the server doesn't answer; the run then fails at its
    usual health check. Raises SettingsError when the server answers with no
    usable id or with several, because picking one would be a guess.
    ``withheld_key`` is (variable, origin) for a configured key that was not
    sent because ``base_url`` is on another origin; if the server then refuses
    the request, the error says so instead of falling back to the default.
    """
    validate_endpoint_transport(base_url, api_key)
    fetch = fetch or get_json
    url = base_url.rstrip("/") + "/models"
    try:
        document = fetch(url, timeout=DETECT_TIMEOUT_SECONDS, api_key=api_key)
    except HTTPError as error:
        error.close()
        if withheld_key and not api_key and error.code in (401, 403):
            name, origin = withheld_key
            raise SettingsError(
                f"the server at {base_url} refused model detection without a key (HTTP {error.code}); "
                f"the key in {name} is only sent to {origin}, the endpoint in {config_file}. "
                f"Pass --api-key-env NAME, where NAME holds this server's key, or pass --model ID"
            ) from None
        return None
    except (URLError, OSError, TimeoutError, ValueError):
        return None
    ids = _model_ids(document)
    if len(ids) == 1:
        return ids[0]
    fix = "pass --model ID"
    if config_file is not None:
        fix += f", or set endpoint.model in {config_file}"
    if not ids:
        raise SettingsError(f"the server at {base_url} answered {url} without a model id; {fix}")
    raise SettingsError(f"the server at {base_url} lists {len(ids)} models ({', '.join(ids)}); {fix}")


def origin_text(url: str) -> str:
    """Return scheme://host[:port] for messages; never userinfo or path."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme.lower()}://{host}" + (f":{parts.port}" if parts.port else "")


def other_key_origin(document: Mapping[str, Any], base_url: str) -> str | None:
    """Return the origin of the file's key variable when it differs from ``base_url``'s, else None.

    The variable belongs to the file's endpoint, or to the built-in one when
    the file names none. None also means the file names no key variable.
    """
    endpoint = document.get("endpoint") or {}
    configured_url = endpoint.get("base_url") or BUILTIN_BASE_URL
    if endpoint.get("api_key_env") and not same_origin(base_url, configured_url):
        return origin_text(configured_url)
    return None


@dataclass(frozen=True)
class Settings:
    base_url: str
    model: str
    context_window: int | None
    api_key_env: str | None
    machine_id: str | None
    sources: dict[str, str] = field(default_factory=dict)
    config_path: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            **{name: getattr(self, name) for name in FIELDS},
            "sources": dict(self.sources),
            "config_path": self.config_path,
        }


def resolve(
    *,
    base_url: str | None = None,
    model: str | None = None,
    context_window: int | None = None,
    api_key_env: str | None = None,
    machine_id: str | None = None,
    environ: Mapping[str, str] | None = None,
    get_json: Callable[..., Any] | None = None,
    detect: bool = True,
) -> Settings:
    """Resolve every setting from flags, the settings file and the server.

    None of these fields has an environment variable of its own; the only one
    read here is LOCALGAUGE_CONFIG, which picks the settings file.
    """
    environ = os.environ if environ is None else environ
    path = config_path(environ)
    config = load_config(path)
    endpoint = config.get("endpoint") or {}
    sources: dict[str, str] = {}

    def choose(name: str, flag: Any, configured: Any, **layers: Any) -> Any:
        value, sources[name] = pick(flag, config=configured, **layers)
        return value

    resolved_url = choose("base_url", base_url, endpoint.get("base_url"), default=BUILTIN_BASE_URL)
    resolved_window = choose("context_window", context_window, endpoint.get("context_window"))
    # The file's key variable belongs to the file's endpoint (the built-in one
    # when the file names none). Another origin gets it only through a flag.
    configured_key_env = endpoint.get("api_key_env")
    withheld_key = None
    if api_key_env is None and (key_origin := other_key_origin(config, resolved_url)):
        withheld_key = (configured_key_env, key_origin)
        configured_key_env = None
    resolved_key_env = choose("api_key_env", api_key_env, configured_key_env)
    resolved_machine = choose("machine_id", machine_id, config.get("machine_id"))

    def detected() -> str | None:
        if not detect:
            return None
        api_key = None
        if resolved_key_env:
            api_key = validate_api_key(environ.get(resolved_key_env))
            if not api_key:
                raise SettingsError(f"API-key environment variable {resolved_key_env} is not set")
        return detect_model(resolved_url, api_key=api_key, config_file=path, fetch=get_json, withheld_key=withheld_key)

    resolved_model = choose("model", model, endpoint.get("model"), detected=detected, default=BUILTIN_MODEL)
    return Settings(
        base_url=resolved_url,
        model=resolved_model,
        context_window=resolved_window,
        api_key_env=resolved_key_env,
        machine_id=resolved_machine,
        sources=sources,
        config_path=str(path),
    )


def apply(
    args: Any,
    *,
    environ: Mapping[str, str] | None = None,
    get_json: Callable[..., Any] | None = None,
) -> Settings:
    """Fill the endpoint attributes a command left unset, and return the result."""
    resolved = resolve(
        **{name: getattr(args, name, None) for name in FIELDS},
        environ=environ,
        get_json=get_json,
    )
    for name in FIELDS:
        if getattr(args, name, None) is None:
            setattr(args, name, getattr(resolved, name))
    return resolved


def endpoint_key(resolved: Settings, environ: Mapping[str, str] | None = None) -> str | None:
    """Return the key for a resolved endpoint, or None when it names no key variable."""
    if not resolved.api_key_env:
        return None
    key = (os.environ if environ is None else environ).get(resolved.api_key_env)
    if not key:
        raise SettingsError(f"API-key environment variable {resolved.api_key_env} is not set")
    try:
        validate_api_key(key)
        validate_endpoint_transport(resolved.base_url, key)
    except ValueError as error:
        raise SettingsError(str(error)) from None
    return key


def server_problem(base_url: str, error: Exception) -> str:
    """Say why a check of the server at ``base_url`` failed. Never includes a key."""
    if isinstance(error, SettingsError):
        return str(error)
    if isinstance(error, HTTPError) and error.code in (401, 403):
        return (f"the server at {base_url} refused the request (HTTP {error.code}): check its API key, or name the "
                "variable that holds it with ./localgauge doctor --write --api-key-env NAME")
    return f"the server at {base_url} didn't answer"


def merge_config(document: Mapping[str, Any], changes: Mapping[str, Any]) -> dict[str, Any]:
    """Return ``document`` with ``changes`` laid over it; nested objects merge, unknown keys stay."""
    result = dict(document)
    for key, value in changes.items():
        if isinstance(value, Mapping) and isinstance(result.get(key), Mapping):
            result[key] = merge_config(result[key], value)
        else:
            result[key] = dict(value) if isinstance(value, Mapping) else value
    return result


def update_config(path: Path, changes: Mapping[str, Any]) -> dict[str, Any]:
    """Merge ``changes`` into the settings file and save it atomically with mode 0644.

    The new text goes to a temporary file in the same directory, which then
    replaces the old file in one rename, so a reader sees the old file or the
    new one, never part of either. Returns the saved document.
    """
    path = Path(os.path.realpath(path))
    document = merge_config(load_config(path), changes)
    text = json.dumps(document, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise
    return document
