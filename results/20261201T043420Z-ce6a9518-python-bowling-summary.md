# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-IQ4_XS`
- Started: `2026-12-01T04:34:20.737520+00:00`
- Max tokens: `8192`
- Pass rate: 0/1

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 393.822 | 3 | 0 | 4 | 21019 | 12935 | 8084 | 8354 | 61.54 | no | test_failed, no_implementation_diff |
