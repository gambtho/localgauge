# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-11-30T19:05:20.011345+00:00`
- Max tokens: `8192`
- Pass rate: 0/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 503.727 | 2 | 0 | 3 | 9412 | 4900 | 4512 | 8320 | 52.061 | no | test_failed, no_implementation_diff |
| 2 | fail | 471.571 | 2 | 0 | 3 | 9412 | 4900 | 4512 | 8320 | 52.061 | no | test_failed, no_implementation_diff |
| 3 | fail | 500.327 | 2 | 0 | 3 | 9412 | 4900 | 4512 | 8320 | 52.061 | no | test_failed, no_implementation_diff |
