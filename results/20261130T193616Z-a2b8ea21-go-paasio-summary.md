# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-11-30T19:36:16.728110+00:00`
- Max tokens: `8192`
- Pass rate: 3/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 269.487 | 8 | 0 | 7 | 42668 | 36905 | 5763 | 3706 | 86.493 | no | all passed |
| 2 | pass | 256.135 | 9 | 0 | 8 | 49743 | 43967 | 5776 | 3537 | 88.388 | no | all passed |
| 3 | pass | 284.37 | 8 | 0 | 7 | 42747 | 36984 | 5763 | 3773 | 86.518 | no | all passed |
