"""The opt-in ``compare-1`` profile: the same harness and limits for local and hosted models.

Only the provider block of Pi's configuration differs between models: the model
id, the API it speaks, and the model's own sampling and reasoning effort.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from bench.serving import HostedAdapter, ServingAdapter

NAME = "compare-1"
PI_VERSION = "1.10.0"
MAX_CONTEXT = 131_072
MAX_TOKENS = 32_768
TIMEOUT_SECONDS = 1_800
LOCAL = "local"
APIS = {LOCAL: "openai-completions", "hosted-chat": "openai-completions", "hosted-responses": "openai-responses"}
# Output limits and reasoning effort have their own settings, so they can't also be given as sampling.
SAMPLING_FIELDS = frozenset({
    "temperature", "top_p", "top_k", "min_p", "typical_p", "seed", "repeat_penalty", "repetition_penalty",
    "presence_penalty", "frequency_penalty", "chat_template_kwargs",
})


@dataclass(frozen=True)
class CompareProfile:
    endpoint: str
    sampling: Mapping[str, Any]
    reasoning_effort: str | None = None
    route: str | None = None

    @property
    def hosted(self) -> bool:
        return self.endpoint != LOCAL

    @property
    def api(self) -> str:
        return APIS[self.endpoint]

    @property
    def adapter(self) -> ServingAdapter | None:
        """The hosted adapter, or None for the local server's usual one."""
        return HostedAdapter(api=self.api, route=self.route) if self.hosted else None

    @property
    def request_settings(self) -> dict[str, Any]:
        """Sampling and effort in the form this API expects."""
        if self.reasoning_effort is None:
            return dict(self.sampling)
        if self.api == "openai-responses":
            return {**self.sampling, "reasoning": {"effort": self.reasoning_effort, "summary": "auto"}}
        return {**self.sampling, "reasoning_effort": self.reasoning_effort}

    @property
    def identity(self) -> dict[str, Any]:
        """The choices a resumed suite must repeat."""
        return {
            "profile": NAME,
            "endpoint": self.endpoint,
            "route": self.route,
            "sampling": dict(self.sampling),
            "reasoning_effort": self.reasoning_effort,
        }

    def comparison(self, *, pi_version: str | None, served_context_window: int) -> dict[str, Any]:
        """Say whether the record may enter a comparison, and why not."""
        reasons = []
        if pi_version != PI_VERSION:
            reasons.append(f"Pi {pi_version or 'of unknown version'} ran; {NAME} needs Pi {PI_VERSION}")
        return {
            "profile": NAME,
            "eligible": not reasons,
            "ineligible_reasons": reasons,
            "endpoint": self.endpoint,
            "served_context_window": served_context_window,
            "sampling": dict(self.sampling),
            "reasoning_effort": self.reasoning_effort,
        }


def suite_comparison(documents: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """A suite can be compared only if every result in it can; None when it didn't use the profile."""
    rows = [row for document in documents if (row := document.get("comparison"))]
    if not rows:
        return None
    reasons = list(dict.fromkeys(reason for row in rows for reason in row["ineligible_reasons"]))
    return {**rows[0], "eligible": not reasons, "ineligible_reasons": reasons}


def context_window(served: int) -> int:
    return min(served, MAX_CONTEXT)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group(f"matched comparison ({NAME})")
    group.add_argument("--profile", choices=(NAME,), help="Run every model with the same harness and limits")
    group.add_argument("--endpoint", choices=tuple(APIS), help="What serves the model (default: local)")
    group.add_argument("--route", help="Name for the hosted provider route, saved in the record")
    group.add_argument("--sampling", help="The vendor's recommended sampling as JSON; {} sends none")
    group.add_argument("--reasoning-effort", help="The one reasoning effort used for this model")


def from_args(args: argparse.Namespace) -> CompareProfile | None:
    """Check the profile's flags before any default fills them, then set the profile's limits on ``args``."""
    if args.profile is None:
        given = [flag for flag in ("endpoint", "route", "sampling", "reasoning_effort") if getattr(args, flag) is not None]
        if given:
            raise ValueError(f"--{given[0].replace('_', '-')} needs --profile {NAME}")
        return None
    for name, required in (("max_tokens", MAX_TOKENS), ("timeout_seconds", TIMEOUT_SECONDS)):
        if name in getattr(args, "limits_given", ()) and getattr(args, name) != required:
            raise ValueError(f"--{name.replace('_', '-')} is always {required} under {NAME}")
    endpoint = args.endpoint or LOCAL
    needed = ["sampling"]
    if endpoint != LOCAL:
        # The settings file describes the local server, so nothing about a hosted one may come from it.
        needed += ["base_url", "model", "context_window", "route"]
    if APIS[endpoint] == "openai-responses":
        # Pi would otherwise send its own default effort.
        needed.append("reasoning_effort")
    for name in needed:
        if getattr(args, name) is None:
            raise ValueError(f"--profile {NAME} with a {endpoint} endpoint needs --{name.replace('_', '-')}")
    try:
        sampling = json.loads(args.sampling)
    except json.JSONDecodeError as error:
        raise ValueError(f"--sampling is not valid JSON: {error.msg}") from error
    if not isinstance(sampling, dict):
        raise ValueError("--sampling must be a JSON object")
    if unknown := sorted(sampling.keys() - SAMPLING_FIELDS):
        raise ValueError(f"--sampling can't set {', '.join(unknown)}")
    args.max_tokens = MAX_TOKENS
    args.timeout_seconds = TIMEOUT_SECONDS
    return CompareProfile(endpoint, sampling, args.reasoning_effort, args.route)
