# Localgauge

**Measure what a local coding model can really get done.**

Localgauge is for people evaluating a local model on hardware they own: model experimenters, [Pi coding-agent](https://github.com/earendil-works/pi) users, and researchers comparing endpoint overhead with useful coding work. In this document, Pi means the terminal coding-agent CLI, not Raspberry Pi hardware.

It is an experimental, standard-library Python and shell harness that measures local OpenAI-compatible models through both direct HTTP and a coding-agent workflow. It records inference timing, token and cache fields, sandboxed coding-task outcomes, tool failures, and independently verified test results.

## Results at a glance

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/charts/pass-rate-dark-narrow.svg">
  <source media="(max-width: 600px)" srcset="docs/charts/pass-rate-light-narrow.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/charts/pass-rate-dark.svg">
  <img alt="Pass rate with 95% Wilson interval for six local setups on ten Polyglot tasks and for local, frontier and hybrid setups on a fixed eight-task subset, with exact passes, attempts and mean time per attempt." src="docs/charts/pass-rate-light.svg">
</picture>

*Six local setups ran ten Polyglot tasks; the frontier and hybrid rows ran a fixed eight-task subset with one attempt per task (1×), so read these as samples, not rankings. Intervals are optimistic because attempts on one task are correlated; see [Methodology](https://localgauge.dev/methodology/). Frontier rows predate a [review-check correction](docs/hybrid-workflows.md#review-task-acceptance-finding); C is derived from existing results, not rerun. Details: [quantization](docs/quantization-comparison.md) · [frontier](docs/frontier-comparison.md) · [hybrid](docs/hybrid-workflows.md)*

## Try it

On Linux with Pi, Bubblewrap, Go, Python, pytest and llama.cpp installed ([exact versions](#prerequisites)), start a local server and run one sandboxed, independently verified task:

```bash
git clone https://github.com/gambtho/localgauge.git && cd localgauge

# terminal 1: a local OpenAI-compatible server
llama serve -hf unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M --ctx-size 65536 \
  --gpu-layers 999 --cache-type-k q8_0 --cache-type-v q8_0 \
  --host 127.0.0.1 --port 8080 --jinja

# terminal 2: one task, run by Pi in a sandbox and verified separately
python3 -m evals.run_task --base-url http://127.0.0.1:8080/v1 \
  --model 'unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M' \
  --fixture evals/tasks/go-bugfix-01 --attempts 1
```

This starts Inkling, so your result is an independent run, not a reproduction of the Caveling results below. [Getting started](#getting-started) explains each step, the full suite, and how to read the output.

## Headline results so far

All items below are **measured** on the reference machine. Terms such as Caveling, Q4_K_M and 1× are defined in the [glossary](docs/glossary.md).

- **Reduced Pi is far cheaper to start.** Its cold first prompt was 1,599 tokens against 20,502 for full Pi, and median wall time fell from 118 s to 14 s. [Five-way evidence](results/reference/20261130T053404Z-summary.md)
- **Caveling's result depends on the suite.** Caveling Q4_K_M 64K passed 24/30 · 63–90% on the ten Polyglot exercises and 14/30 · 30–64% on the ten-task real-repository corpus; neither is its single score. [What each suite is](docs/glossary.md)
- **On Polyglot, Caveling passed more than Inkling.** Inkling Q4_K_M 64K passed 16/30 · 36–70% on the same exercises; Caveling generated fewer tokens but took longer per task. [Suite comparison](docs/quantization-comparison.md)
- **A reasoning budget left only timeouts.** With a 4096-token reasoning budget, Inkling Q4_K_M 64K passed 8/10 · 49–94% in one attempt per task, and both failures were timeouts instead of running out of tokens. [Budget sample](docs/quantization-comparison.md)
- **Hybrid workflows passed 7 or 8 of 8.** On the fixed eight tasks, a GPT-6.1 Sol plan followed by Caveling implementation passed 8/8 · 68–100%; Caveling implementation with a GPT-6.1 Sol review and one fix round passed 7/8 · 53–98%. [Hybrid comparison](docs/hybrid-workflows.md)

The reference machine is an RTX 4060 Ti 16GB, Ryzen 9 5900X, 128 GB DDR4, under WSL2. See [reference machine notes](machines/personal-4060ti/README.md) for exact server configurations and fit observations. See [historical measurements](docs/history.md) for earlier supplied evidence that is explicitly marked as not reproduced by the current harness.

## Status

This is an experiment, not a benchmark certification.

**Measured now:** five-way direct/full-agent/lightweight-agent cold and warm inference; request-level timings and cache fields; ten seeded Polyglot coding tasks; a pinned real-task corpus; sandbox and path/privacy protections.

**Not yet validated:** broad model or hardware generalization, statistically robust task rankings, production worker delegation, or a single score that represents coding ability. The comparisons on this page are fixed samples from the linked evidence, not universal claims.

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
- `results/reference/` — committed reference evidence; other `results/` paths are your ignored local runs.
- `docs/` — measurement notes and comparisons.
- `machines/` — facts for the reference measurement host.

## Getting started

Clone the repository and run the commands below from its root directory:

```bash
git clone https://github.com/gambtho/localgauge.git
cd localgauge
```

Localgauge runs the Pi coding-agent CLI on disposable task fixtures: copies of small coding exercises or pinned repository tasks. Bubblewrap (`bwrap`) isolates the fixture and verifier, while the Python runner records the model calls and independently checks the resulting patch.

### Prerequisites

The runners use only the Python standard library. These are the measured and tested versions. Compatibility outside this list is unverified:

- Python 3.14.3 locally and Python 3.13 in CI
- Node 26.14.0 locally and Node 22 in CI
- Go 1.26.5
- pytest 9.0.2 for the Python fixtures
- Pi 1.6.1 for the committed reference runs and Pi 1.7.0 for current project checks
- llama.cpp 1.0.0-dev, build 12652 / commit `212c547fe`
- Bubblewrap (`bwrap`) 0.9.0
- Bash and Git on Linux with unprivileged user namespaces for the sandbox

Install Pi with:

```bash
npm install -g --ignore-scripts @earendil-works/pi-coding-agent@1.7.0
```

This workflow is tested on Linux (including the documented WSL2 reference host). Other operating systems are not covered. Install Node/npm, Bubblewrap, Go, Python, pytest, and the `llama` CLI with Linux packages or the [llama.cpp build instructions](https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md). Check that the required tools resolve with `python3 --version`, `node --version`, `go version`, `pytest --version`, `bwrap --version`, and `llama --version`. Test the Linux sandbox once with `bwrap --ro-bind / / true`; it should exit silently with status 0. If that fails because user namespaces are restricted, use a Linux host that permits unprivileged user namespaces or fix that host setting before running tasks.

### 1. Start an OpenAI-compatible server

For llama.cpp, select a model and context size that fit your hardware, then start a loopback server. This is the tested reference model and context; adjust the model, quantization, GPU offload, and cache settings for a different machine:

```bash
llama serve -hf unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M --ctx-size 65536 \
  --gpu-layers 999 --cache-type-k q8_0 --cache-type-v q8_0 \
  --host 127.0.0.1 --port 8080 --jinja
```

Quantization controls model weight size and quality, `--gpu-layers` controls how much work moves to the GPU, and `--ctx-size` reserves token context. If the model does not fit, choose a smaller quantization or context and offload fewer layers; an exact replacement for your hardware cannot be inferred here. The reference machine is an RTX 4060 Ti 16 GB, but an unauthenticated OpenAI-compatible endpoint can also be used.

The runners expect the OpenAI-compatible API at `http://127.0.0.1:8080/v1`. For the example base URL, the metadata helpers are `http://127.0.0.1:8080/health` and `http://127.0.0.1:8080/props`. For another compatible endpoint, set `--base-url` to its API root and `--model` to the model name returned or required by that API. If either helper route is absent, pass `--context-window N` to either runner, where `N` is the server's configured context capacity in tokens (not necessarily the model's advertised maximum).

### 2. Run one quick task

```bash
python3 -m evals.run_task \
  --base-url http://127.0.0.1:8080/v1 \
  --model 'unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M' \
  --fixture evals/tasks/go-bugfix-01 \
  --attempts 1 \
  --max-tokens 8192 \
  --timeout-seconds 900
```

Each attempt copies the fixture to a new attempt directory, runs Pi under bwrap, and verifies the result in a separate sandbox. The fixture's `acceptance.json` declares protected tests and allowed implementation paths; changing protected content or another out-of-scope path makes acceptance fail. The model's final text is not used as proof of a pass. This single-task command writes timestamped JSON and Markdown directly under `results/`; the command prints both paths when it finishes.

### 3. Run the full Polyglot suite

```bash
python3 -m evals.run_suite \
  --base-url http://127.0.0.1:8080/v1 \
  --model 'unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M' \
  --attempts 3 \
  --max-tokens 8192 \
  --timeout-seconds 900
```

With no positional fixtures, this runs all ten pinned Go and Python tasks. To run a subset, list fixture directories after the module name. `--max-tokens` applies to each Pi model response; `--timeout-seconds` bounds the Pi attempt, after which separate acceptance verification still runs. The default output directory is `results/runs/<timestamp>-<model-slug>/`. Ctrl-C keeps finished task results. Resume that same directory with `--resume`. The fixture list, base URL, model, attempts, token limit, timeout, and optional context window must match the saved `suite-run.json`:

```bash
python3 -m evals.run_suite \
  --resume \
  --output-dir results/runs/DATE-unsloth-Inkling-2-Mini-GGUF-UD-Q4_K_M \
  --base-url http://127.0.0.1:8080/v1 \
  --model 'unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M' \
  --attempts 3 \
  --max-tokens 8192 \
  --timeout-seconds 900
```

Replace the example `--output-dir` with the exact directory created by the interrupted run.

### 4. Read and compare the output

For a suite run, start with `summary.md`. It reports the pass rate by language and task plus failure categories; `summary.json` contains the same data for programs. Each suite task also has a JSON evidence file and a per-attempt Markdown table. For a single-task run, open the timestamped Markdown path printed by the command; there is no generic `summary.md` at the root. Task JSON includes settings, Pi settlement state, `needed_intervention`, `intervention_reasons`, Pi tool-call counts, request counts, prompt/cached/generated token counts, wall time, and `verification.pass`. `needed_intervention` records a detected condition; it does not mean a person actually intervened.

`agent_settled` is `true` for Pi's documented final `agent_settled` event with no abort, `false` for an observed abort, and `unknown` when Pi exits normally without that event. `needed_intervention` is true for observed reasons such as abort, timeout, eight identical consecutive tool calls (`tool_loop`), invalid event output, model give-up, or a nonzero Pi exit. An unknown settlement state alone is not an intervention. Wall time is in seconds, token fields are counts, and `verification.pass` is the acceptance result.

For an apples-to-apples task score comparison, use the same ten fixtures, `--max-tokens 8192`, and three attempts. The highlighted reference uses `caveman-so/caveling-2-mini-GGUF:Q4_K_M` at 65,536 context and passed 24/30 · 63–90% on these ten Polyglot tasks on the 16 GB reference machine; its complete server settings and caveats are in [the quantization comparison](docs/quantization-comparison.md), with raw evidence under [results/reference/](results/reference/). This is a comparison of observed scores on those tasks, not proof that one model is better: quantization, accelerator, drivers, KV-cache settings, endpoint, and timeouts can all change the outcome. The command above starts the Inkling reference model, so it will produce an independent run rather than reproduce the Caveling score.

### 5. Browse results locally

Start the read-only result viewer from the repository root:

```bash
./localgauge serve
```

It binds to `127.0.0.1:8000` by default and reads committed reference results plus ignored runs. Use `--results PATH` to add another result directory. Overview, Suite, Attempt, Compare, and Machines pages each have a matching `.json` response and use the same verdict rows. The server has no run-control or inference endpoint; it only reads the local inference server's `/props` once to identify the resident setup. An explicit non-loopback `--host` prints a warning.

The viewer is self-contained: no external fonts, scripts, or data fetches. See [the viewer guide](docs/viewer.md) for routes, JSON twins, schema endpoints, and statistical rules.

### Where results go

New runs under `results/` are ignored by Git. Committed measurements moved to `results/reference/` and are documented in [results/README.md](results/README.md). Links from the measurement notes point to that reference folder so a newcomer can distinguish published evidence from their own runs.

### Delegate one bounded task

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

The command prints one JSON object. The fields an orchestrator needs:

| Field | Meaning |
|---|---|
| `status` | `passed`, `failed`, or `error` when the command itself could not run the task |
| `files_changed` | Paths the worker changed |
| `diff` | The patch, binary-safe |
| `diff_encoding` | `utf-8`, or `base64` for a `localgauge-diff-base64-v1:` payload that keeps non-text bytes |
| `worker_test_runs` | Test commands the worker ran itself, with their results |
| `independent_tests.passed` | Result of a fresh read-only sandbox rerun of the test command, after files outside the allowed paths are restored from the pre-worker baseline |
| `scope.within_allowed_paths` | Whether every change stayed inside `--allowed-path`; `scope.out_of_scope_paths` lists any that did not |
| `tool_errors`, `tokens` | Worker tool errors and token counts |
| `wall_time_seconds` | Total wall time; `worker_wall_time_seconds` covers the worker alone |

Apply the diff only when `independent_tests.passed` and `scope.within_allowed_paths` are both true. Real-task manifests still own hidden patches, mutant checks, structured reviews, and recovery-event checks; a generic test command is not a replacement for that stronger acceptance.

An orchestrator such as a Pi automation or a CI job can:

1. select a committed repository ref;
2. pass a task, optional plan, allowed paths, test command, and timeout;
3. consume `status`, `files_changed`, `diff`, `worker_test_runs`, `tool_errors`, and `tokens`;
4. trust `independent_tests.passed` only as the result of the command's fresh read-only test rerun over trusted pre-worker inputs;
5. additionally require `scope.within_allowed_paths` before applying the returned diff;
6. keep `status: error` distinct from a completed worker failure.

The command never publishes, merges, deploys, or accepts an unbounded path scope.

### Other entry points

The reduced Pi profile is available directly:

```bash
profiles/pi-local/pi-local -p \
  "What is the difference between a Go slice and an array? Answer in three sentences."
```

The five-way endpoint/profile benchmark remains available as `python3 -m bench.run --help`. It records direct HTTP, full Pi cold, full Pi warm, reduced Pi cold, and reduced Pi warm results.

Real-world task validation confirms that each pinned start state fails and its committed reference patch passes without contacting a model:

```bash
python3 -m evals.validate_real_tasks --cache-dir /path/to/scratch
python3 -m evals.validate_real_tasks --cache-dir /path/to/scratch --cache-only
```

A model run can reuse the validated cache:

```bash
python3 -m evals.run_task \
  --fixture evals/tasks/real/bugfix-intelligence-json/task.json \
  --cache-dir /path/to/scratch \
  --cache-only
```

See `evals/tasks/real/README.md` for the pinned-source, hidden-test, review, recovery, and attribution contracts.

## Checks

```bash
python3 -m unittest discover
python3 scripts/check_home_paths.py
python3 scripts/check_markdown_links.py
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

Report suspected vulnerabilities privately through the [security policy](SECURITY.md).

## License

Localgauge is available under the [MIT License](LICENSE). Copyright 2026 Thomas Gamble.

## Acknowledgments

Thanks to [elboaf](https://github.com/elboaf) for early support and testing, and for suggesting the web UI.
