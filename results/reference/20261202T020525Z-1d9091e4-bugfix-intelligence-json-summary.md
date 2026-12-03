# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-02T02:05:25.333855+00:00`
- Max tokens: `8192`
- Pass rate: 3/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 634.972 | 30 | 0 | 31 | 504373 | 482230 | 22143 | 4632 | 95.61 | no | all passed |
| 2 | pass | 616.418 | 29 | 0 | 30 | 477791 | 455698 | 22093 | 4424 | 95.376 | no | all passed |
| 3 | pass | 690.841 | 32 | 0 | 33 | 560321 | 537775 | 22546 | 5576 | 95.976 | no | all passed |
