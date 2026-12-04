# Hybrid route manifests

Use `python3 -m evals.run_hybrid --mode A` to select [plan-implement](../evals/routes/plan-implement.json), or `--mode B` to select [implement-review-fix](../evals/routes/implement-review-fix.json). You can also pass the route ID instead of its letter. Use `--help` for the other required arguments, including the path to an existing hosted budget state file.

Each manifest is plain JSON with `schema_version: 1`. Its kebab-case `id` matches the file name without `.json`. The [route schema](../schemas/route.schema.json) describes the fields. `order` lists names from `roles`. In B the repeated `executor` is a single fix pass, run only when the review returns valid findings that call for a fix.

A role names a profile directory, a full model identifier, a tool mode and a timeout in seconds. The executor also sets `max_tokens` per local model request. `hosted_request_budget` caps the count in the existing budget state file; the runner does not reset that count. `--timeout-seconds` overrides all role timeouts, and `--budget-limit` overrides the hosted cap. If supplied, `--frontier-model` and `--local-model` must match the selected manifest.

Version 1 supports only the two built-in orders and their approved models and profiles: tool-free `pi-frontier` for planning and review, sandboxed `pi-local` for delegation. The loader rejects unknown fields and unapproved targets. The bundled defaults retain the existing setup IDs, task preparation and acceptance checks.
