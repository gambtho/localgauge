# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-02T04:41:35.862295+00:00`
- Max tokens: `8192`
- Pass rate: 0/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 900.489 | 9 | 0 | 10 | 126871 | 83929 | 42942 | 995 | 66.153 | yes | review_submission_missing |
| 2 | fail | 900.531 | 9 | 0 | 10 | 126871 | 83929 | 42942 | 995 | 66.153 | yes | review_submission_missing |
| 3 | fail | 900.439 | 9 | 0 | 10 | 126871 | 83929 | 42942 | 995 | 66.153 | yes | review_submission_missing |
