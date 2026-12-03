# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-11-30T22:03:23.767278+00:00`
- Max tokens: `8192`
- Pass rate: 2/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 175.43 | 5 | 0 | 5 | 28085 | 21883 | 6202 | 2759 | 77.917 | no | all passed |
| 2 | pass | 216.483 | 7 | 0 | 7 | 48174 | 41201 | 6973 | 3060 | 85.525 | no | all passed |
| 3 | fail | 559.655 | 4 | 0 | 4 | 17573 | 10959 | 6614 | 8437 | 62.363 | no | test_failed, no_implementation_diff |
