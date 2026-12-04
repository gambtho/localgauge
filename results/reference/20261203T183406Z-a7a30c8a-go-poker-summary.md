# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `Dirk-Qwen3.8-27B-UD-IQ4_XS`
- Started: `2026-12-03T18:34:06.923271+00:00`
- Max tokens: `8192`
- Pass rate: 1/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Intervention reasons | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---|
| 1 | pass | 493.785 | 7 | 0 | 6 | 36927 | 30570 | 6357 | 2705 | 82.785 | no | none | all passed |
| 2 | fail | 900.483 | 9 | 1 | 7 | 37822 | 30869 | 6953 | 4029 | 81.617 | yes | timeout | test_failed |
| 3 | fail | 900.258 | 7 | 0 | 6 | 28453 | 22145 | 6308 | 4823 | 77.83 | yes | timeout | test_failed |
