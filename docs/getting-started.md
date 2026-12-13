# Getting started

Install the tools, start a local server, then run one task or the full ten-task suite from the repository root. Each attempt copies a fixture, runs Pi under Bubblewrap and verifies the patch in a separate sandbox.

## Prerequisites

These are the measured and tested versions. Other versions are unverified:

- Python 3.14.3 locally and Python 3.13 in CI
- Node 26.14.0 locally and Node 22 in CI
- Go 1.26.5
- pytest 9.0.2 for the Python fixtures
- Pi 1.6.1 for committed reference runs and Pi 1.7.0 for current project checks
- llama.cpp build b12969 / commit `74e7f4465` for Qwen4 (build b12652 / commit `212c547fe` for the Caveling and Inkling results)
- Bubblewrap (`bwrap`) 0.9.0
- Bash and Git on Linux with unprivileged user namespaces

Install the current Pi profile into a folder of its own and point Localgauge at it:

```bash
npm install --prefix ~/.local/share/localgauge-pi --ignore-scripts @earendil-works/pi-coding-agent@1.7.0
export PI_EVAL_PI_RELEASE=~/.local/share/localgauge-pi
export PATH="$PI_EVAL_PI_RELEASE/node_modules/.bin:$PATH"
```

Task runs read Pi from `PI_EVAL_PI_RELEASE`. When it is unset they use the folder that Pi's own installer (`https://pi.dev/install.sh`) creates under `~/.pi/agent/install`; a plain `npm install -g` does not create it. Keep both `export` lines in every shell that runs tasks or the `./localgauge serve` result viewer.

This workflow is tested on Linux, including the documented WSL2 host. Other operating systems are unverified. Install Node/npm, Bubblewrap, Go, Python, pytest and the `llama` CLI with Linux packages or the [llama.cpp build instructions](https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md).

Check the tools with `python3 --version`, `node --version`, `go version`, `pytest --version`, `bwrap --version` and `llama --version`.

`python3` and `pytest` must come from the same install, and that install must be the first one on `PATH`. The sandbox mounts the install it finds there, so a `python3` without pytest stops every run at start with `pytest package pytest was not found`. `python3 -m pytest --version` should work and print the same version as `pytest --version`. A virtual environment does not work: its `python3` resolves to the base install while `pytest` stays in the environment. Install pytest into the base Python with `python3 -m pip install pytest`, or with your distribution's package. If you use a version manager, put the real install's `bin` directory on `PATH` (for `python3`, `node` and `go`), not its shims, and start `./localgauge serve` from that same shell.

Test the Linux sandbox once:

```bash
bwrap --ro-bind / / true
```

It should exit silently with status 0. If user namespaces are restricted, use a host that permits unprivileged user namespaces or fix that host setting before running tasks.

<details class="note" markdown>
<summary>The reference host</summary>

The reference host is an RTX 4060 Ti 16GB, Ryzen 9 5900X and 128 GB DDR4 under WSL2. [Machine notes](../machines/personal-4060ti/README.md) contain server settings and fit observations. In the five-way overhead evidence, reduced Pi's cold first prompt used 1,599 tokens versus 20,502 for full Pi; median wall time was 14 s versus 118 s. [Evidence](../results/reference/20261130T053404Z-summary.md)

</details>

## Clone the repository

```bash
git clone https://github.com/gambtho/localgauge.git
cd localgauge
```

## Check your setup

From the repository root, run:

```bash
./localgauge doctor
```

It checks the tools from the list above, the Pi release, the settings file and the server. It prints one line per check, marked `ok`, `warn`, `FAIL` or `skip`, and a `fix:` line under each `FAIL` or `warn` that says what to do.

Until you start the server, the `server` check fails and the model, context and slot checks are skipped. That is expected. Fix every other `FAIL` and run doctor again. After you start the server in step 1 below, run it once more: when no line says `FAIL`, runs can start. A `warn` line does not stop a run.

Doctor only reads. It sends GET requests to the server's `/v1/models` and `/props`, never a prompt, and writes no files. Without options it uses the settings file (see [Settings](#settings)) and then the server at `http://127.0.0.1:8080/v1`. It takes the same `--base-url`, `--model`, `--context-window`, `--api-key-env` and `--machine-id` options as `python3 -m evals.run_task`. `--api-key-env` names the environment variable that holds the endpoint key; the key itself is never printed. For scripts, `--json` prints one JSON document. The exit status is 0 when nothing failed, 1 when a check failed and 2 for a usage error.

## 1. Start an OpenAI-compatible server

Choose a model and context size that fit your hardware. The quick start uses Qwen4-35B-A3B in the GSQ-RCO IQ3_XXS build, at 65,536 tokens of context:

```bash
PLE=$(llama download -hf ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF \
  -hff ngram/Qwen4-35B-A3B-ngram-BF16.gguf --no-mmproj) &&
llama serve -hf ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF:IQ3_XXS --ple "$PLE" \
  --ctx-size 65536 --gpu-layers 999 --n-cpu-moe 0 \
  --cache-type-k q8_0 --cache-type-v q8_0 --load-mode mmap --lazy-mode on \
  -ot per_layer_token_embd=CPU --batch-size 2048 --ubatch-size 64 \
  --no-mmproj --flash-attn on --parallel 1 --jinja --host 127.0.0.1 --port 8080
```

What this needs:

- **llama.cpp b12969 or newer.** That build added Qwen4 support. The first stable release with it is v1.1.1 (build b12977). The reference results used b12969. Older builds cannot load this model.
- **About 57 GB of disk.** The model is two files from [ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF](https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF): `Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf` (15.54 GB) and the n-gram table `ngram/Qwen4-35B-A3B-ngram-BF16.gguf` (40.96 GB). Both go to the Hugging Face cache, `~/.cache/huggingface/hub` by default. Put that cache on an SSD, because the server reads rows of the table from disk as it runs.
- **About 15.2 GiB of VRAM.** On the 16 GB reference card, the server peaked at 15,578 MiB at 65,536 tokens, with 802 MiB free.

The n-gram table is required. It is the model's second file. The repository stores it once, in `ngram/`, because every build shares it, so `-hf` does not fetch it. `llama download` fetches it and prints its path, which the command saves in `PLE`; `--ple` loads it from there. The server starts only if the download worked. The server keeps the table on disk and reads only the rows each token needs, so it takes no VRAM. `--lazy-mode on` and `-ot per_layer_token_embd=CPU` keep it that way.

The repository also has a Q8_0 table, `ngram/Qwen4-35B-A3B-ngram-Q8_0.gguf` (21.76 GB). It cuts the download to about 37 GB. Use it in place of the BF16 file in the first command. Localgauge has not measured it with this build.

The server reports the model as `ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF:IQ3_XXS`. Check with `curl -s http://127.0.0.1:8080/v1/models`. The committed results name the same files `ggml-org/Qwen4-35B-A3B-GGUF:IQ3_XXS`, which was a local alias.

On a GPU with less than 16 GB, the model does not fit as is. The weights the GPU holds are 14.03 GB on their own. Keep some expert layers in system memory with `--n-cpu-moe N`. `N` is how many of the model's 40 layers keep their experts on the CPU; start low and raise it until the server loads and answers. Each layer moves roughly 0.3 GB from VRAM to system memory (an estimate from the file sizes). Localgauge has not measured a working value or the system memory needed for this file. On the reference host, which has 128 GB, the all-GPU server used up to 5.8 GiB of process memory in the speed probes. Expect slower output: the larger Q4_K_M build decoded at 34 tokens/s with 14 expert layers on the CPU, against 66 tokens/s for IQ3_XXS with none. A smaller context saves less: the measured K/V cache costs about 0.85 GiB per 65,536 tokens, so `--ctx-size 32768` saves about 0.4 GiB. [Qwen4 measurements](qwen4-35b-a3b.md)

### Smaller alternative: Caveling-2-Mini

Caveling-2-Mini Q4_K_M is one 18 GB download. Its reference results used llama.cpp build b12652, which cannot load Qwen4; the oldest build that loads Caveling was not tested. The command below is tuned for the same 16 GB card. Caveling was slower on the real-repository corpus: 2.45 accepted tasks per hour against 21.16 for Qwen4 IQ3_XXS. Accepted tasks per hour is passing attempts × 3,600 divided by the summed attempt time.

```bash
llama serve -hf caveman-so/caveling-2-mini-GGUF:Q4_K_M --ctx-size 65536 \
  --gpu-layers 999 --n-cpu-moe 5 --cache-type-k q8_0 --cache-type-v q8_0 \
  --ubatch-size 64 --host 127.0.0.1 --port 8080 --jinja
```

With Caveling, replace the `--model` value in the task commands below with `'caveman-so/caveling-2-mini-GGUF:Q4_K_M'`.

If neither model fits, choose a smaller quantization or context (`--ctx-size`) and offload fewer layers (`--gpu-layers`). A replacement for other hardware cannot be inferred from these results. The reference machine is an RTX 4060 Ti 16 GB. An unauthenticated OpenAI-compatible endpoint also works.

The runners expect the API at `http://127.0.0.1:8080/v1`. Metadata helpers are `http://127.0.0.1:8080/health` and `http://127.0.0.1:8080/props`. For another endpoint, set `--base-url` to its API root and `--model` to its model name. Read the name from the server with `curl -s http://127.0.0.1:8080/v1/models`; pass the `id` it lists. If either helper route is absent, pass `--context-window N`, where `N` is the configured context capacity rather than the model's advertised maximum.

## 2. Run one quick task

```bash
python3 -m evals.run_task \
  --base-url http://127.0.0.1:8080/v1 \
  --model 'ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF:IQ3_XXS' \
  --fixture evals/tasks/go-bugfix-01 \
  --attempts 1 \
  --max-tokens 8192 \
  --timeout-seconds 900
```

Replace the `--model` value with the `id` your server reports if you started a different model. Each attempt uses a new attempt directory. The fixture's `acceptance.json` protects tests and allowed implementation paths; an out-of-scope change fails acceptance. The model's final text is not proof. The command writes timestamped JSON and Markdown under `results/` and prints both paths when it finishes.

## 3. Run the full Polyglot suite

```bash
python3 -m evals.run_suite \
  --base-url http://127.0.0.1:8080/v1 \
  --model 'ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF:IQ3_XXS' \
  --attempts 3 \
  --max-tokens 8192 \
  --timeout-seconds 900
```

Without fixture paths, this runs all ten pinned Go and Python tasks. Add fixture directories to run a subset. `--max-tokens` applies per Pi model response and to the generated Pi profile; `--timeout-seconds` bounds the Pi attempt. Separate acceptance verification still runs after a timeout. Ctrl-C keeps completed task results. Output defaults to `results/runs/<timestamp>-<model-slug>/`.

Published results use the 8,192-token / 900-second defaults. To opt in to the longer budget for a task or suite run, add `--max-tokens 32768 --timeout-seconds 1800`. This changes the runtime budget and the generated profile together; it does not claim any result at that budget.

Resume the same directory with `--resume`. The fixture list, base URL, model, attempts, token limit, timeout and optional context window must match the saved `suite-run.json`:

```bash
python3 -m evals.run_suite \
  --resume \
  --output-dir results/runs/DATE-ISTA-DASLab-Qwen4-35B-A3B-GSQ-RCO-GGUF-IQ3_XXS \
  --base-url http://127.0.0.1:8080/v1 \
  --model 'ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF:IQ3_XXS' \
  --attempts 3 \
  --max-tokens 8192 \
  --timeout-seconds 900
```

Replace `--output-dir` with the directory from the interrupted run.

## 4. Read the output

Start with `summary.md` for a suite. It reports pass rates by language and task plus failure categories. `summary.json` contains the same data for programs. Each task has JSON evidence and a per-attempt Markdown table. A single-task run prints its Markdown path; it has no generic root `summary.md`.

<details class="note" markdown>
<summary>Task JSON fields: settlement, intervention and verification</summary>

Task JSON records settings, Pi settlement, `needed_intervention`, reasons, tool calls, request counts, tokens, wall time and `verification.pass`. `needed_intervention` records a detected condition; it does not prove a person intervened.

`agent_settled` is `true` for Pi's final event without an abort, `false` after an observed abort and `unknown` when Pi exits normally without that event. `needed_intervention` can be true for an abort, timeout, eight identical consecutive tool calls (`tool_loop`), invalid event output, model give-up or a nonzero Pi exit. An unknown settlement state alone is not intervention. Wall time is whole seconds. Token fields are counts. `verification.pass` is the acceptance result.

</details>

For a task-for-task score comparison, use the same ten fixtures, `--max-tokens 8192` and three attempts. The quick-start model, Qwen4 IQ3_XXS, passed 25/30 · 66.4–92.7% on the Polyglot suite at 37.00 accepted tasks/hour, and 21/30 · 52.1–83.3% on the real-repository corpus at 21.16. The Caveling reference used `caveman-so/caveling-2-mini-GGUF:Q4_K_M` at 65,536 context and passed 24/30 · 62.7–90.5%. Qwen4-35B-A3B Q4_K_M tied at 24/30 · 62.7–90.5% in its standard-limit full run and completed these samples at 22.60 accepted tasks/hour versus Caveling's 6.57. The separate real-repository run measured 14/30 for Caveling, 16/30 for Qwen4 Q4_K_M and 21/30 for Qwen4 IQ3_XXS. Server settings and caveats are in the [Qwen4 page](qwen4-35b-a3b.md) and [quantization comparison](quantization-comparison.md); raw evidence is under [results/reference](../results/reference/).

The quick-start command starts Qwen4 IQ3_XXS and produces an independent run. Quantization, accelerator, drivers, KV cache, endpoint and timeout settings can all change the outcome.

## Where results go

New runs under `results/` are ignored by Git. Committed measurements live in `results/reference/` and are described in [Evidence files](../results/README.md). Published links point there so a new run is easy to distinguish from reference evidence.

## Settings

`run_task`, `run_suite`, `delegate` and `serve` can read their endpoint from a settings file, so you don't have to repeat the same flags. The file is `$XDG_CONFIG_HOME/localgauge/config.json` when `XDG_CONFIG_HOME` is set, else `~/.config/localgauge/config.json`. To use another file, set `LOCALGAUGE_CONFIG` to its full path. The file is optional: without it, every value comes from flags, the server and the built-in defaults, as before. Localgauge only reads the file; write it yourself for now.

```json
{
  "schema_version": 1,
  "endpoint": {
    "base_url": "http://127.0.0.1:8080/v1",
    "model": null,
    "context_window": null,
    "api_key_env": null
  },
  "machine_id": "rtx-4090-24gb"
}
```

- `base_url`: the server's API root. `serve` uses it as `--resident-url`.
- `model`: leave it `null` when the server lists one model; the commands then use that model's id. Set it when the server lists more than one.
- `context_window`: the server's configured context, in tokens. Leave it `null` when the server's `/props` reports `n_ctx`.
- `api_key_env`: the **name** of the environment variable that holds the endpoint key, never the key itself. If that variable is not set, the command stops and names it.
- `machine_id`: a label for this machine, as `--machine-id` takes it.

Every field can be left out, and `null` means the same as leaving it out. For each value, the first source that has it wins:

1. the command-line flag;
2. an environment variable, where one exists (none of the fields above has one);
3. the settings file;
4. what the server reports (the model from `/v1/models`, the context from `/props`);
5. the built-in default: `http://127.0.0.1:8080/v1` for the endpoint, and a fixed model id used only when the server does not answer (the run then stops at its server check).

When no flag or file names a model and the server lists several, the command stops, lists their ids and asks for `--model`. A suite resumed with `--resume` resolves its values the same way. If the endpoint, model, context window or machine label differs from the one saved in `suite-run.json`, it stops instead of mixing results.

## Other entry points

Run the reduced Pi profile directly:

```bash
PI_LOCAL_MODEL='ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF:IQ3_XXS' profiles/pi-local/pi-local -p \
  "What is the difference between a Go slice and an array? Answer in three sentences."
```

Run `python3 -m bench.run --help` for the five-way endpoint/profile benchmark. It records direct HTTP, full Pi cold, full Pi warm, reduced Pi cold and reduced Pi warm.

Validate real-world task start states and reference patches without a model:

```bash
python3 -m evals.validate_real_tasks --cache-dir /path/to/scratch
python3 -m evals.validate_real_tasks --cache-dir /path/to/scratch --cache-only
```

A model run can reuse the validated cache:

```bash
python3 -m evals.run_task \
  --model 'ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF:IQ3_XXS' \
  --fixture evals/tasks/real/bugfix-intelligence-json/task.json \
  --cache-dir /path/to/scratch \
  --cache-only
```

See `evals/tasks/real/README.md` for the pinned-source, hidden-test, review, recovery and attribution contracts.
