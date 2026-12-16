"""Build an isolated Pi agent directory from checked-in templates."""

import json
import os
from pathlib import Path
from typing import Any

_MANAGED_FILES = {"models.json", "settings.json"}
_PI_CREATED_FILES = {"auth.json", "models-store.json", "trust.json"}
_ALLOWED_FILES = _MANAGED_FILES | _PI_CREATED_FILES


def extract_max_tokens(models: dict[str, Any]) -> int:
    """Read the configured output limit for the pi-local provider model."""
    provider = (models.get("providers") or {}).get("local-llama") or {}
    model_list = provider.get("models") or []
    value = model_list[0].get("maxTokens") if model_list and isinstance(model_list[0], dict) else None
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError("pi-local profile did not report a positive integer maxTokens")
    return value


def extract_n_ctx(props: dict[str, Any]) -> int:
    """Read llama.cpp's live context size from a /props response."""
    value = props.get("n_ctx")
    if value is None:
        value = (props.get("default_generation_settings") or {}).get("n_ctx")
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError("server /props did not report a positive integer n_ctx")
    return value


def generate_agent_dir(
    template_dir: Path,
    agent_dir: Path,
    *,
    base_url: str,
    model: str,
    context_window: int,
    max_tokens: int = 8192,
    sampling_params: dict[str, Any] | None = None,
    api: str = "openai-completions",
) -> None:
    """Render the profile templates into a dedicated Pi agent directory."""
    if context_window <= 0:
        raise ValueError("context_window must be positive")
    if max_tokens <= 0:
        raise ValueError("max_tokens must be positive")

    substitutions = {
        "__BASE_URL__": base_url,
        "__MODEL__": model,
        '"__CONTEXT_WINDOW__"': str(context_window),
    }
    rendered: dict[str, str] = {}
    for name in sorted(_MANAGED_FILES):
        text = (template_dir / f"{name}.template").read_text()
        for old, new in substitutions.items():
            text = text.replace(old, new)
        document = json.loads(text)
        if name == "models.json":
            provider = document["providers"]["local-llama"]
            if api != provider["api"]:
                # The compatibility switches describe Chat Completions servers.
                provider["api"] = api
                del provider["compat"]
            model = provider["models"][0]
            model["maxTokens"] = max_tokens
            if sampling_params:
                model["samplingParams"] = dict(sampling_params)
        rendered[name] = json.dumps(document, indent=2, sort_keys=True) + "\n"

    protected_dirs = {Path.home() / ".pi" / "agent"}
    if active_dir := os.environ.get("PI_CODING_AGENT_DIR"):
        protected_dirs.add(Path(active_dir).expanduser())
    resolved_agent_dir = agent_dir.expanduser().resolve(strict=False)
    if any(resolved_agent_dir == protected.expanduser().resolve(strict=False) for protected in protected_dirs):
        raise RuntimeError(f"refusing to overwrite normal Pi agent directory: {resolved_agent_dir}")

    linked_ancestors = sorted(str(path) for path in (agent_dir, *agent_dir.parents) if path.is_symlink())
    if linked_ancestors:
        raise RuntimeError(f"refusing symlinked agent directory path: {linked_ancestors}")
    agent_dir.mkdir(parents=True, exist_ok=True)
    entries = list(agent_dir.iterdir())
    symlinks = sorted(path.name for path in entries if path.is_symlink())
    if symlinks:
        raise RuntimeError(f"refusing to write through symlinks in {agent_dir}: {symlinks}")
    unexpected = {path.name for path in entries} - _ALLOWED_FILES
    if unexpected:
        raise RuntimeError(f"refusing to alter non-profile files in {agent_dir}: {sorted(unexpected)}")
    for name, text in rendered.items():
        (agent_dir / name).write_text(text)
