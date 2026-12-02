# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-02T06:23:23.589062+00:00`
- Max tokens: `8192`
- Pass rate: 0/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 900.207 | 19 | 0 | 18 | 337942 | 297248 | 40694 | 2555 | 87.958 | yes | no_submission_diff, structural_check_failed |
| 2 | fail | 900.504 | 19 | 0 | 18 | 337942 | 297248 | 40694 | 2555 | 87.958 | yes | no_submission_diff, structural_check_failed |
| 3 | fail | 900.183 | 19 | 0 | 18 | 337942 | 297248 | 40694 | 2555 | 87.958 | yes | no_submission_diff, structural_check_failed |
