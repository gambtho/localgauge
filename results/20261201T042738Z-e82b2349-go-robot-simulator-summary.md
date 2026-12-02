# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-IQ4_XS`
- Started: `2026-12-01T04:27:38.853775+00:00`
- Max tokens: `8192`
- Pass rate: 0/1

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 392.599 | 2 | 0 | 3 | 13901 | 5704 | 8197 | 8339 | 41.033 | no | test_failed, no_implementation_diff |
