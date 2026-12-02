# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-11-30T21:38:17.110156+00:00`
- Max tokens: `8192`
- Pass rate: 1/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 506.4 | 6 | 0 | 7 | 59635 | 54900 | 4735 | 8572 | 92.06 | no | all passed |
| 2 | fail | 510.959 | 2 | 0 | 3 | 9239 | 5525 | 3714 | 8306 | 59.801 | no | test_failed, no_implementation_diff |
| 3 | fail | 487.885 | 2 | 0 | 3 | 9239 | 5525 | 3714 | 8306 | 59.801 | no | test_failed, no_implementation_diff |
