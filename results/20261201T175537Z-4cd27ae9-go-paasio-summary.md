# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-01T17:55:37.507319+00:00`
- Max tokens: `8192`
- Pass rate: 3/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 133.462 | 3 | 0 | 4 | 17097 | 11594 | 5503 | 1869 | 67.813 | no | all passed |
| 2 | pass | 111.489 | 3 | 0 | 4 | 16583 | 11080 | 5503 | 1349 | 66.815 | no | all passed |
| 3 | pass | 112.853 | 3 | 0 | 4 | 16623 | 11120 | 5503 | 1392 | 66.895 | no | all passed |
