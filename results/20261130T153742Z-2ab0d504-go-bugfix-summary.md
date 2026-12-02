# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-11-30T15:37:42.931157+00:00`
- Pass rate: 1/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 94.541 | 6 | 0 | 7 | 28194 | 23719 | 4475 | 1735 | 84.128 | no | all passed |
| 2 | fail | 213.178 | 9 | 2 | 10 | 51979 | 47548 | 4431 | 4844 | 91.475 | no | go_test_failed |
| 3 | fail | 60.598 | 2 | 0 | 3 | 7375 | 4121 | 3254 | 1141 | 55.878 | no | go_test_failed, no_implementation_diff |
