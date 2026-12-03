# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `Dirk-Qwen3.8-27B-UD-IQ4_XS`
- Started: `2026-12-03T17:27:14.002712+00:00`
- Max tokens: `8192`
- Pass rate: 2/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Intervention reasons | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---|
| 1 | pass | 868.6 | 8 | 1 | 8 | 58150 | 52327 | 5823 | 5214 | 89.986 | no | none | all passed |
| 2 | fail | 900.102 | 6 | 1 | 6 | 26109 | 17436 | 8673 | 4792 | 66.782 | yes | timeout | test_failed |
| 3 | pass | 900.297 | 14 | 4 | 14 | 102430 | 96463 | 5967 | 5329 | 94.175 | yes | timeout | all passed |
