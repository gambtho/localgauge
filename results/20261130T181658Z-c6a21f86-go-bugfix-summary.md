# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-11-30T18:16:58.159213+00:00`
- Max tokens: `8192`
- Pass rate: 3/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 115.05 | 3 | 0 | 4 | 13357 | 9881 | 3476 | 2482 | 73.976 | no | all passed |
| 2 | pass | 239.698 | 8 | 2 | 9 | 49093 | 43931 | 5162 | 5430 | 89.485 | no | all passed |
| 3 | pass | 80.526 | 4 | 0 | 5 | 17203 | 13521 | 3682 | 1519 | 78.597 | no | all passed |
