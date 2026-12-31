# Localgauge

**Find out whether a local model can do your coding work, on your hardware.**

You have a GPU and an open-weight model. Leaderboards won't tell you whether it can fix a bug in a real repository, how long that takes on your machine, or which tasks to hand to a frontier model instead. Localgauge runs pinned coding tasks against your endpoint, checks every result with tests the model cannot edit, and reports what passed, how often and how sure that is.

## Why use it

- **Verified, not self-reported.** Each attempt runs [Pi](https://github.com/earendil-works/pi) (the terminal coding agent) in a Bubblewrap sandbox; a separate sandbox reruns the tests, and the model's final message never counts as a pass.
- **Honest numbers.** Every pass rate travels with `k/n` and a Wilson 95% interval; one-attempt results are marked `1×` and derived results say so.
- **Your endpoint.** Point the task harness at any OpenAI-compatible API root.

## Results

Start with the [findings and recommendations](docs/findings.md) for what these measurements support and what to try next.

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/charts/pass-rate-dark-narrow.svg">
  <source media="(max-width: 600px)" srcset="docs/charts/pass-rate-light-narrow.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/charts/pass-rate-dark.svg">
  <img alt="Pass rate with 95% Wilson interval for six local setups on ten Polyglot tasks and for local, frontier and hybrid setups on a fixed eight-task subset, with exact passes, attempts and mean time per attempt." src="docs/charts/pass-rate-light.svg">
</picture>

*Caveling-2-Mini Q4_K_M at 64K passed 24/30 · 62.7–90.5% on ten Polyglot tasks, three attempts each. Qwen4-35B-A3B Q4_K_M tied at 24/30 · 62.7–90.5% in a separate full run, with 22.60 accepted tasks/hour versus Caveling's 6.57 on these samples. On the real-repository corpus, Caveling, Qwen4 Q4_K_M and Qwen4 IQ3_XXS passed 14/30, 16/30 and 21/30. Frontier and hybrid rows ran a fixed eight-task subset once per task (`1×`). Frontier rows predate a [review-check correction](docs/hybrid-workflows.md#review-task-acceptance-finding). Samples, not rankings. [Quantization](docs/quantization-comparison.md) · [frontier](docs/frontier-comparison.md)*

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/charts/hybrid-workflows-dark-narrow.svg">
  <source media="(max-width: 600px)" srcset="docs/charts/hybrid-workflows-light-narrow.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/charts/hybrid-workflows-dark.svg">
  <img alt="Mean seconds per attempt on the fixed eight-task subset, split into local and frontier time, with passes for Caveling only, GPT-6.1 Sol only, and hybrid modes A, B and derived C." src="docs/charts/hybrid-workflows-light.svg">
</picture>

*A GPT-6.1 Sol plan followed by Caveling implementation passed 8/8 · 68–100%, one attempt per task; the plan calls added 6.9 seconds per attempt on average. C is derived, not rerun. [Hybrid results](docs/hybrid-workflows.md)*

On a harder ten-task real-repository corpus, Qwen4-35B-A3B IQ3_XXS passed 21/30 · 52–83%, Q4_K_M passed 16/30 · 36–70%, and Caveling Q4_K_M passed 14/30 · 30–64%. [Qwen4 real-repository run](docs/qwen4-35b-a3b.md#qwen4-real-repository-run)

## See every attempt

```bash
./localgauge serve
```

Open `http://127.0.0.1:8000`. The viewer gives every page a `.json` twin for agents; loopback binds also expose the allow-listed Bench queue without letting Localgauge restart or swap the model server. [Viewer guide](docs/viewer.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/overview-dark.png">
  <img alt="Viewer overview: a plain-words reading, the model running now, and model rows grouped as better, too close to call or worse, each with a difference chart." src="docs/screenshots/overview-light.png">
</picture>

*Overview: which models beat the one running now on the same hardware, with sample sizes, ranges and failure causes.*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/bench-dark.png">
  <img alt="Bench page: the model running now and its settings, fixed benchmarks with time estimates, other models, the live queue and recent results." src="docs/screenshots/bench-light.png">
</picture>

*Bench: run a fixed benchmark against the model running now, watch progress, and stop it. The model server keeps running.*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/attempt-dark.png">
  <img alt="Viewer attempt page: a failed result and why, a timing bar split into reading, writing and tools, and the independent test output." src="docs/screenshots/attempt-light.png">
</picture>

*Attempt: the result, the independent test output, and where the time went.*

## Quick start

On a Mac, start with [run tasks on a Mac](docs/run-on-mac.md) (experimental) or [serve on a Mac, run tasks on Linux](docs/serve-on-mac.md). Otherwise, you need Linux with Node, Bubblewrap, Go, Python, pytest and llama.cpp b12969 or newer ([how to download it, and tested versions](docs/getting-started.md#prerequisites)). Install pytest into the same Python as `python3`; a virtual environment does not work. If you use a version manager, put the real install's `bin` directory on `PATH` for `python3`, `node` and `go`, not its shims.

1. Install Pi into a folder of its own and clone the repository:

    ```bash
    npm install --prefix ~/.local/share/localgauge-pi --ignore-scripts @earendil-works/pi-coding-agent@1.10.0
    export PI_EVAL_PI_RELEASE=~/.local/share/localgauge-pi
    git clone https://github.com/gambtho/localgauge.git
    cd localgauge
    ```

    The `export` line tells Localgauge where Pi is. Step 4 saves that, so you need it only in this shell. A plain `npm install -g` does not work.

2. Check your setup:

    ```bash
    ./localgauge doctor
    ```

    It prints one line per check. Each `FAIL` has a `fix:` line under it. The `server` check fails until you start the server in step 3; that is expected. Fix every other `FAIL` and run doctor again.

3. In a second terminal, start a local server with Qwen4-35B-A3B IQ3_XXS. It needs llama.cpp b12969 or newer, a 16 GB GPU and about 57 GB of free disk. The first command downloads the model's 41 GB n-gram table and saves its path in `PLE`. The second starts only if that worked; it downloads the 15.5 GB model file and stays in the foreground. If a download stops, run the commands again; it resumes:

    ```bash
    PLE=$(llama download -hf ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF \
      -hff ngram/Qwen4-35B-A3B-ngram-BF16.gguf --no-mmproj) &&
    llama serve -hf ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF:IQ3_XXS --ple "$PLE" \
      --ctx-size 65536 --gpu-layers 999 --n-cpu-moe 0 \
      --cache-type-k q8_0 --cache-type-v q8_0 --load-mode mmap --lazy-mode on \
      -ot per_layer_token_embd=CPU --batch-size 2048 --ubatch-size 64 \
      --no-mmproj --flash-attn on --parallel 1 --jinja --host 127.0.0.1 --port 8080
    ```

    A smaller GPU, a smaller download or an older llama.cpp: see [server options](docs/getting-started.md#1-start-an-openai-compatible-server), which also has the Caveling-2-Mini command.

4. When the server is up (`curl -s http://127.0.0.1:8080/health` prints `{"status":"ok"}`), go back to the first terminal and save your settings:

    ```bash
    ./localgauge doctor --write
    ```

    When no check fails, it saves the server address, a label for this machine and the paths of your tools and Pi to `~/.config/localgauge/config.json`, then prints `Saved` and that path. If a check fails, it saves nothing; fix it and run the command again. The model is not saved: each run asks the server which model it is serving.

5. Run one independently verified task:

    ```bash
    python3 -m evals.run_task
    ```

    It runs the task `evals/tasks/go-bugfix-01` three times, which takes a few minutes. It reads the server address and tool paths from the saved settings and asks the server which model it is serving, so it needs no flags. In a new shell, `cd` into the `localgauge` folder first. When it finishes, it prints the paths of a JSON result and a Markdown summary. The summary's `Pass rate` line shows how many attempts passed the independent tests.

6. Get a first routing policy from your own runs. Start the viewer with `./localgauge serve`, open `http://127.0.0.1:8000/bench` and run **Route 10**: ten real-repository tasks, once each. It took 18–26 minutes on a 16 GB card with Qwen4 IQ3_XXS. When the queue shows it done, run:

    ```bash
    ./localgauge route
    ```

    For each kind of task, it says whether to try your local model first or send the task to a frontier model, and how sure that is. Ten tasks are not enough to settle most kinds, and it says so. [Reading your routing policy](docs/getting-started.md#5-reading-your-routing-policy)

This is a new Qwen4 run, not a reproduction of the committed results above. Next: [the full guide](https://localgauge.dev/getting-started/), [how it measures](https://localgauge.dev/methodology/), [delegating one task](https://localgauge.dev/delegation/).

## How it measures

[Methodology](https://localgauge.dev/methodology/) covers pass verification, sample limits and measured, inferred and derived evidence. More: [historical measurements](docs/history.md), [Apple M6 Mac mini](docs/mac-mini.md), [result schema](docs/schema.md), [evidence files](results/README.md), [glossary](docs/glossary.md).

## Status

**Measured now:** direct/full-agent/lightweight-agent cold and warm inference; request timing and cache fields; ten seeded Polyglot tasks; a pinned real-task corpus; sandbox and path/privacy checks.

**Not yet validated:** broad model or hardware generalization, robust task rankings, production worker delegation, or one score for coding ability. These comparisons are fixed samples, not universal claims.

Localgauge is narrower than [Aider Polyglot](https://github.com/Aider-AI/aider/tree/main/benchmark), [SWE-bench](https://www.swebench.com/), [mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent) and [Harbor](https://github.com/harbor-framework/harbor): companions, not replacements or targets.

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

Optional real-task integration gate, with the pre-fetched cache from the getting-started guide:

```bash
MODEL_REAL_TASK_CACHE=/path/to/scratch python3 -m unittest discover
```

## Contributing, security and license

See [CONTRIBUTING.md](CONTRIBUTING.md) and the [security policy](SECURITY.md). Localgauge is available under the [MIT License](LICENSE). Copyright 2026 Thomas Gamble.

## Acknowledgments

Thanks to [elboaf](https://github.com/elboaf) for early support and testing, and for suggesting the web UI.
