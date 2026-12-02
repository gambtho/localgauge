# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-01T18:20:38.644200+00:00`
- Max tokens: `8192`
- Pass rate: 0/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 900.27 | 2 | 0 | 3 | 5571 | 2583 | 2988 | 148 | 46.365 | yes | test_failed, no_implementation_diff |
| 2 | fail | 900.433 | 2 | 0 | 3 | 5571 | 2583 | 2988 | 148 | 46.365 | yes | test_failed, no_implementation_diff |
| 3 | fail | 900.315 | 2 | 0 | 3 | 5571 | 2583 | 2988 | 148 | 46.365 | yes | test_failed, no_implementation_diff |
