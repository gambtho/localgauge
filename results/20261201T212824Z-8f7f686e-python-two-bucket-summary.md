# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-01T21:28:24.658119+00:00`
- Max tokens: `8192`
- Pass rate: 2/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 717.45 | 3 | 0 | 4 | 18553 | 14803 | 3750 | 5725 | 79.788 | no | all passed |
| 2 | fail | 900.107 | 2 | 0 | 3 | 5420 | 2514 | 2906 | 114 | 46.384 | yes | test_failed, no_implementation_diff |
| 3 | pass | 789.036 | 3 | 0 | 4 | 19322 | 15572 | 3750 | 6438 | 80.592 | no | all passed |
