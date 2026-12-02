# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-11-30T19:50:18.030712+00:00`
- Max tokens: `8192`
- Pass rate: 1/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 595.185 | 7 | 1 | 8 | 86753 | 76490 | 10263 | 9003 | 88.17 | no | all passed |
| 2 | fail | 510.226 | 2 | 0 | 3 | 10611 | 4202 | 6409 | 8322 | 39.6 | no | test_failed, no_implementation_diff |
| 3 | fail | 484.416 | 3 | 0 | 4 | 17327 | 10866 | 6461 | 8450 | 62.711 | no | test_failed, no_implementation_diff |
