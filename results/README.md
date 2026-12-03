# Results

`reference/` contains committed measurements. Keep filenames stable because notes and historical links depend on them.

Everything else under `results/` is caller-owned generated output and is ignored by Git. A suite run defaults to `results/runs/<timestamp>-<model-slug>/` with task JSON, task summaries, `summary.json` and `summary.md`.

Put new local runs elsewhere. Compare them with reference evidence only when task selection, token budget, attempts, endpoint behavior and hardware caveats match.
