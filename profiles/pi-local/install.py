#!/usr/bin/env python3
"""Generate the isolated pi-local agent directory from the live server."""

import argparse
import json
import os
import sys
from pathlib import Path
from urllib.error import URLError

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from bench.http import get_json, model_url, validate_endpoint_transport
from bench.profile import extract_n_ctx, generate_agent_dir


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--agent-dir", type=Path, required=True)
    parser.add_argument("--context-window", type=int, help="Override /props for endpoints without it")
    parser.add_argument("--max-tokens", type=int, default=8192, help="Override the Pi model output cap")
    parser.add_argument("--api", choices=("openai-completions", "openai-responses"), default="openai-completions",
                        help="API the endpoint speaks")
    args = parser.parse_args()
    validate_endpoint_transport(args.base_url, os.environ.get("PI_BENCH_API_KEY"))

    if args.context_window is not None:
        context_window = args.context_window
    else:
        try:
            props = get_json(
                model_url(args.base_url, "/props", args.model),
                timeout=10,
                api_key=os.environ.get("PI_BENCH_API_KEY"),
            )
        except (OSError, URLError, TimeoutError) as error:
            parser.error(f"cannot read live server /props: {error}")
        context_window = extract_n_ctx(props)

    sampling_params = {}
    if encoded := os.environ.get("PI_LOCAL_SAMPLING_PARAMS"):
        try:
            sampling_params = json.loads(encoded)
        except json.JSONDecodeError as error:
            parser.error(f"PI_LOCAL_SAMPLING_PARAMS is not valid JSON: {error.msg}")
        if not isinstance(sampling_params, dict):
            parser.error("PI_LOCAL_SAMPLING_PARAMS must be a JSON object")

    generate_agent_dir(
        Path(__file__).resolve().parent / "templates",
        args.agent_dir,
        base_url=args.base_url,
        model=args.model,
        context_window=context_window,
        max_tokens=args.max_tokens,
        sampling_params=sampling_params,
        api=args.api,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
