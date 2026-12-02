# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-02T03:13:31.855446+00:00`
- Max tokens: `8192`
- Pass rate: 0/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 900.295 | 12 | 1 | 13 | 101175 | 95426 | 5749 | 9074 | 94.318 | yes | behavioral_test_failed, no_submission_diff |
| 2 | fail | 900.343 | 14 | 0 | 15 | 152412 | 141248 | 11164 | 10307 | 92.675 | yes | behavioral_test_failed, no_submission_diff |
| 3 | fail | 900.462 | 20 | 1 | 21 | 213572 | 205546 | 8026 | 11590 | 96.242 | yes | behavioral_test_failed, no_submission_diff |
