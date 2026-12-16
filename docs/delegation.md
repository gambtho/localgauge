# Delegation

Use `localgauge delegate` when an orchestrator needs a worker result it can parse without trusting the worker's final message.

```bash
./localgauge delegate \
  --repo /path/to/committed/repository \
  --ref HEAD \
  --task 'Fix the parser so malformed records are rejected.' \
  --allowed-path src/parser.py \
  --test-command 'python3 -m unittest' \
  --timeout-seconds 900
```

A local path uses committed `HEAD` unless `--ref` selects another commit. Caller working-tree edits are not copied. A Git URL must use public HTTPS and include `--ref`. `--profile` defaults to `pi-local`. `--base-url`, `--model`, `--context-window` and `--machine-id` follow the [settings](getting-started.md#settings) order: the flag, then the settings file, then the server. With neither a flag nor a file, the endpoint is `http://127.0.0.1:8080/v1` and the model is the one the server lists. If the server lists several, the command stops and asks for `--model`. The context window comes from the server unless the flag or file sets it. With `--escalate`, the hosted model still comes from the route manifest. Pass `--module-cache /path/to/cache` when an offline test command needs a caller-owned Go module cache.

### Local caps

The local worker has two caps:

- `--local-cap-seconds` (default 450) stops it after that many seconds.
- `--local-cap-tokens` (default 1,000,000) stops it once its prompt plus completion tokens add up to that total.

When a cap stops the worker, the command still grades what it left: the same rerun and scope check as any other attempt. A passing diff gives `status: passed`, and the record says which cap stopped it in `capped` (`time` or `tokens`). `local_caps` records both limits. Cap stops also appear in `intervention_reasons` as `cap_time` or `cap_tokens`.

`--timeout-seconds` keeps its old meaning. It is a separate limit, and a worker stopped by it fails (`worker_timed_out: true`) whatever its diff does. When the timeout is not longer than the time cap, the timeout applies.

Tokens are counted as the worker runs, from the usage each finished response reports. A response counts only once it has finished, so a run can pass the token cap by a response or two. Once the cap is reached, further requests from the worker are refused. `tokens.counted_for_cap` holds the count, and `tokens.uncounted_responses` counts finished responses that reported no usage, so a nonzero value means the count is low. The caps apply only to the local worker; a hosted record has `local_caps: null`. They are defaults of the command: code that builds a delegation request itself, such as the hybrid runner, runs uncapped unless it sets them.

The command prints one JSON object:

| Field | Meaning |
|---|---|
| `status` | `passed`, `unverified`, `failed`, or `error` when the command could not run the task |
| `pass_kind` | `verified` when the independent rerun ran and passed, `unverified` when the attempt finished in scope but no check ran, and null otherwise |
| `failure_reason` | Why the attempt is `failed`: `out_of_scope`, `no_change`, `check_failed`, `check_error` (the check could not start) or `timeout`. Null for any other status. When several apply, the first in this order is shown. |
| `repo`, `ref` | Repository and resolved Git commit. Hosted delegation records use `git:<commit>` for `repo`, not a filesystem path. |
| `files_changed` | Paths changed by the worker |
| `diff` | Patch, binary-safe |
| `diff_encoding` | `utf-8`, or `base64` for a `localgauge-diff-base64-v1:` payload that keeps non-text bytes |
| `worker_test_runs` | Test commands run by the worker and their results |
| `independent_tests.passed` | Result of a fresh read-only sandbox rerun after files outside allowed paths are restored to the pre-worker baseline |
| `scope.within_allowed_paths` | Whether every change stayed inside `--allowed-path`; `scope.out_of_scope_paths` lists exceptions |
| `tool_errors`, `tokens` | Worker tool errors and token counts |
| `wall_time_seconds` | Total wall time; `worker_wall_time_seconds` covers the worker alone |
| `capped`, `local_caps` | Which local cap stopped the worker (`time`, `tokens` or null), and the caps in force |
| `route`, `escalation`, `attempt_diffs` | Only with `--escalate`; see [Escalation](#escalation) |

An attempt that changes nothing is never a pass. If the check already passes on the starting commit, a worker that hung or did no work would otherwise look successful, so an empty diff gives `status: failed` with `failure_reason: no_change`. `independent_tests.passed` can still be true, because it only reports the check. This applies to runs without a check too. Records written before `failure_reason` existed have no such field and keep the status they were saved with.

Apply a diff only when `status` is `passed`, and `independent_tests.passed` and `scope.within_allowed_paths` are true. Real-task manifests still own hidden patches, mutant checks, structured reviews and recovery-event checks. A generic test command does not replace that stronger acceptance.

A task can turn the rerun off with an explicitly empty solver-command list. Such an attempt has no check, so an in-scope attempt that made a change and did not time out is recorded as `status: unverified` with `pass_kind: unverified`, and its attempt `pass` is null rather than true. The command exits 1 for it, as for a failure. Records written before `pass_kind` existed have no such field: readers treat a `passed` record as `verified` unless `independent_tests.skipped` is true. `evals.schema2.delegation_pass_kind` applies that rule, and loading an old record through the schema adapter fills it in.

The record's `task_set.version` hashes the task, allowed paths and test command. When the solver commands differ from the default, which is advertising only the test command, the hash also includes them, and an explicitly empty list counts as different. A task that omits solver commands, or lists only its test command, keeps the version it had before this rule.

<details class="note" markdown>
<summary>What an orchestrator can do with the result</summary>

An orchestrator can:

1. select a committed repository ref;
2. pass a task, optional plan, allowed paths, test command and timeout;
3. consume `status`, `files_changed`, `diff`, `worker_test_runs`, `tool_errors` and `tokens`;
4. trust `independent_tests.passed` only as the result of a fresh read-only rerun over trusted pre-worker inputs;
5. require `scope.within_allowed_paths` before applying the diff;
6. keep `status: error` distinct from a completed worker failure.

</details>

The command never publishes, merges, deploys or accepts an unbounded path scope.

## Escalation

`--escalate` gives a failed local attempt one more try by a hosted model. It is off unless you pass it.

```bash
./localgauge delegate \
  --repo /path/to/committed/repository \
  --task 'Fix the parser so malformed records are rejected.' \
  --allowed-path src/parser.py \
  --test-command 'python3 -m unittest' \
  --escalate /path/outside/checkout/implement.json \
  --budget-file /path/outside/checkout/budget.json
```

The local worker runs first, with its caps, and is graded as usual. Only a graded failure escalates: a failed check, a change outside the allowed paths, no change, or a cap or timeout that left a failing change. A run that passes, stops with `status: error`, or has no check, does not escalate. A run has no check when its solver commands are an explicit empty list, or when the check could not start.

The hosted attempt starts in a fresh copy of the same commit. The local worker's changes to the allowed paths are copied in first, and changes to other files are left out. The hosted model gets the same task and a short note that says what went wrong with the earlier attempt:

- **The check failed:** it did not pass the host check.
- **Only the scope failed:** it changed files outside the allowed paths, and the check passed once those files were left out.
- **Nothing changed:** it made no change. If the check already passes on the original files, the note says that passing it does not show the task is done.
- **Only the timeout failed it:** it ran out of time, and the check passed on the change it left.

The note also lists the files that were left out, and shows the applied change as a diff. The limit applies to the whole copied change, measured as the bytes of its patch. If that patch is larger than 200,000 bytes, or any file in it is binary, nothing is copied, and the hosted attempt starts from the original files. `--handoff-check-output` also sends the last 40 lines of the check's output, but only when the check failed. It is off by default.

The hosted attempt is graded the same way: the same rerun, the same allowed paths. Your checkout is never changed.

### Set it up

`--escalate` takes a route manifest with the `implement` shape: copy the [single-executor route](../evals/routes/implement.json) outside the checkout, keep its file name, and set the executor's model, caps and `credential_ref` to your approved target. The hosted executor uses the resolver, approval list and budget ledger described in [Hybrid route manifests](route-manifests.md#hosted-executor):

- `LOCALGAUGE_HOSTED_RESOLVER` names the program that returns the endpoint and token.
- `LOCALGAUGE_APPROVED_TARGETS` names the list of approved models, if the model is not the built-in example.
- `--denylist` names a file of terms, one per line, that must not reach the hosted model. Requests, tool output and the hosted record are checked against it, as in the hybrid runner. Without it, only the binding and model-name checks apply.
- If the approved target has a `public_alias`, its real model name is private. A request that contains that name in the task, the handoff note or a file is refused before it is sent. The local model's name is not checked; add it to `--denylist` if it is private.
- `--budget-file` names the request ledger. It counts requests already sent; the manifest's `hosted_request_budget` (all roles) and the executor's `max_requests` set the limits. A fresh ledger is `{"requests":0,"blocked_attempts":0,"connection_failures":0,"connection_failure":false,"roles":{"executor":0}}`.
- Several runs can share one ledger. `hosted_request_budget` caps the ledger's total, across every run, until you reset it. `max_requests` caps each run: the command notes the executor's count when the run starts and counts only the requests sent after that. With `max_requests: 12` and a 150-request budget, each run can send up to 12 requests until the ledger reaches 150. A connection failure still stops every later run until you clear the latch. Don't start two runs on one ledger at the same time: each run's count would include the other's requests.

Before any model call, the command checks the source and resolves the hosted binding. If that fails, the local attempt still runs, and the record says why the hosted attempt could not run.

### Which sources can escalate

A source can escalate only if it is public, or if you list it. Everything else is refused, and the run stays local.

- **Public:** a `--repo` URL counts as public, with `--capture`, when the capture store would label its runs public: the URL is listed in the store's `config/public-remotes.txt` and answers an anonymous `git ls-remote`. A local checkout never counts as public this way, because it can hold commits its remote does not have. List it instead. Without `--capture`, no source counts as public.
- **Listed:** set `LOCALGAUGE_HOSTED_OK_REPOS` to a text file outside this checkout and outside the source repository. Each line is an absolute repository path or a public HTTPS URL. Lines that start with `#` are comments. A path matches the repository's top folder exactly, not a folder inside it. A URL matches only when `--repo` is that URL; case in the host name, a trailing `/` and a trailing `.git` are ignored. A local repository's remotes are not checked against URLs.

Keep the file itself private, like the approval list. Listing a repository means you agree that its task, its allowed paths, the local change and anything the hosted worker's tools can read may go to the hosted model.

### The record

The printed record keeps both attempts.

- The top level is the hosted attempt if it passed. Otherwise it is the local attempt, so the top-level `diff` is the local change when both fail.
- `attempt_diffs` holds both diffs, `local` and `escalation`, when the hosted attempt ran.
- `attempts` has one entry per attempt, each with `route_step` (`local` or `escalation`), its `status`, `failure_reason`, `files_changed`, `capped` and token counts.
- `route` is `local`, `local_then_hosted`, or `local_only_hosted_unavailable`.

`escalation` describes the hosted step:

| Field | Meaning |
|---|---|
| `status` | `passed` or `failed` when the hosted attempt ran. `skipped` when it should not run. `unavailable` when it could not run. |
| `reason` | For `skipped`: `local_passed`, `no_check`, `check_error` (the check could not start), `local_error`, or `private_source` (the source may not escalate, decided before any model call). For `unavailable`: `preflight`, `rate_limited`, `auth_rejected`, `budget`, `provider_error`, `connection_failure`, `protocol_error`, `privacy_refusal` (the hosted executor's privacy check stopped a request or result during the hosted attempt) or `hosted_error`. |
| `detail` | A short explanation, such as why the preflight failed |
| `privacy_refusal` | Only with `reason: "privacy_refusal"`: the stage and rule that refused, as in [hosted privacy refusals](schema.md#hosted-privacy-refusals) |
| `requests`, `tokens` | Hosted requests sent and their token counts |
| `retryable_later` | `true` only for `rate_limited` |
| `handoff` | What was copied in: `status` (`applied`, `empty`, `dropped_too_large` or `dropped_binary`), `bytes`, and `dropped_out_of_scope`, the files left out |
| `local_diff_fate` | How much of the copied change is still in the hosted attempt's final change: `used_as_is` (the hosted attempt changed nothing), `kept` (`kept_share` is at least 0.2), `discarded` (it is below 0.2), `unknown` (the copied change has no lines to compare), or `not_handed_over`. `kept_share` is the fraction, from 0 to 1, of the copied change's added lines (its removed lines, if it adds none) that also appear in the final change, for example `0.75`. Only lines with a letter or digit count, so blank lines and lone brackets don't. Lines must match exactly, so a re-indented line is not counted as kept. A few common lines such as `import re` can match even when the hosted attempt rewrote the change, so a share below 0.2 is labelled `discarded`. Read the share along with the label. `kept_min_share` is the cut-off used for the label. Records with `kept` or `discarded` but no `kept_min_share` used `kept` for any share above 0. `counted: "lines_with_text"` marks a share that counts only lines with a letter or digit. Older records have no `counted` field: for `kept` and `discarded`, their share counted every line, blank lines and brackets included, so don't compare it with newer ones. |
| `model`, `route_sha256` | The hosted model as recorded (its public alias if it has one) and the manifest's hash |
| `policy_version` | A hash of the caps, the manifest, the model, the note and the hand-over limits |

The command exits 0 only when the final `status` is `passed`. If a privacy refusal prevents it from returning a result, it prints a fixed diagnostic to stderr and exits 2. If only the hosted attempt is refused and the local result can still be returned, that result stands with `escalation.reason: "privacy_refusal"`. When the hosted attempt times out, it counts as failed, and its change is graded like any other. A rate limit, a rejected login or a spent budget makes it `unavailable`, and the local result stands. Nothing is retried, and no other hosted model is tried.

With `--capture`, the run record keeps the `escalation` block and `attempts` but no diffs: `attempt_diffs` goes to the transcript with the top-level diff. A run that sent any hosted request counts as hosted, not local, even when the local change is the result, so it never counts toward N3.

## Capture runs in a private store

`--capture` records each run in a private Git store, so real delegated work can be counted later and turned into evaluation tasks. Create the store once:

```bash
./localgauge capture init
```

The store is `~/localgauge-capture` unless `LOCALGAUGE_CAPTURE_STORE` names another path. `capture init` refuses a path inside another Git work tree and adds no Git remote. Back the store up by cloning it to disks or machines you control.

Then add `--capture` to a delegate command, or set `LOCALGAUGE_CAPTURE_STORE` to capture every run. The command still prints the same JSON. It checks the store before the worker starts and exits with code 3 if the capture is refused after the run.

Each capture writes one commit:

- `tasks/<public|private>/<task-id>/` holds `TASK.md` (the task text and plan) and `capture.json` (repository label, start commit, allowed paths, test command and state). A repeated request adds a run to the same task, including a retry after a run that failed during setup: the start commit is resolved before the run. For a Git URL this works only when `--ref` is a full commit SHA. Every task starts as `candidate`.
- `runs/<year>/W<week>/<run-id>.json` holds the delegate record without its diff, tool calls or test output. The repository path becomes a label, and the record adds `task_id`, `diff_sha256`, `started_at` and an `outcome` of `pending`.
- `transcripts/<run-id>.json` keeps the diff, tool calls and test output. Git ignores this directory.

A source is private by default. It is public only when the repository's `origin` (or the `--repo` URL) is a credential-free HTTPS URL listed in `config/public-remotes.txt` and an anonymous `git ls-remote` of it succeeds. A private repository is labelled `private:<directory name>`. Name it differently in the untracked `config/private-repos.json`, as `{"label": "/path/to/repo"}`.

Every file is scanned before it is written. The scan looks for absolute home-directory paths, terms from the file named by `LOCALGAUGE_PUBLIC_DENYLIST` (public sources only, since private captures are never published), and common secret shapes (authorization headers, known key prefixes, private keys, `KEY=` lines, and high-entropy strings on added diff lines). On a hit, the files go to the ignored `quarantine/` directory for review and nothing is committed. The error names the file and the kind of finding, never the value.

The store root holds `NOT-FOR-TRAINING`. Every task, run and transcript carries `"training": "excluded"` and the store's random canary from `config/store.json`. Do not use any file that contains the canary to train or tune a model.

List and count what was captured:

```bash
./localgauge capture list
./localgauge capture count --week 2026-W50
```

`count` reports runs by ISO week (UTC start time), by verdict (`passed`, `unverified`, `failed`, `error`), by outcome and by local or hosted endpoint.

It also shows the week's route mix, which puts every run in one group (`route_mix` in `--json`):

| Group | Runs |
|---|---|
| `solved_locally` | The local attempt passed. |
| `solved_after_escalation` | The local attempt failed and the hosted attempt passed. |
| `escalation_failed` | Both attempts ran and both failed. |
| `escalation_skipped_or_unavailable` | The local attempt did not pass and the hosted attempt did not run: it was skipped (for example, no check or a private source) or unavailable (for example, preflight, budget or a rate limit). |
| `hosted` | A hosted-only run. |
| `local_unsolved` | A local run that did not pass and did not try to escalate. This includes a run that changed nothing. |

`hosted_requests` is the week's total of hosted requests: each run's `escalation.requests`, including requests sent before a hosted attempt stopped. Runs recorded before escalation existed have no `route` or `escalation`. They count by profile: a hosted profile is `hosted` and adds its `tokens.requests`; any other run is `solved_locally` if it passed and `local_unsolved` if not.

## Reconcile runs with what landed

Outcomes start as `pending`. Reconcile compares each pending run with the change that landed:

```bash
./localgauge capture reconcile
./localgauge capture count --week 2026-W50
./localgauge capture override <run-id> --outcome kept --reason "Squashed with an unrelated rename."
```

Reconcile looks for the first commit on the source repository's default branch, after the run started and within 14 days, that touches the run's `files_changed`. It follows first parents, so a squash or merge commit counts as one change. Then it sets the outcome:

| Outcome | When |
|---|---|
| `kept` | That commit's diff on `files_changed` has the same `git patch-id` as the delegate diff. Patch-id ignores whitespace, so whitespace-only edits still count. |
| `reworked` | The diff differs. |
| `rejected` | Nothing landed within 14 days. |
| `no-diff` | The run produced no diff, for example a setup error. |

Only the run's own files are compared, so one squashed pull request that holds several delegate runs on different files keeps each of them. A run that starts from an earlier run's edit to the same file is compared with the whole landed change to that file, so it shows as `reworked` unless the earlier edit was already on the default branch.

Public sources are fetched anonymously into the store's `.git` directory. A private source needs its label in `config/private-repos.json`. Reconcile reads a private repository as it is on disk, so fetch its full history first; a shallow clone leaves runs `pending`. A run stays `pending` when its source or its history can't be read, or when its transcript is gone and its diff hash doesn't match.

The landed change also builds the task. Test files go to `hidden.patch` and other files to `reference.patch`. When both exist, reconcile runs the task's test command in the delegate sandbox at the start commit with `hidden.patch`, then with both patches. A task whose first check fails and whose second passes becomes `ready`. Other tasks stay `candidate`, including tasks whose start commit is missing from the source repository. A landed change with binary files writes no patches, because the scans can't read compressed binary contents.

`capture override` writes `overrides/<run-id>-<time>.json` with the outcome, reason and time. The latest override for a run wins over reconcile. Overrides never edit the run record.

`count` applies overrides and adds, per week, the local share of runs, how many outcomes came from overrides, and N3: the number of distinct tasks with a live local run that passed (`status: passed`, not `unverified`) and was kept. A week is final when none of its runs is `pending`.

A hosted profile never gets a private task. With `--capture`, `delegate` refuses a hosted profile for a private repository before the run starts.
