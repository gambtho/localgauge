# Compare two models

`./localgauge compare` reads saved results and says how well a local model does next to a frontier model on the same tasks. It runs no model.

The main number is **relative success, R**: the local model's average task pass rate divided by the frontier model's. If the local model passes 60% and the frontier model 80%, R is 75%. R can go over 100%. Both pass rates are always printed beside it.

A comparison involves up to three models:

- the **usual model**, the local one you run today, which decides what counts as an easy task;
- the **new model**, the local one you're judging;
- the **frontier model**, the hosted one it's measured against.

## Steps

1. Choose the tasks and write them in a [claim set](#claim-set) before any scored run. `evals/claim-sets/public-1.json` is a ready-made one. Don't change it afterwards.
2. Run every task three times with the usual model, using [`--profile compare-1`](getting-started.md#compare-a-hosted-model-with-a-local-one). That profile gives every model the same harness and limits. Tasks in a [private folder](getting-started.md#keep-held-out-tasks-private) need a second run with `--task-root`.
3. Freeze the easy tasks, which are the ones the usual model passes at least two times out of three:

    ```bash
    ./localgauge compare label-easy \
      --claim-set ~/private-results/claim.json \
      --catalogue evals/catalogue.json --catalogue ~/private-tasks/catalogue.json \
      --local results/runs/usual-model ~/private-results/usual-model \
      --output ~/private-results/easy-labels.json
    ```

4. Run every task three times with the new model and with the frontier model, the same way.
5. Print the report:

    ```bash
    ./localgauge compare report \
      --claim-set ~/private-results/claim.json \
      --catalogue evals/catalogue.json --catalogue ~/private-tasks/catalogue.json \
      --local results/runs/new-model ~/private-results/new-model \
      --frontier results/runs/frontier-model ~/private-results/frontier-model \
      --easy-labels ~/private-results/easy-labels.json \
      --cutoffs ~/private-results/cutoffs.json
    ```

With public tasks only, leave out `--catalogue` and use `--claim-set evals/claim-sets/public-1.json`.

`--local` and `--frontier` take any number of files or folders, and search folders and their subfolders. Each must hold one model with one set of settings. Tasks outside the claim set are ignored. Without `--easy-labels` you get R but no tier; without `--cutoffs`, no after-cutoff score.

`--second-frontier PATH` adds another frontier model's R against the first. It shows how far apart two frontier models are, and changes nothing else in the report. `--json` prints JSON.

## Read the verdict

Each tier is `not shown`, `supported` or `confirmed`.

| Tier | R at least | Low end of the interval at least | Tasks at least |
|---|---:|---:|---:|
| 50% supplemental | 50% | 35% | 40 |
| 70% selective replacement | 70% | 50% | 40 |
| 85% daily-use alternative | 85% | 70% | 40 |
| 95% potential default | 95% | 85% | 60 |

`supported` means all the figures in the tier's row are met. `confirmed` means the low end of the interval also reaches the tier itself, such as 70% for the 70% tier. Both also need:

- at least 20 tasks that aren't easy, with R on them at or above the tier's low-end figure;
- at least 20 held-out tasks, with R on them at or above the same figure.

The public claim set has 35 tasks and none are held out, so it can't show a tier without private tasks. The usual model gets an R but never a tier, because it decided which tasks are easy.

`not shown` always comes with its reasons. The whole report has no R when any claim-set task:

- has fewer than three scored attempts from either model;
- ran from different files, shown by `task_version` or `prepared_sha256`, was scored by a different rule, or used different [Pi options](pi-options.md), in any of its six attempts.

A group of tasks also has no R when the frontier model passed under half of its attempts. The tasks are then too hard, or faulty. For the group of all tasks, that rules out every tier.

The 95% interval is for R. It resamples whole repositories 10,000 times with a fixed seed, because tasks from one repository aren't independent. It describes repositories like the ones chosen, not all software work. `python3 scripts/simulate_comparison.py` shows how often made-up models with a known true R come out as `supported`. With 40 tasks and a frontier model that passes 85%, the interval is about ±17 points.

### Attempts that don't count

An attempt that ends on a provider, login, rate-limit, connection or setup failure is listed as an infrastructure stop and isn't scored. Running out of time or tokens is scored as a failure.

When time runs out, the limit cuts off the request in flight, and the record may show that request as failed, even with an HTTP error such as 502. If that request was still running at the limit, the attempt is a failure. It is still a stop if the request before it also failed, or if the last request failed well before the limit, at least 30 seconds short of it, counted from the attempt's first request. A record without request timings counts a cut-off with an HTTP error as a stop.

To replace a stopped attempt, run the task again into a new folder and pass that folder as well. The first three scored attempts count, in the order their runs started. Later ones are listed but not scored, so running a task again can't improve its result.

### Other parts of the report

- **Categories:** one for each catalogue tag. They never give a tier. Under 5 tasks, only the task names. From 5 to 19, both pass rates and R's interval, marked `direction only`. From 20, also R, and `looks viable` if the low end is at least 50%.
- **After cutoff:** both pass rates, R and its interval for tasks whose solution became public after the training cutoffs of the new model and the frontier model. An unknown date or cutoff counts as not after.
- **Rows:** speed, tokens and other measures for each way of working. `local-only` and `frontier-only` are never mixed. `escalated`, a local run handed to a hosted model after it fails, isn't available yet.
- **Flagged runs:** attempts the runner marked for loops, giving up or a bad exit. They are scored as usual.

Private tasks appear as numbers, such as `private-1a2b3c-07`: the first six characters of the set's hash, then the task's place in its catalogue, sorted by name and counted from 1.

## File formats

All of these are JSON with `schema_version: 1`. The report prints the SHA-256 of each one it used, so a change to any of them shows.

### Catalogue

`evals/catalogue.json` describes the committed real tasks. A private set needs its own catalogue, kept beside the tasks and outside Git. Add it with a second `--catalogue`, and name the public one too.

```json
{
  "schema_version": 1,
  "private_set_sha256": "HASH_OF_THE_PRIVATE_SET",
  "tasks": {
    "task-folder-name": {
      "repo": "owner/name",
      "change": "FULL_UPSTREAM_COMMIT_OF_THE_SOLUTION",
      "license": "MIT",
      "held_out": true,
      "tags": ["multi-file", "exploration"],
      "solution_public": {"date": "2026-11-02", "proxy": false, "source": "https://example.com/pull/1"},
      "inferred": ["exploration"],
      "checked_by": ["model-id"]
    }
  }
}
```

| Field | Meaning |
|---|---|
| `private_set_sha256` | The `private_set_sha256` in the set's records, or null for committed tasks. To get it before a run: `python3 -c "import sys; from evals.private_tasks import load_private_tasks as load; print(load(sys.argv[1]).sha256)" ~/private-tasks` |
| `held_out` | Whether the task counts as held out: private, and never used to choose a model, prompt or setting. Keep it true for every model in the first round of scored runs. Set it to false before any later round, or once the task is public. |
| `solution_public` | The day the solution could first be seen: when its pull request was opened, if that's earlier than the commit. `proxy` is true when the date only stands in for that, such as a commit or merge date. `date` can be null. |
| `inferred` | Optional. Tags that are a judgement, not a measurement. |
| `checked_by` | Optional. Models that tried the task to check its text. If one of them is compared, the report repeats the score without those tasks. |

Tags, at most three per task in the public catalogue. A task that fits none has an empty list:

| Tag | Use when |
|---|---|
| `multi-file` | The reference changes 3 or more non-test files |
| `vague-report` | The text describes a symptom, not the cause or the place |
| `exploration` | The text doesn't name the files to change, and finding them means reading several others |
| `planning` | Several designs are possible, and the checks test a structural or interface choice |
| `test-driven` | Failing tests are visible and define the work |
| `recovery` | The obvious first fix fails a visible check |
| `long` | The reference changes 300 or more lines, or has 3 or more dependent steps |
| `large-context` | A correct solution needs about 60K or more tokens of repository text |

### Claim set

```json
{
  "schema_version": 1,
  "id": "my-claim",
  "tasks": ["click-runner-context"],
  "private_sets": [{"sha256": "HASH_OF_THE_PRIVATE_SET"}]
}
```

`tasks` names committed tasks. Each entry in `private_sets` adds that whole set. To add part of it, give the entry its own `tasks` list of task folder names. Keep a claim set that lists private task names outside Git.

The command refuses a claim set with two tasks that share a `repo` and `change`, or more than three tasks from one repository. Private tasks count towards both limits, so a combined claim set may need to drop a public task.

### Training cutoffs

```json
{
  "schema_version": 1,
  "models": {
    "model-id": {"cutoff": "2026-05", "source": "https://example.com/model-card"},
    "other-model": {"cutoff": null}
  }
}
```

Use the model id from the results. A cutoff is `YYYY-MM-DD`, or `YYYY-MM` for the last day of that month. A model that isn't listed counts as unknown. A solution dated on the cutoff day itself doesn't count as after it.
