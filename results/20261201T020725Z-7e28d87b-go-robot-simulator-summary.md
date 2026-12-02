# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL`
- Started: `2026-12-01T02:07:25.458475+00:00`
- Max tokens: `8192`
- Pass rate: 0/1

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 626.965 | 4 | 0 | 5 | 38046 | 29614 | 8432 | 15469 | 77.837 | no | test_failed, no_implementation_diff |
