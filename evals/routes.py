"""Load version 1 manifests for the built-in hybrid routes."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

ROUTES_DIR = Path(__file__).resolve().parent / "routes"
_CONTRACTS = {
    "plan-implement": ("A", ("planner", "executor")),
    "implement-review-fix": ("B", ("executor", "reviewer", "executor")),
}
_ALIASES = {mode: route_id for route_id, (mode, _) in _CONTRACTS.items()}
ROUTE_SELECTORS = (*_ALIASES, *_CONTRACTS)
HOSTED_EXECUTOR_PROFILE = "pi-hosted-executor"
HOSTED_EXECUTOR_MODEL = "localgauge-responses/example-model"
# Short labels, not addresses, filenames, or common key prefixes.
_CREDENTIAL_REF = re.compile(r"ref:(?!(?:sk|pk|key|token|ghp|gho|github|xoxb|akia)(?:-|$))[a-z]{2,12}(?:-[a-z]{2,10})?")


def valid_credential_ref(value: Any) -> bool:
    return isinstance(value, str) and _CREDENTIAL_REF.fullmatch(value) is not None

# A manifest selects settings, not new permissions to launch a model or profile.
_TARGETS = {
    "executor": ("pi-local", "caveman-so/caveling-2-mini-GGUF:Q4_K_M", "sandboxed"),
    "planner": ("pi-frontier", "github-copilot/gpt-6.1-sol", "none"),
    "reviewer": ("pi-frontier", "github-copilot/gpt-6.1-sol", "none"),
}


@dataclass(frozen=True)
class RouteRole:
    profile: str
    model: str
    tool_mode: str
    timeout_seconds: int
    max_tokens: int | None = None
    max_requests: int | None = None
    credential_ref: str | None = None

    @property
    def endpoint_class(self) -> str:
        return "local" if self.profile == "pi-local" else "hosted"


@dataclass(frozen=True)
class Route:
    id: str
    sha256: str
    mode: str
    order: tuple[str, ...]
    roles: Mapping[str, RouteRole]
    hosted_request_budget: int

    @property
    def steps(self) -> tuple[RouteRole, ...]:
        return tuple(self.roles[name] for name in self.order)


def _object(value: Any, field: str, required: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be an object")
    unknown = value.keys() - required
    if unknown:
        raise ValueError(f"{field} has unknown fields: {', '.join(sorted(unknown))}")
    missing = required - value.keys()
    if missing:
        raise ValueError(f"{field} is missing fields: {', '.join(sorted(missing))}")
    return value


def _positive_int(value: Any, field: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{field} must be a positive integer")
    return value


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate field: {key}")
        result[key] = value
    return result


def _load_role(value: Any, name: str) -> RouteRole:
    field = f"roles.{name}"
    executor = name == "executor"
    fields = value if isinstance(value, dict) else {}
    hosted_executor = executor and fields.get("profile") == HOSTED_EXECUTOR_PROFILE
    required = {"profile", "model", "tool_mode", "timeout_seconds"}
    target = _TARGETS[name]
    if executor:
        required.add("max_tokens")
    if hosted_executor:
        target = (HOSTED_EXECUTOR_PROFILE, HOSTED_EXECUTOR_MODEL, "sandboxed")
        required.update({"credential_ref", "max_requests"})
    elif not executor and "max_requests" in fields:
        required.add("max_requests")
    role = _object(value, field, required)
    for key, approved in zip(("profile", "model", "tool_mode"), target, strict=True):
        if role[key] != approved:
            raise ValueError(f"{field}.{key} must be {approved}")
    if hosted_executor and not valid_credential_ref(role["credential_ref"]):
        raise ValueError(f"{field}.credential_ref must be a short ref: label")
    return RouteRole(
        profile=role["profile"],
        model=role["model"],
        tool_mode=role["tool_mode"],
        timeout_seconds=_positive_int(role["timeout_seconds"], f"{field}.timeout_seconds"),
        max_tokens=_positive_int(role["max_tokens"], f"{field}.max_tokens") if executor else None,
        max_requests=_positive_int(role["max_requests"], f"{field}.max_requests") if "max_requests" in role else None,
        credential_ref=role.get("credential_ref"),
    )


def load_route(path: Path) -> Route:
    """Read a route, rejecting fields or execution shapes this runner cannot honor."""
    try:
        manifest = path.read_bytes()
        value = json.loads(manifest.decode("utf-8"), object_pairs_hook=_unique_keys)
        route = _object(value, "route", {"schema_version", "id", "order", "roles", "hosted_request_budget"})
        if type(route["schema_version"]) is not int or route["schema_version"] != 1:
            raise ValueError("schema_version must be 1")
        route_id = route["id"]
        if not isinstance(route_id, str) or route_id not in _CONTRACTS:
            raise ValueError(f"id must be one of: {', '.join(_CONTRACTS)}")
        if path.name != f"{route_id}.json":
            raise ValueError(f"filename must be {route_id}.json to match id")
        mode, expected_order = _CONTRACTS[route_id]
        if route["order"] != list(expected_order):
            raise ValueError(f"order for {route_id} must be {', '.join(expected_order)}")
        order = tuple(route["order"])
        roles = {name: _load_role(role, name) for name, role in _object(route["roles"], "roles", set(order)).items()}
        if roles["executor"].profile == HOSTED_EXECUTOR_PROFILE:
            for name, role in roles.items():
                if role.max_requests is None:
                    raise ValueError(f"roles.{name}.max_requests is required with a hosted executor")
        return Route(
            id=route_id,
            sha256=hashlib.sha256(manifest).hexdigest(),
            mode=mode,
            order=order,
            roles=MappingProxyType(roles),
            hosted_request_budget=_positive_int(route["hosted_request_budget"], "hosted_request_budget"),
        )
    except (OSError, ValueError) as error:
        raise ValueError(f"route {path}: {error}") from error


def load_builtin_route(selector: str) -> Route:
    if selector not in ROUTE_SELECTORS:
        raise ValueError(f"mode must be one of: {', '.join(ROUTE_SELECTORS)}")
    route_id = _ALIASES.get(selector, selector)
    return load_route(ROUTES_DIR / f"{route_id}.json")
