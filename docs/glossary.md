# Glossary

Terms used across the results and reference pages, in the sense Localgauge uses them.

## Models and agents

**Pi**
: The terminal coding-agent CLI that Localgauge drives ([earendil-works/pi](https://github.com/earendil-works/pi)). Not Raspberry Pi hardware.

**Full Pi / reduced Pi**
: Pi with its default profile, and Pi with the isolated `pi-local` profile in `profiles/pi-local/`, whose cold first prompt is much smaller (1,599 tokens instead of 20,502 in the five-way run).

**Inkling**
: Inkling-2-Mini, a local open-weight model run from the `unsloth/Inkling-2-Mini-GGUF` builds. The quick start uses it.

**Caveling**
: Caveling-2-Mini (`caveman-so/caveling-2-mini-GGUF`), the local model behind most reference results. It passed 24/30 on the Polyglot suite and 14/30 on the real-repository corpus; neither is its single score.

**Frontier models**
: Hosted models reached through GitHub Copilot from a sandboxed Pi profile: MAI-Code-2, GPT-6.1 Sol and Claude Opus 5.5. Older pages also call them hosted.

**Hybrid modes**
: Workflows that combine a frontier model with local Caveling on the fixed eight-task subset. **A**: the frontier model plans, Caveling implements. **B**: Caveling implements, the frontier model reviews, Caveling gets one fix round. **C**: take Caveling's first attempt and use the frontier result only when it failed; C is derived from existing runs, not rerun.

## Server settings

**Quantization (Q3_K_XL, IQ4_XS, Q4_K_M, Q8_K_XL)**
: GGUF weight formats. The number is roughly the bits per weight: lower uses less memory and can lose quality. `UD-` in a model name marks Unsloth's dynamic variants.

**32K / 64K**
: The server's context window in tokens (`--ctx-size 32768` or `65536`).

**KV (Q8, Q4)**
: The precision of the key/value cache that holds the context (`--cache-type-k`, `--cache-type-v`). Lower precision fits more context in memory.

**n-cpu-moe**
: llama.cpp's `--n-cpu-moe N`: keep the mixture-of-experts weights of the first N layers in system RAM instead of on the GPU. Higher values free GPU memory and usually cost speed.

**ubatch**
: llama.cpp's `--ubatch-size`, the number of prompt tokens processed per GPU step. Smaller values need less memory during long prompts.

**Reasoning budget**
: A cap on the tokens the model may spend reasoning before it answers (4096 in the measured run).

## Measurements

**Five-way benchmark**
: One prompt sent five ways: direct HTTP, full Pi cold, full Pi warm, reduced Pi cold and reduced Pi warm. **Cold** is the first request; **warm** repeats it so the server can reuse its prompt cache.

**Prefill t/s / Gen t/s**
: Prompt tokens processed per second, and tokens generated per second.

**TTFT**
: Time to first token, measured over the whole Pi process rather than a single HTTP request.

**Polyglot suite**
: Ten pinned Go and Python exercises from Aider's Polyglot benchmark (Exercism). A full run uses three attempts per task (30 attempts); some quantization samples used one attempt per task (10 attempts, marked 1×).

**Real-repository corpus**
: Ten pinned tasks taken from a public repository (bug fixes, refactors, test generation, planning, a feature, CI, code review and recovery), with hidden tests and category-specific checks. It is a separate, harder suite: Caveling passed 14/30 here, against 24/30 on Polyglot.

**Fixed eight-task subset**
: Four Polyglot exercises plus four pinned real-repository tasks (a bug fix, test generation, a code review and a recovery task), used for the frontier and hybrid comparisons.

**Attempt / pass**
: One run of one task from a fresh copy. It passes only if separate, sandboxed verification succeeds; see [how a pass is verified](https://localgauge.dev/methodology/#how-a-pass-is-verified).

**bwrap**
: Bubblewrap, the Linux sandbox that isolates each attempt and its verifier.

## Result labels

**k/n**
: Passes over attempts, for example 24/30. Every rate is shown with it.

**95% interval**
: A Wilson score interval around a pass rate. Attempts on the same task are correlated, so read it as optimistic.

**1×**
: One attempt per task, so each task contributes a single pass or fail. Rows without it used three attempts per task.

**n/r · n/c · n/m**
: Table shorthand: not separately reported, not comparable, and not measured (reliably).

**Measured / inferred / derived**
: Measured values come straight from recorded evidence. Inferred statements interpret that evidence. Derived results are computed from existing runs without running anything new.
