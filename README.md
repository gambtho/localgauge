# Localgauge

**Measure what a local coding model can really get done.**

Localgauge is an experimental, standard-library Python and shell harness for measuring local OpenAI-compatible models through both direct HTTP and a coding-agent workflow. It records inference timing, token and cache fields, sandboxed coding-task outcomes, tool failures, and independently verified test results.

It is for people evaluating a local model on hardware they own: model experimenters, [Pi coding-agent](https://github.com/earendil-works/pi) users, and researchers comparing endpoint overhead with useful coding work. In this document, Pi means the terminal coding-agent CLI, not Raspberry Pi hardware.

## Status

This is an experiment, not a benchmark certification.

**Measured now:** five-way direct/full-agent/lightweight-agent cold and warm inference; request-level timings and cache fields; ten seeded Polyglot coding tasks; a pinned real-task corpus; sandbox and path/privacy protections.

**Not yet validated:** broad model or hardware generalization, statistically robust task rankings, production worker delegation, or a single score that represents coding ability. Headline comparisons below are fixed samples from the linked evidence, not universal claims.

## How Localgauge differs

- [Aider Polyglot](https://github.com/Aider-AI/aider/tree/main/benchmark) supplies language repair exercises. Localgauge uses a pinned subset and records the Pi/endpoint path, per-request cache data, tool events, and separate acceptance verification.
- [SWE-bench](https://www.swebench.com/) evaluates real repository issues with patch verification. Localgauge currently keeps a smaller pinned corpus and focuses on local-agent overhead and repeated task evidence rather than leaderboard scale.
- [mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent) is a deliberately small agent loop. Localgauge measures Pi's full and reduced profiles instead of replacing Pi with another agent.
- [Harbor](https://github.com/harbor-framework/harbor) is a broader container evaluation framework with many datasets and agents. Localgauge remains a narrow, model-endpoint-oriented lab with checked-in runs.

These projects are prior art and useful companions, not targets Localgauge claims to replace.

## Layout

- `bench/` — five-way benchmark runner, metric parsers, and the Node fetch preload that captures Pi's inference requests.
- `profiles/pi-local/` — isolated, reduced Pi profile and wrapper.
- `evals/` — sandboxed coding-task runners and real-task manifests.
- `evals/tasks/go-bugfix-01/` — the small default fixture used by the quick start.
- `evals/tasks/polyglot/` — pinned Polyglot/Exercism fixture selection.
- `evals/tasks/real/` — pinned real-repository task manifests and patches.
- `results/` — generated JSON evidence and Markdown summaries.
- `docs/` — measurement notes and comparisons.
- `machines/` — facts for the reference measurement host.

## Prerequisites

Measured/tested configurations used:

- Python 3.14.3 and Python 3.13 in CI
- Node 26.5.0; Node 22 in CI
- Go 1.26.5
- Pi 1.6.1 for the checked-in measurements (Pi 1.7.0 for local project checks)
- llama.cpp 1.0.0-dev, build 12652 / commit `212c547fe`
- Bubblewrap (`bwrap`) 0.9.0 for sandboxed evaluation; sandboxing requires a Linux host with unprivileged user namespaces
- Bash and Git
- Go and Python/pytest for the checked-in fixtures (the Polyglot sample contains five Go and five Python tasks)

Install the Pi CLI with:

```bash
npm install -g --ignore-scripts @earendil-works/pi-coding-agent
```

Install Bubblewrap and the fixture compilers/runtimes with your Linux distribution's package manager. The Python runner uses only the standard library. The evaluated Pi profile and sandbox need Pi, Node, Bubblewrap, Go, Python, and pytest. GPU acceleration is optional for the benchmark client and is not required when targeting a remote OpenAI-compatible endpoint; the reference runs used an RTX 4060 Ti 16 GB. A missing `nvidia-smi` leaves GPU fields unavailable rather than stopping a run.

## Quick start

### 1. Run a reduced-profile prompt

```bash
profiles/pi-local/pi-local -p \
  "What is the difference between a Go slice and an array? Answer in three sentences."
```

The wrapper creates `~/.pi-local/agent` outside the normal Pi directory. It reads context size from a llama.cpp `/props` endpoint by default. Set `PI_LOCAL_BASE_URL`, `PI_LOCAL_MODEL`, `PI_LOCAL_AGENT_DIR`, or `PI_LOCAL_CONTEXT_WINDOW` when needed. The reduced profile keeps only `read`, `edit`, `write`, and `bash`; extensions, skills, Model Context Protocol (MCP) integrations, prompt templates, and session persistence are disabled.

### 2. Run the five-way benchmark

```bash
python3 -m bench.run \
  --base-url http://127.0.0.1:8080/v1 \
  --model 'unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M' \
  --repetitions 3
```

The fixed order is direct HTTP, full Pi cold, full Pi warm, reduced Pi cold, and reduced Pi warm. "Cold" and "warm" refer to that request's llama.cpp cache setting, not a fresh server process: cold sends `cache_prompt: false`, while the following warm request sends `true`. The server keeps running, and the JSON records returned cache state rather than assuming the switch took effect. Each run writes timestamped JSON and a Markdown summary to `results/`.

For another OpenAI-compatible endpoint, set `--base-url`, `--model`, and, if needed, `--pi-provider`. Supply credentials by variable name with `--api-key-env`; the value is never written into results. For endpoints without `/health` and `/props`, pass `--context-window N`.

### 3. Run a sandboxed coding task

```bash
python3 -m evals.run_task \
  --base-url http://127.0.0.1:8080/v1 \
  --model 'unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M' \
  --fixture evals/tasks/go-bugfix-01 \
  --attempts 3 \
  --timeout-seconds 900
```

Each attempt starts from a fresh fixture, runs Pi under bwrap, and verifies the result in a separate test sandbox. The verifier compares declared protected files with their baseline hashes and fails acceptance if the agent changed them; it also records the diff and writes only portable paths. The agent sandbox receives an isolated network route to the inference endpoint through a host-owned Unix socket.

### 4. Delegate one bounded task

Use `localgauge delegate` when an orchestrator needs a worker result it can parse without trusting the worker's final message:

```bash
./localgauge delegate \
  --repo /path/to/committed/repository \
  --ref HEAD \
  --task 'Fix the parser so malformed records are rejected.' \
  --allowed-path src/parser.py \
  --test-command 'python3 -m unittest' \
  --timeout-seconds 900
```

A local path uses committed `HEAD` unless `--ref` selects another commit; caller working-tree edits are not copied. A Git URL must use public HTTPS and include an explicit `--ref`. `--profile` defaults to `pi-local`, and the model defaults to the standard Caveling server profile. Pass `--module-cache /path/to/cache` when the repository's offline test command needs a caller-owned Go module cache.

The command prints one JSON object. `status` distinguishes a completed pass/fail from an execution error. The result includes `files_changed`, a binary-safe `diff`, `worker_test_runs`, `worker_tool_executions`, token and wall-time evidence, tool errors, and `scope.within_allowed_paths`. `independent_tests.passed` comes from a fresh test rerun in a read-only sandbox after files outside the allowed paths have been restored from the pre-worker baseline. A caller should require both that value and the scope result before applying the diff. For exact real-task acceptance, use the manifest runner as described below; hidden mutants and recovery-event checks are intentionally stronger than a generic test command.

To aggregate ten checked-in Polyglot tasks:

```bash
python3 -m evals.summarize_suite --help
```

Real-world task validation is deterministic: it confirms that each pinned start state fails its intended acceptance check and that the committed reference patch passes, without calling an LLM or inference endpoint. Real-world tasks are derived from [SlabLedger](https://github.com/guarzo/slabledger) (MIT). The manifests pin its source URL, commit SHAs, and patches; set `LOCALGAUGE_REAL_TASK_SOURCE_URL` only to override that URL. Prefetch once and verify offline:

```bash
python3 -m evals.validate_real_tasks --cache-dir /path/to/scratch
python3 -m evals.validate_real_tasks --cache-dir /path/to/scratch --cache-only
```

The model runner can reuse the same validated source and module trees without a fetch:

```bash
python3 -m evals.run_task \
  --fixture evals/tasks/real/bugfix-intelligence-json/task.json \
  --cache-dir /path/to/scratch \
  --cache-only
```

This discovers ten pinned public SlabLedger tasks across eight categories. The first command prefetches source and Go modules into the caller-owned scratch cache; the second proves every task entirely from that cache. Each task must fail its intended start-state acceptance and pass the reference patch inside a network-isolated sandbox. No model and no inference endpoint is contacted. See `evals/tasks/real/README.md` for the manifest, hidden-test, review, recovery, and attribution contracts.

## Reading a result

Endpoint-agnostic fields describe the run regardless of server implementation: `base_url`, model name, configuration, repetition, request count, wall time, time to first token (TTFT), prompt/completion token counts, failure category, tool counts, pass/fail verification, and timestamps.

llama.cpp-specific fields may be absent on another compatible endpoint:

- `cache_n` in `timings` becomes `cached_tokens`.
- `prompt_n`, `prompt_ms`, and `prompt_per_second` describe uncached prompt processing.
- `predicted_n`, `predicted_ms`, and `predicted_per_second` describe generation.
- `server.n_ctx` and build/model properties come from `/props` or an explicit `--context-window`.
- `cache_prompt` controls llama.cpp prompt reuse and is not required by the OpenAI-compatible API.

A missing optional metric is `null` or `n/a`, not zero. Failed requests remain in `server_requests` but are excluded from successful token and rate aggregation. Warm cache misses are retained as evidence and excluded from successful medians. For task evidence, `verification.pass` is the acceptance result; a model's final text is not sufficient.

## Headline results so far

All items below are **measured** samples on the reference machine unless stated otherwise.

- **Reduced Pi prompt overhead:** the measured full-Pi cold initial prompt was 20,502 tokens versus 1,599 for reduced Pi, with median wall time 117.856s versus 14.120s in the same five-way run. The warm rows retained 20,498 and 1,595 cached tokens respectively. [**Measured:** five-way evidence](results/20261130T053404Z.json), [summary](results/20261130T053404Z-summary.md).
- **Pinned suite comparison:** Caveling (`caveman-so/caveling-2-mini-GGUF:Q4_K_M`) at 64K passed 24/30 attempts (80.0%) while Inkling Q4_K_M at 64K passed 16/30 (53.3%). Caveling had lower generated-token use but higher mean task wall time. [**Measured:** quantization and suite comparison](docs/quantization-comparison.md), [Caveling suite evidence](results/20261202T010000Z-caveling-q4-k-m-64k-polyglot-suite.json).
- **Reasoning-budget sample:** Inkling Q4_K_M 64K plus a 4096-token reasoning budget passed 8/10 selected tasks in one attempt per task. Both failures were timeouts. This is a single measured sample, not a causal confidence interval. [**Measured:** comparison and limits](docs/quantization-comparison.md).
- **Hybrid workflows:** on the fixed eight-task subset, GPT plan → Caveling implementation passed 8/8; Caveling implementation → GPT review → one local fix round passed 7/8. A preselected local-first, escalate-on-failure mode is derived at 7/8. [**Measured/derived:** hybrid comparison](docs/hybrid-workflows.md), [sanitized evidence](results/20261202T233000Z-hybrid-workflows.json).

The reference machine is an RTX 4060 Ti 16GB, Ryzen 9 5900X, 128 GB DDR4, under WSL2. See [reference machine notes](machines/personal-4060ti/README.md) for exact server configurations and fit observations. See [historical measurements](docs/history.md) for earlier supplied evidence that is explicitly marked as not reproduced by the current harness.

## Checks

```bash
python3 -m unittest discover
python3 scripts/check_home_paths.py
bash -n profiles/pi-local/pi-local
bash -n scripts/pre-push-public-privacy
node --check bench/pi_fetch_capture.cjs
node --check bench/pi_frontier_budget.cjs
```

The optional real-task integration gate points the test suite at the same pre-fetched cache with a test-only environment variable:

```bash
MODEL_REAL_TASK_CACHE=/path/to/scratch python3 -m unittest discover
```

`LOCALGAUGE_REAL_TASK_SOURCE_URL` and `--cache-dir` configure the validator CLI. `MODEL_REAL_TASK_CACHE` is the exact, test-only environment variable retained by the existing optional unit-test gate; it is not a typo for the Localgauge CLI variable.

CI runs the checks on each pull request and on `main`.

## Contributing

Use a fresh branch, preserve measurement provenance, and add focused tests for serialization or verification changes. See [CONTRIBUTING.md](CONTRIBUTING.md), including the opt-in private-term pre-push hook.

## Security

Do not commit credentials, private denylist entries, machine identities, or absolute home paths. For a suspected credential exposure or security issue, do not open a public issue; contact the repository owner through a private GitHub channel with the affected revision and file. Public bug reports should contain only reproducible, non-sensitive details.

## License

Localgauge is available under the [MIT License](LICENSE). Copyright 2026 Thomas Gamble.
