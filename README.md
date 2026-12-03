# Localgauge

**Measure what a local coding model can really get done.**

Localgauge helps you answer one question: **can a local open-weight model do my real coding work, on my hardware, and how does it compare with frontier models and hybrid setups?** It is for people evaluating local models, [Pi coding-agent](https://github.com/earendil-works/pi) users and researchers measuring endpoint overhead alongside useful coding work. Pi means the terminal coding-agent CLI, not Raspberry Pi hardware.

## Why use it

- **Real tasks, isolated.** Run pinned coding tasks in a Bubblewrap sandbox, then verify the result separately.
- **Rates with honest uncertainty.** Every pass rate travels with `k/n` and a Wilson 95% interval. One-attempt results use one run per task; inferred claims interpret evidence, and derived results reuse existing runs.
- **One endpoint format.** Run the task harness against any OpenAI-compatible API root.

## Results so far

- **Caveling-2-Mini Q4_K_M at 64K passed 24/30 · 63–90%** on ten Polyglot tasks with three attempts per task. This is a fixed measured sample, not a ranking. [Full comparison](docs/quantization-comparison.md)
- **A GPT-6.1 Sol plan followed by Caveling implementation passed 8/8 · 68–100%** on the fixed eight-task subset. This is measured with one attempt per task. [Hybrid results](docs/hybrid-workflows.md)

## Quick start

### 1. Install the tested tools

Use Linux with Pi, Bubblewrap, Go, Python and pytest. For the model server, install llama.cpp. [Exact tested versions and prerequisites](docs/getting-started.md#prerequisites)

```bash
npm install -g --ignore-scripts @earendil-works/pi-coding-agent@1.7.0
git clone https://github.com/gambtho/localgauge.git
cd localgauge
```

### 2. Start a local server

```bash
llama serve -hf unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M --ctx-size 65536 \
  --gpu-layers 999 --cache-type-k q8_0 --cache-type-v q8_0 \
  --host 127.0.0.1 --port 8080 --jinja
```

### 3. Run one independently verified task

```bash
python3 -m evals.run_task --base-url http://127.0.0.1:8080/v1 \
  --model 'unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M' \
  --fixture evals/tasks/go-bugfix-01 --attempts 1
```

This is a new Inkling run on the supplied sample, not a reproduction of the Caveling result above. The [full guide](docs/getting-started.md) covers custom inputs and result files.

## Where to go next

- [See the results](https://localgauge.dev/quantization-comparison/)
- [How it measures](https://localgauge.dev/methodology/)
- [Run it yourself](https://localgauge.dev/getting-started/)

## How it measures

Localgauge runs Pi in a disposable fixture, records model calls and verifies the patch in a separate sandbox. The fixture's `acceptance.json` protects tests and allowed implementation paths. The model's final message is not proof of a pass. [Methodology](https://localgauge.dev/methodology/) explains pass verification, sample limits and the difference between measured, inferred and derived evidence.

## Results and reference

- [Quantization comparison](docs/quantization-comparison.md)
- [Frontier comparison](docs/frontier-comparison.md)
- [Hybrid workflows](docs/hybrid-workflows.md)
- [Historical measurements](docs/history.md)
- [Result schema](docs/schema.md)
- [Evidence files](results/README.md)
- [Glossary](docs/glossary.md)

## Getting started

[The getting-started guide](docs/getting-started.md) covers prerequisites, the quick task, the full Polyglot suite, output fields, resume behavior and where results go.

### 5. Browse results locally

Start the read-only result viewer from the repository root:

```bash
./localgauge serve
```

It binds to `127.0.0.1:8000` by default and reads committed reference results plus ignored runs. Use `--results PATH` to add another result directory. Overview, Suite, Attempt, Compare, and Machines pages each have a matching `.json` response and use the same verdict rows. The server has no run-control or inference endpoint; it only reads the local inference server's `/props` once to identify the resident setup. An explicit non-loopback `--host` prints a warning.

The viewer is self-contained: no external fonts, scripts, or data fetches. See [the viewer guide](docs/viewer.md) for routes, JSON twins, schema endpoints, and statistical rules.

### Delegate one bounded task

Use `localgauge delegate` when an orchestrator needs a worker result and fresh independent-test evidence. [Delegation](docs/delegation.md) documents the command, JSON fields and trust rules.

## Status

**Measured now:** direct/full-agent/lightweight-agent cold and warm inference; request timing and cache fields; ten seeded Polyglot tasks; a pinned real-task corpus; sandbox and path/privacy checks.

**Not yet validated:** broad model or hardware generalization, robust task rankings, production worker delegation, or one score for coding ability. These comparisons are fixed samples, not universal claims.

## How Localgauge differs

Localgauge uses pinned samples and recorded endpoint evidence. It is narrower than [Aider Polyglot](https://github.com/Aider-AI/aider/tree/main/benchmark), [SWE-bench](https://www.swebench.com/), [mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent) and [Harbor](https://github.com/harbor-framework/harbor). Those projects remain useful companions, not replacements or targets.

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

The optional real-task integration gate uses the pre-fetched cache described in the getting-started guide:

```bash
MODEL_REAL_TASK_CACHE=/path/to/scratch python3 -m unittest discover
```

## Contributing

Use a fresh branch, preserve measurement provenance, and add focused tests for serialization or verification changes. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Security

Report suspected vulnerabilities privately through the [security policy](SECURITY.md).

## License

Localgauge is available under the [MIT License](LICENSE). Copyright 2026 Thomas Gamble.

## Acknowledgments

Thanks to [elboaf](https://github.com/elboaf) for early support and testing, and for suggesting the web UI.
