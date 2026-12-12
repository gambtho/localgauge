"""Summary job: summarise long developer text and score the summaries blind.

The job gives a model one failed CI log or one merged pull-request diff and asks for a short summary
that a coding agent can act on. A hosted scorer then rates each summary on its own, without the
model name, against the same input. The prompts, rubric and pass bar below were fixed before the
first run; change them only for a new, separately reported run.

Subcommands:
    prepare   fetch the inputs named in a manifest with ``gh`` and write one prompt file per input
    generate  send every prompt to one OpenAI-style endpoint (streaming) and save the outputs
    score     score saved outputs blind, one output per call, in a shuffled order
    report    count acceptable outputs and apply the pass bar
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

TRUNCATE_LIMIT = 40_000
TRUNCATE_HEAD = 10_000
TRUNCATE_TAIL = 30_000
DROPPED_DIFF_PREFIXES = ("a/results/", "a/docs/charts/", "a/docs/screenshots/")
CRITERIA = ("accuracy", "coverage", "agent_use", "brevity")
SHUFFLE_SEED = 20261211
EXPECTED_INPUTS = 15
API_KEY_ENV = "LOCALGAUGE_SUMMARY_API_KEY"

LOG_PROMPT = """Summarise this failed CI log for a coding agent that has to fix the failure.
Say what failed (each failing job, step or test), the likely cause, and the file or test to look at first.
Use only what the log shows. If the log does not show the cause, say so. Do not invent files or tests.
A long log may be cut in the middle; a marker line shows where.
Use plain short sentences, at most 200 words. Output only the summary.

Log:
```text
{input}
```"""

DIFF_PROMPT = """Summarise this pull request diff for a coding agent that will review it.
Say what changed and why, as far as the diff shows, and what a reviewer should check.
Use only what the diff shows. Do not invent files, tests or results.
A long diff may be cut in the middle; a marker line shows where.
Use plain short sentences, at most 200 words. Output only the summary.

Title: {title}

Diff:
```diff
{input}
```"""

SCORE_PROMPT = """You are scoring one summary of developer text. Judge it only against the input below.
The summary was written for a coding agent from this task:

<<<TASK
{task}
TASK>>>

Score each criterion from 1 to 5:
1. accuracy: every claim is supported by the input. 5 = none unsupported; 3 = one minor unsupported claim; 1 = wrong cause or invented content.
2. coverage: logs: every failing job, step or test and its cause; diffs: every main change and its purpose. 5 = all; 3 = misses one main item; 1 = misses most.
3. agent_use: an agent could act on it: it names the file or test to look at (logs) or specific things to check (diffs), correctly. 5 = specific and correct; 1 = nothing actionable.
4. brevity: short, no filler or repetition, within about 200 words. 5 = tight; 1 = padded or far over.

critical_error is true when the summary has any of these:
- logs: a wrong root cause, an invented file or test, or a missed failure (a failing test or step the log shows that the summary omits or calls passing). Noise that does not fail the run (for example tracebacks from tests that still pass) named as the cause counts as a wrong root cause.
- diffs: an invented file or test, or a wrong account of what the main change does.
An empty summary scores 1 on every criterion and has critical_error true.

Reply with JSON only:
{{"accuracy": n, "coverage": n, "agent_use": n, "brevity": n, "critical_error": true|false, "critical_reason": "..."}}

Candidate summary:
<<<SUMMARY
{candidate}
SUMMARY>>>"""


def truncate(text: str, limit: int = TRUNCATE_LIMIT, head: int = TRUNCATE_HEAD, tail: int = TRUNCATE_TAIL) -> str:
    """Apply the one truncation rule: keep the head and tail of an over-long input."""
    if len(text) <= limit:
        return text
    cut = len(text) - head - tail
    return text[:head] + f"\n[... {cut} characters cut ...]\n" + text[-tail:]


def filter_diff(raw: str) -> str:
    """Drop generated result data, charts and screenshots from a unified git diff."""
    sections = re.split(r"(?=^diff --git )", raw, flags=re.M)
    kept = [
        section
        for section in sections
        if section and not any(section.startswith(f"diff --git {prefix}") for prefix in DROPPED_DIFF_PREFIXES)
    ]
    return "".join(kept)


def build_prompt(kind: str, text: str, title: str | None = None) -> str:
    """Return the fixed task prompt for one input."""
    if kind == "log":
        return LOG_PROMPT.replace("{input}", truncate(text))
    if kind == "diff":
        return DIFF_PROMPT.replace("{title}", title or "").replace("{input}", truncate(filter_diff(text)))
    raise ValueError(f"unknown input kind: {kind}")


def build_score_prompt(task: str, candidate: str) -> str:
    values = {"task": task, "candidate": candidate}
    # One pass, so braces inside the input or the summary are never substituted again.
    template = SCORE_PROMPT.replace("{{", "{").replace("}}", "}")
    return re.sub(r"\{(task|candidate)\}", lambda match: values[match.group(1)], template)


def parse_scores(text: str) -> dict:
    """Parse the scorer's JSON reply; raise ValueError when it is incomplete or out of range."""
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError("no JSON object in scorer reply")
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid JSON in scorer reply: {error}") from error
    scores: dict = {}
    for key in CRITERIA:
        value = data.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5:
            raise ValueError(f"{key} must be an integer from 1 to 5")
        scores[key] = value
    if not isinstance(data.get("critical_error"), bool):
        raise ValueError("critical_error must be true or false")
    scores["critical_error"] = data["critical_error"]
    reason = data.get("critical_reason", "")
    scores["critical_reason"] = reason if isinstance(reason, str) else str(reason)
    return scores


def total(scores: dict) -> int:
    return sum(scores[key] for key in CRITERIA)


def acceptable(scores: dict) -> bool:
    """One output is acceptable at total >= 15/20, accuracy >= 4 and no critical error."""
    return total(scores) >= 15 and scores["accuracy"] >= 4 and not scores["critical_error"]


def passes_bar(acceptable_count: int, calibration_count: int, minimum: int = 12, margin: int = 2) -> bool:
    """The pass bar: at least 12 of 15 acceptable and within 2 of the hosted calibration model."""
    return acceptable_count >= minimum and acceptable_count >= calibration_count - margin


def read_chat_stream(lines) -> dict:
    """Collect text, finish reason, usage and timings from a Chat Completions event stream."""
    result: dict = {"text": "", "finish_reason": None, "usage": None, "timings": None}
    parts: list[str] = []
    for line in lines:
        if isinstance(line, bytes):
            line = line.decode("utf-8")
        line = line.rstrip("\r\n")
        if not line.startswith("data:"):
            continue
        payload = line[len("data:"):].strip()
        if payload == "[DONE]":
            break
        try:
            chunk = json.loads(payload)
        except json.JSONDecodeError as error:
            raise ValueError(f"invalid stream payload: {error}") from error
        if chunk.get("error") is not None:
            raise ValueError(f"stream error event: {chunk['error']}")
        choices = chunk.get("choices") or []
        if choices:
            content = (choices[0].get("delta") or {}).get("content")
            if isinstance(content, str) and content:
                parts.append(content)
            if choices[0].get("finish_reason") is not None:
                result["finish_reason"] = choices[0]["finish_reason"]
        for key in ("usage", "timings"):
            if chunk.get(key) is not None:
                result[key] = chunk[key]
    if result["finish_reason"] is None:
        raise ValueError("stream ended before a finish reason")
    result["text"] = "".join(parts)
    return result


def stream_chat(base_url: str, model: str, prompt: str, *, max_tokens: int, timeout: float = 3600,
                thinking_off: bool = False, api_key: str | None = None) -> dict:
    """Send one streaming chat request and return the collected reply with its wall time.

    The bearer token comes from ``api_key`` or the LOCALGAUGE_SUMMARY_API_KEY environment variable.
    Local llama-server endpoints and the desktop gateway need none.
    """
    if api_key is None:
        api_key = os.environ.get(API_KEY_ENV, "none")
    body: dict = {
        "model": model,
        "temperature": 0,
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": [{"role": "user", "content": prompt}],
    }
    if thinking_off:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    request = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    started = time.monotonic()
    with urllib.request.urlopen(request, timeout=timeout) as response:
        reply = read_chat_stream(response)
    reply["wall_seconds"] = round(time.monotonic() - started, 3)
    return reply


def _write_json(target: Path, record: dict) -> None:
    """Write a record in one rename, so an interrupted run never leaves a half-written file."""
    partial = target.with_name(target.name + ".partial")
    partial.write_text(json.dumps(record, indent=1))
    partial.replace(target)


def _done(target: Path, key: str) -> bool:
    """A record counts as done only when it parses and holds a success marker; failures are retried."""
    try:
        return bool(json.loads(target.read_text()).get(key))
    except (OSError, ValueError):
        return False


def _gh(arguments: list[str], repo: str) -> str:
    return subprocess.run(["gh", *arguments, "-R", repo], check=True, capture_output=True, text=True).stdout


def _gh_api(path: str, *options: str) -> str:
    """Call ``gh api``, which takes the repository in the path and has no -R option."""
    return subprocess.run(["gh", "api", path, *options], check=True, capture_output=True, text=True).stdout


def _file_set(text: str) -> set[tuple[str, str, str]]:
    """Turn tab-separated ``filename<TAB>status<TAB>sha`` lines into a set of tuples."""
    return {tuple(line.split("\t")) for line in text.splitlines() if line}


def _pr_diff(repo: str, pr: str) -> tuple[str, str]:
    """Fetch a PR diff, falling back to the squash-merge commit diff when GitHub refuses it.

    GitHub refuses diffs over 20,000 lines: ``gh pr diff`` then exits non-zero with "too_large"
    in stderr. Only in that case, fetch the merge commit oid and its diff via the API. The merge
    commit diff equals the PR diff only for a squash merge, so the commit is checked first: it must
    have exactly one parent, its stats must equal the PR's additions and deletions, and its set of
    (filename, status, sha) entries must equal the PR's and be non-empty. Any other gh error is
    re-raised.
    """
    try:
        return _gh(["pr", "diff", str(pr)], repo), "pr"
    except subprocess.CalledProcessError as error:
        if "too_large" not in (error.stderr or ""):
            raise
    oid = _gh(["pr", "view", str(pr), "--json", "mergeCommit", "-q", ".mergeCommit.oid"], repo).strip()
    commit = json.loads(_gh_api(f"repos/{repo}/commits/{oid}"))
    pr_stats = json.loads(_gh(["pr", "view", str(pr), "--json", "additions,deletions"], repo))
    commit_stats = commit.get("stats") or {}
    pr_files = _file_set(_gh_api(f"repos/{repo}/pulls/{pr}/files", "--paginate", "--jq",
                                 ".[]|[.filename,.status,.sha]|@tsv"))
    commit_files = _file_set(_gh_api(f"repos/{repo}/commits/{oid}", "--paginate", "--jq",
                                     ".files[]|[.filename,.status,.sha]|@tsv"))
    if (len(commit.get("parents") or []) != 1
            or commit_stats.get("additions") != pr_stats.get("additions")
            or commit_stats.get("deletions") != pr_stats.get("deletions")
            or not pr_files or pr_files != commit_files):
        raise ValueError(f"merge commit {oid} does not match PR {pr}")
    return _gh_api(f"repos/{repo}/commits/{oid}", "-H", "Accept: application/vnd.github.diff"), "merge_commit"


def prepare(manifest: dict, out_dir: Path) -> list[str]:
    """Fetch each input with gh and write <id>.json holding its kind and fixed task prompt."""
    out_dir.mkdir(parents=True, exist_ok=True)
    repo = manifest["repo"]
    written = []
    for item in manifest["inputs"]:
        if item["kind"] == "log":
            raw = _gh(["run", "view", str(item["run"]), "--log-failed"], repo)
            prompt = build_prompt("log", raw)
            record = {"id": item["id"], "kind": item["kind"], "raw_chars": len(raw), "prompt": prompt}
        else:
            raw, diff_source = _pr_diff(repo, str(item["pr"]))
            title = _gh(["pr", "view", str(item["pr"]), "--json", "title", "-q", ".title"], repo).strip()
            prompt = build_prompt("diff", raw, title)
            record = {"id": item["id"], "kind": item["kind"], "raw_chars": len(raw), "prompt": prompt,
                      "diff_source": diff_source}
        _write_json(out_dir / f"{item['id']}.json", record)
        written.append(item["id"])
    return written


def load_prompts(prompts_dir: Path) -> list[dict]:
    return [json.loads(path.read_text()) for path in sorted(prompts_dir.glob("*.json"))]


def generate(prompts_dir: Path, out_dir: Path, base_url: str, model: str, *, max_tokens: int = 1024,
             thinking_off: bool = False, chat=stream_chat) -> None:
    """Generate one summary per prompt. A finished output is kept, so a rerun resumes; a failed one is retried.

    Use a fresh output folder for each model and prompt set: records are matched by input id only.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    for item in load_prompts(prompts_dir):
        target = out_dir / f"{item['id']}.json"
        if _done(target, "ok"):
            continue
        try:
            record = chat(base_url, model, item["prompt"], max_tokens=max_tokens, thinking_off=thinking_off)
            record["ok"] = True
        except Exception as error:  # a failed request is saved and scored as an empty summary
            record = {"ok": False, "text": "", "error": f"{type(error).__name__}: {error}"}
        record["id"] = item["id"]
        _write_json(target, record)
        print(item["id"], record.get("finish_reason"), record.get("wall_seconds"), flush=True)


def score(prompts_dir: Path, outputs_root: Path, labels: list[str], out_dir: Path, base_url: str, judge: str, *,
          seed: int = SHUFFLE_SEED, chat=stream_chat) -> None:
    """Score each saved output once, blind and shuffled; the label never reaches the scorer."""
    out_dir.mkdir(parents=True, exist_ok=True)
    prompts = {item["id"]: item for item in load_prompts(prompts_dir)}
    jobs = [(label, item_id) for label in labels for item_id in sorted(prompts)]
    random.Random(seed).shuffle(jobs)
    for label, item_id in jobs:
        target = out_dir / f"{label}--{item_id}.json"
        if _done(target, "scores"):
            continue
        output = json.loads((outputs_root / label / f"{item_id}.json").read_text())
        prompt = build_score_prompt(prompts[item_id]["prompt"], output.get("text") or "")
        record: dict = {"label": label, "id": item_id}
        for attempt in range(2):  # one retry; a second failure leaves the output unscored
            try:
                reply = chat(base_url, judge, prompt, max_tokens=800)
                record.update(scores=parse_scores(reply["text"]), raw=reply["text"], usage=reply.get("usage"))
                if "error" in record:
                    record["retry_error"] = record.pop("error")
                break
            except Exception as error:
                record["error"] = f"{type(error).__name__}: {error}"
        _write_json(target, record)
        print(label, item_id, record.get("scores") or record.get("error"), flush=True)


def report(scores_dir: Path, labels: list[str], calibration: str, expected: int = EXPECTED_INPUTS) -> dict:
    """Count acceptable outputs, critical errors and mean scores per label, and apply the bar.

    ``passes_bar`` is None (incomplete) unless both the label and the calibration have all
    ``expected`` outputs scored.
    """
    if calibration not in labels:
        raise ValueError(f"calibration label {calibration!r} must be one of the reported labels")
    summary: dict = {}
    for label in labels:
        rows = [json.loads(path.read_text()) for path in sorted(scores_dir.glob(f"{label}--*.json"))]
        scored = [row["scores"] for row in rows if "scores" in row]
        summary[label] = {
            "outputs": len(rows),
            "scored": len(scored),
            "acceptable": sum(acceptable(item) for item in scored),
            "critical_errors": sum(item["critical_error"] for item in scored),
            "mean_total": round(sum(total(item) for item in scored) / len(scored), 2) if scored else None,
            "mean": {key: round(sum(item[key] for item in scored) / len(scored), 2) for key in CRITERIA} if scored else {},
        }
    reference = summary[calibration]
    for row in summary.values():
        complete = row["scored"] == expected and reference["scored"] == expected
        row["passes_bar"] = passes_bar(row["acceptable"], reference["acceptable"]) if complete else None
    return summary


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    p_prepare = commands.add_parser("prepare")
    p_prepare.add_argument("--manifest", type=Path, required=True)
    p_prepare.add_argument("--out", type=Path, required=True)
    p_generate = commands.add_parser("generate")
    p_generate.add_argument("--prompts", type=Path, required=True)
    p_generate.add_argument("--out", type=Path, required=True)
    p_generate.add_argument("--base-url", required=True)
    p_generate.add_argument("--model", required=True)
    p_generate.add_argument("--max-tokens", type=int, default=1024)
    p_generate.add_argument("--thinking-off", action="store_true")
    p_score = commands.add_parser("score")
    p_score.add_argument("--prompts", type=Path, required=True)
    p_score.add_argument("--outputs", type=Path, required=True, help="folder holding one subfolder per label")
    p_score.add_argument("--labels", nargs="+", required=True)
    p_score.add_argument("--out", type=Path, required=True)
    p_score.add_argument("--base-url", required=True)
    p_score.add_argument("--judge", required=True)
    p_report = commands.add_parser("report")
    p_report.add_argument("--scores", type=Path, required=True)
    p_report.add_argument("--labels", nargs="+", required=True)
    p_report.add_argument("--calibration", required=True)
    p_report.add_argument("--expected", type=int, default=EXPECTED_INPUTS, help="inputs each label must have scored")
    options = parser.parse_args(arguments)
    if options.command == "prepare":
        prepare(json.loads(options.manifest.read_text()), options.out)
    elif options.command == "generate":
        generate(options.prompts, options.out, options.base_url, options.model, max_tokens=options.max_tokens,
                 thinking_off=options.thinking_off)
    elif options.command == "score":
        score(options.prompts, options.outputs, options.labels, options.out, options.base_url, options.judge)
    else:
        print(json.dumps(report(options.scores, options.labels, options.calibration, options.expected), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
