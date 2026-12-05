#!/usr/bin/env python3
"""Generate the isolated pi-local agent directory from the live server."""

import argparse
import os
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit, urlunsplit

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from bench.http import get_json, validate_endpoint_transport
from bench.profile import extract_n_ctx, generate_agent_dir


def props_url(base_url: str) -> str:
    parsed = urlsplit(base_url.rstrip("/"))
    path = parsed.path.removesuffix("/v1")
    return urlunsplit((parsed.scheme, parsed.netloc, path.rstrip("/") + "/props", "", ""))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--agent-dir", type=Path, required=True)
    parser.add_argument("--context-window", type=int, help="Override /props for endpoints without it")
    parser.add_argument("--max-tokens", type=int, default=8192, help="Override the Pi model output cap")
    args = parser.parse_args()
    validate_endpoint_transport(args.base_url, os.environ.get("PI_BENCH_API_KEY"))

    if args.context_window is not None:
        context_window = args.context_window
    else:
        try:
            props = get_json(
                props_url(args.base_url),
                timeout=10,
                api_key=os.environ.get("PI_BENCH_API_KEY"),
            )
        except (OSError, URLError, TimeoutError) as error:
            parser.error(f"cannot read live server /props: {error}")
        context_window = extract_n_ctx(props)

    generate_agent_dir(
        Path(__file__).resolve().parent / "templates",
        args.agent_dir,
        base_url=args.base_url,
        model=args.model,
        context_window=context_window,
        max_tokens=args.max_tokens,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
