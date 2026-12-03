# Results

`reference/` contains committed Localgauge measurements published with the repository. Keep its filenames stable so measurement notes and historical links remain valid.

Everything else under `results/` is caller-owned generated output and is ignored by Git. A suite run defaults to a timestamped directory under `results/runs/<timestamp>-<model-slug>/` containing task JSON, task summaries, `summary.json`, and `summary.md`.

Do not treat `reference/` as a destination for new local runs. Compare new runs with reference evidence only when the task selection, token budget, attempt count, endpoint behavior, and hardware caveats are understood.
