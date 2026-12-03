# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `Dirk-Qwen3.8-27B-UD-IQ4_XS`
- Started: `2026-12-03T19:12:48.347792+00:00`
- Max tokens: `8192`
- Pass rate: 0/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Intervention reasons | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---|
| 1 | fail | 900.126 | 6 | 0 | 3 | 6044 | 2725 | 3319 | 224 | 45.086 | yes | timeout | test_failed, no_implementation_diff |
| 2 | fail | 900.237 | 6 | 0 | 3 | 6044 | 2725 | 3319 | 225 | 45.086 | yes | timeout | test_failed, no_implementation_diff |
| 3 | fail | 900.071 | 6 | 0 | 3 | 6044 | 2725 | 3319 | 225 | 45.086 | yes | timeout | test_failed, no_implementation_diff |
