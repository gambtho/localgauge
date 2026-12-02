# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-11-30T20:42:37.242291+00:00`
- Max tokens: `8192`
- Pass rate: 0/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 493.134 | 4 | 0 | 4 | 20920 | 12857 | 8063 | 8369 | 61.458 | no | test_failed, no_implementation_diff |
| 2 | fail | 496.032 | 4 | 0 | 4 | 20920 | 12857 | 8063 | 8369 | 61.458 | no | test_failed, no_implementation_diff |
| 3 | fail | 502.925 | 4 | 0 | 4 | 20920 | 12857 | 8063 | 8369 | 61.458 | no | test_failed, no_implementation_diff |
