# Hybrid route manifests

Use `python3 -m evals.run_hybrid --mode A` to select [plan-implement](../evals/routes/plan-implement.json), or `--mode B` to select [implement-review-fix](../evals/routes/implement-review-fix.json). You can also pass the route ID instead of its letter. Use `--mode implement` for the [single-executor route](../evals/routes/implement.json). It has no planner, reviewer or fix pass. The runner replays the executor's diff and uses the same independent verification as `evals.run_task`. Each route has a distinct setup identity. Use `--help` for the other required arguments, including the path to an existing hosted budget state file.

Each manifest is plain JSON with `schema_version: 1`. Its kebab-case `id` matches the file name without `.json`. The [route schema](../schemas/route.schema.json) describes the fields. `order` lists names from `roles`. In B the repeated `executor` is a single fix pass, run only when the review returns valid findings that call for a fix.

A role names a profile, a full model identifier, a tool mode and a timeout in seconds. The executor and tool-free Responses roles also set `max_tokens` per model request. `hosted_request_budget` caps the count in the existing budget state file; the runner does not reset that count. Request caps must be integers from 1 to 9007199254740991. `--timeout-seconds` overrides all role timeouts, and `--budget-limit` overrides the hosted cap. If supplied, `--frontier-model` and `--local-model` must match the selected manifest.

Version 1 supports only the three built-in orders. A and B default to tool-free `pi-frontier` for planning and review and sandboxed `pi-local` for delegation. `implement` defaults to `pi-hosted-executor` with a fictional model. The loader rejects unknown fields and unapproved targets.

New hybrid records include `setup.route` with the manifest `id` and the lowercase `sha256` of its exact file bytes, including whitespace, and `setup.roles` with each role's `endpoint_class` and recorded `model` ID. Both contribute to `setup.id`. A letter alias and its route ID select the same manifest and contribute the same route identity. Existing records keep their setup IDs. The viewer matches a resident local server using server configuration, not the benchmark route or hosted role.

## Select a task set

Without `--task-set`, `evals.run_hybrid` uses the fixed eight-task subset. Pass `--task-set evals/tasks/hosted-calibration.json --task python-pig-latin` to select one task from the calibration set. This works with `--mode implement`, either hybrid mode, or an explicit `--route`. If you omit `--task`, the runner tries the tasks in file order, within the route's existing limits.

`evals.run_frontier_task` also accepts `--task-set PATH` with one `--task NAME` or the existing `--fixture PATH` selector. Without `--task-set`, use `--fixture` as before.

To make your own set, copy the [calibration set](../evals/tasks/hosted-calibration.json) and follow the [task-set schema](../schemas/task_set.schema.json). Give the set a stable lowercase kebab-case `id` and explain its purpose in `selection_reason`. List existing task paths relative to the repository root: fixture directories or `evals/tasks/real/<name>/task.json`. Use the directory name with `--task`. The runner checks every listed task before requesting a model, even when you select only one. The set does not approve a provider or the task content for that provider. Review the task and its tool-visible files as usual.

## Hosted executor

Pass `--route` instead of `--mode` to use an explicit manifest, such as the [hosted executor example](../examples/hosted-executor/plan-implement.json). The example's executor model is deliberately fictional. A manifest can only select an approved model. It cannot override an endpoint or provide a token. `--local-model` does not apply to a hosted executor.

- Set `LOCALGAUGE_HOSTED_RESOLVER` to the absolute path of a trusted executable outside the checkout. Localgauge invokes it without a shell and sends a JSON object with `credential_ref` (a short `ref:` label) and `model` on stdin. On success, the resolver writes one JSON object of at most 4096 bytes to stdout with `endpoint` (an HTTPS URL ending in `/responses`, with no user info, query or fragment), `token` (the raw bearer token, without `Bearer `) and `expires_at` (Unix seconds as an integer). It should exit nonzero on error; Localgauge discards its stderr. You supply the identity and grant it access; Localgauge does not sign in. A separate 4096-byte limit applies to the encoded handoff to the worker, which includes the binding and the runner's configuration. A resolver reply can fit its limit and still leave too little room for the rest of the handoff.
- Use an existing host-owned budget ledger, and don't run two benchmarks against it at the same time: the request totals are shared, not tagged by run. For a fresh run, initialize it with `{"requests":0,"blocked_attempts":0,"connection_failures":0,"connection_failure":false,"roles":{"planner":0,"executor":0,"reviewer":0}}`. Every role in this route needs a positive `max_requests` and `timeout_seconds`. The executor's initial pass and optional fix pass share its request counter. Requests count against both the role and total limits before leaving the host. A reservation is not proof that a response finished. If a leftover `<budget-file>.lock` has no owner record (an empty lock can be left by an older version), stop every process that uses the ledger before removing that lock file. Keep the budget file and its counters.
- The executor uses the same Bubblewrap tools as `pi-frontier`. Tool output from anywhere the sandbox can read can reach the provider, not just files selected for prompt context. Allowed edit paths limit which changes are accepted after the worker runs, not what it can read. Approve the whole tool-visible task tree for this provider, and review any other mounts the tools can read.
- Requests are checked for private binding data and non-text inputs. `--denylist` supplies the only repository-specific text filter, including for tool output. A privacy refusal fails the task without setting the shared connection failure latch. If the privacy policy blocks a fixed refusal diagnostic or other required result metadata, the run stops at preflight, before spending any requests.
- Only the host-side Responses transport has the binding. It refreshes between requests when the token is within two minutes of expiry. An invalid binding stops the run before task preparation. A refresh failure, a changed endpoint on refresh, or a 401 stops further requests. Requests are not saved, redirects are refused, and the worker uses its wall-clock deadline rather than an HTTP idle timeout.
- An error inside a successful HTTP stream stops the run without a task verdict or a retry. The record uses `transport_failure: "rate_limited"` for rate or quota limits and `transport_failure: "provider_error"` for other provider failures. Only the rate-limit case sets `retryable_later` to `true`. Neither sets the shared connection failure latch. Malformed Responses streams use `transport_failure: "protocol_error"` and stop locally without latching or recording a task verdict. A failed HTTP body read remains a connection failure. Any request already sent still counts against the budget.

## All-hosted routes

To opt in, copy either [plan → execute](../examples/all-hosted/plan-implement.json) or [execute → review → fix](../examples/all-hosted/implement-review-fix.json) outside the checkout, keep its filename, and select the copy with `--route`. The examples use fictional models. Replace the models and `credential_ref` labels with your approved targets and resolver labels. Copy the [example approvals](../examples/all-hosted/approved-targets.example.json) outside the checkout, update the entries, and point `LOCALGAUGE_APPROVED_TARGETS` at that file.

- A Responses planner or reviewer uses `profile: "hosted-responses"` and `tool_mode: "none"`. Set `timeout_seconds` (1–86,400), `max_tokens` (1–65,536), `max_requests` and `credential_ref`. The executor still uses `pi-hosted-executor` with the existing tool sandbox. The built-in manifests are unchanged.
- The runner resolves every Responses binding before task preparation, using the same resolver contract for each role. The tool-free worker makes one request with an empty tool list. It does not launch Pi, load extensions or open the task workspace. It accepts final assistant text from a completed stream, rejects tool calls and refusals, and passes review text through the existing findings validator.
- All Responses roles share the total ledger cap and connection latch, while each role has its own cap and binding. The initial execution and conditional fix share the executor's counter. Binding markers (including refreshed tokens) stay in memory and are checked across roles in prompts, handoffs and saved records. These checks do not substitute for approving the task content and the executor's tool-visible tree.

### Approving an additional hosted model

Create a UTF-8 JSON file outside the checkout and set `LOCALGAUGE_APPROVED_TARGETS` to its absolute path. Use a nonempty array of entries like this one (both names are fictional):

```json
[
  {
    "role": "executor",
    "profile": "pi-hosted-executor",
    "model": "imaginary-lab/moon-marmot-v7",
    "max_requests": 4,
    "public_alias": "public-example/paper-rocket"
  }
]
```

Only Responses profiles use this file. An unset variable leaves the built-in targets in place; `hosted-responses` roles have no built-in target and require an entry. If the variable is set, a missing, unreadable or invalid file stops Responses runs before task preparation. Entries cannot replace built-in targets. Use each model only once per role, with a positive integer cap no larger than `9007199254740991`. `public_alias` is optional; if present it must be unique ignoring case, start with an ASCII letter or digit, and use only ASCII letters, digits, `.`, `_`, `/` or `-` (up to 192 characters). It must not contain a listed model's unqualified name.

Copy the desired route manifest outside the checkout and keep its filename. Set the executor's `model` to the exact approved `namespace/model-id` (ASCII letters, digits, `.`, `_` or `-`; each part starts with a letter or digit; at most 64 and 128 characters respectively). Use `--route` to select that copy. The resolver receives the full string; the Responses request uses only the part after `/`. Each role's effective request cap is the lower of its manifest and list caps. The list cannot change the total ledger cap, the caps of other roles, or any sandbox settings.

### Publishing a result

Keep private manifests, lists and unaliased results outside the checkout. Every record that uses a target from the list includes `external_approved_targets` with the exact file's lowercase SHA-256 (`sha256`) and the selected target's `public_alias` (or `null`). If a public alias is supplied, it replaces the hosted model in the result before setup IDs are computed. It does not affect which model runs. Localgauge checks before the task that required result metadata can pass its privacy scan. It refuses evidence that still contains the unqualified model name rather than rewriting patches or tool output.

If a planner or reviewer also uses external approval, the top-level `external_approved_targets` instead stores `sha256` and a `roles` map of approved role names to their aliases (or `null`). Individual executor and fix records keep the executor's own approval stamp. Keep these multi-role records outside `results/reference/`; the current public privacy hook does not admit their approval shape.

For executor-only approvals, the public privacy hook refuses marked JSON records under `results/reference/` without a recorded and applied alias. Set `public_alias` in the approval entry before running; do not edit result metadata to pass the hook. The caller is responsible for choosing a name that can be published. Run the [public privacy check](../CONTRIBUTING.md#optional-private-term-pre-push-hook) with a publication denylist that also covers the private model names.
