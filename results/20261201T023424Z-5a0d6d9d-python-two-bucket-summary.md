# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL`
- Started: `2026-12-01T02:34:24.590887+00:00`
- Max tokens: `8192`
- Pass rate: 0/1

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 326.823 | 3 | 0 | 3 | 9270 | 5527 | 3743 | 8322 | 59.622 | no | test_failed, no_implementation_diff |
