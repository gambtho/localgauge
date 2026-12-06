"""Load version 1 manifests for the built-in hybrid routes."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import MappingProxyType
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
ROUTES_DIR = Path(__file__).resolve().parent / "routes"
_CONTRACTS = {
    "plan-implement": ("A", ("planner", "executor")),
    "implement-review-fix": ("B", ("executor", "reviewer", "executor")),
    "implement": ("implement", ("executor",)),
}
_ALIASES = {mode: route_id for route_id, (mode, _) in _CONTRACTS.items() if mode != route_id}
ROUTE_SELECTORS = (*_ALIASES, *_CONTRACTS)
HOSTED_EXECUTOR_PROFILE = "pi-hosted-executor"
HOSTED_EXECUTOR_MODEL = "localgauge-responses/example-model"
_HOSTED_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_PUBLIC_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,191}")
MAX_REQUESTS = 2**53 - 1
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
class ExternalTarget:
    model: str
    max_requests: int
    public_alias: str | None


@dataclass(frozen=True)
class ExternalApproval:
    sha256: str
    target: ExternalTarget

    def provenance(self) -> dict[str, str | None]:
        return {"sha256": self.sha256, "public_alias": self.target.public_alias}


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
    external_approval: ExternalApproval | None = None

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


def _request_cap(value: Any, field: str) -> int:
    # JSON Schema's integer type includes exact integral decimals and exponents.
    if type(value) is Decimal and 1 <= value <= MAX_REQUESTS and value == value.to_integral_value():
        return int(value)
    if type(value) is not int or not 1 <= value <= MAX_REQUESTS:
        raise ValueError(f"{field} must be an integer from 1 to {MAX_REQUESTS}")
    return value


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate field: {key}")
        result[key] = value
    return result


def _external_approval(model: Any) -> ExternalApproval | None:
    filename = os.environ.get("LOCALGAUGE_APPROVED_TARGETS")
    if filename is None:
        return None
    try:
        path = Path(filename)
        resolved = path.resolve(strict=True)
        if not path.is_absolute() or path.is_relative_to(REPO_ROOT) or resolved.is_relative_to(REPO_ROOT):
            raise ValueError
        if not resolved.is_file():
            raise ValueError
        raw = resolved.read_bytes()
        entries = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
        if not isinstance(entries, list) or not entries:
            raise ValueError
        targets: dict[str, ExternalTarget] = {}
        aliases: set[str] = set()
        for entry in entries:
            fields = {"role", "profile", "model", "max_requests"}
            if isinstance(entry, dict) and "public_alias" in entry:
                fields.add("public_alias")
            item = _object(entry, "approved target", fields)
            if item["role"] != "executor" or item["profile"] != HOSTED_EXECUTOR_PROFILE:
                raise ValueError
            name = item["model"]
            if not isinstance(name, str) or not _HOSTED_MODEL.fullmatch(name) or name == HOSTED_EXECUTOR_MODEL or name in targets:
                raise ValueError
            cap = _positive_int(item["max_requests"], "max_requests")
            if cap > MAX_REQUESTS:
                raise ValueError
            alias = item.get("public_alias")
            if "public_alias" in item:
                if not isinstance(alias, str) or not _PUBLIC_ALIAS.fullmatch(alias) or alias.casefold() in aliases:
                    raise ValueError
                aliases.add(alias.casefold())
            targets[name] = ExternalTarget(name, cap, alias)
        # Don't let aliases expose any of the private model IDs listed in this file.
        if any(name.split("/", 1)[1].casefold() in alias for name in targets for alias in aliases):
            raise ValueError
        target = targets.get(model) if isinstance(model, str) else None
        return ExternalApproval(hashlib.sha256(raw).hexdigest(), target) if target is not None else None
    except (OSError, ValueError, RuntimeError):
        raise ValueError("LOCALGAUGE_APPROVED_TARGETS must name a valid approval file outside the checkout") from None


def _load_role(value: Any, name: str, approval: ExternalApproval | None) -> RouteRole:
    field = f"roles.{name}"
    executor = name == "executor"
    fields = value if isinstance(value, dict) else {}
    hosted_executor = executor and fields.get("profile") == HOSTED_EXECUTOR_PROFILE
    required = {"profile", "model", "tool_mode", "timeout_seconds"}
    target = _TARGETS[name]
    if executor:
        required.add("max_tokens")
    if hosted_executor:
        approved = approval.target if approval else None
        target = (HOSTED_EXECUTOR_PROFILE, approved.model if approved else HOSTED_EXECUTOR_MODEL, "sandboxed")
        required.update({"credential_ref", "max_requests"})
    elif not executor and "max_requests" in fields:
        required.add("max_requests")
    role = _object(value, field, required)
    for key, expected in zip(("profile", "model", "tool_mode"), target, strict=True):
        if role[key] != expected:
            raise ValueError(f"{field}.{key} must be {expected}")
    if hosted_executor and not valid_credential_ref(role["credential_ref"]):
        raise ValueError(f"{field}.credential_ref must be a short ref: label")
    return RouteRole(
        profile=role["profile"],
        model=role["model"],
        tool_mode=role["tool_mode"],
        timeout_seconds=_positive_int(role["timeout_seconds"], f"{field}.timeout_seconds"),
        max_tokens=_positive_int(role["max_tokens"], f"{field}.max_tokens") if executor else None,
        max_requests=_request_cap(role["max_requests"], f"{field}.max_requests") if "max_requests" in role else None,
        credential_ref=role.get("credential_ref"),
    )


def load_route(path: Path) -> Route:
    """Read a route, rejecting fields or execution shapes this runner cannot honor."""
    try:
        manifest = path.read_bytes()
        value = json.loads(manifest.decode("utf-8"), object_pairs_hook=_unique_keys, parse_float=Decimal)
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
        raw_roles = _object(route["roles"], "roles", set(order))
        executor = raw_roles["executor"]
        approval = None
        if isinstance(executor, dict) and executor.get("profile") == HOSTED_EXECUTOR_PROFILE:
            approval = _external_approval(executor.get("model"))
        roles = {name: _load_role(role, name, approval) for name, role in raw_roles.items()}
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
            hosted_request_budget=_request_cap(route["hosted_request_budget"], "hosted_request_budget"),
            external_approval=approval,
        )
    except InvalidOperation:
        raise ValueError(f"route {path}: invalid JSON number") from None
    except (OSError, ValueError) as error:
        raise ValueError(f"route {path}: {error}") from error


def load_builtin_route(selector: str) -> Route:
    if selector not in ROUTE_SELECTORS:
        raise ValueError(f"mode must be one of: {', '.join(ROUTE_SELECTORS)}")
    route_id = _ALIASES.get(selector, selector)
    return load_route(ROUTES_DIR / f"{route_id}.json")
