# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-11-30T20:17:16.428068+00:00`
- Max tokens: `8192`
- Pass rate: 0/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 494.295 | 2 | 0 | 3 | 13903 | 5706 | 8197 | 8340 | 41.042 | no | test_failed, no_implementation_diff |
| 2 | fail | 500.391 | 2 | 0 | 3 | 13903 | 5706 | 8197 | 8340 | 41.042 | no | test_failed, no_implementation_diff |
| 3 | fail | 497.378 | 2 | 0 | 3 | 13903 | 5706 | 8197 | 8340 | 41.042 | no | test_failed, no_implementation_diff |
