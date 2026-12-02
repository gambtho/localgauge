# Source and selection

The fixtures under this directory are copied from Aider Polyglot benchmark commit `7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f` (https://github.com/Aider-AI/polyglot-benchmark), using Aider harness commit `5dc9490bb35f9729ef2c95d00a19ccd30c26339c` for task-shape conventions. Exercises originate in Exercism language tracks and remain copyright Exercism; see [LICENSE](LICENSE).

Selection was fixed before any suite model run. For each language, task directories were sorted by name and sampled with Python's `random.Random(f"{seed}:LANGUAGE") .sample(names, 5)`. Seed: `20261130`.

- Go: alphametics, octal, paasio, poker, robot-simulator
- Python: bowling, list-ops, pig-latin, two-bucket, zipper

No task was swapped after selection. The copied files are only instructions, starting stubs, support source, module metadata, and tests needed by the existing evaluator. Example solutions and generated metadata were not copied.
