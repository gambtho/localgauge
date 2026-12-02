# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-IQ4_XS`
- Started: `2026-12-01T04:51:37.310036+00:00`
- Max tokens: `8192`
- Pass rate: 0/1

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 401.103 | 2 | 0 | 3 | 9289 | 5550 | 3739 | 8306 | 59.748 | no | test_failed, no_implementation_diff |
