# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-01T19:58:29.094609+00:00`
- Max tokens: `8192`
- Pass rate: 1/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 900.298 | 3 | 0 | 3 | 5475 | 2547 | 2928 | 128 | 46.521 | yes | test_failed, no_implementation_diff |
| 2 | pass | 718.148 | 5 | 0 | 5 | 34886 | 27744 | 7142 | 4114 | 79.528 | no | all passed |
| 3 | fail | 900.101 | 3 | 0 | 3 | 5475 | 2547 | 2928 | 128 | 46.521 | yes | test_failed, no_implementation_diff |
