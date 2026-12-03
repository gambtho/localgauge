# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-02T07:10:20.303216+00:00`
- Max tokens: `8192`
- Pass rate: 0/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 900.477 | 22 | 0 | 23 | 441134 | 411267 | 29867 | 7473 | 93.229 | yes | behavioral_test_failed, plan_step_failed, structural_check_failed |
| 2 | fail | 900.428 | 20 | 0 | 21 | 383658 | 354774 | 28884 | 7206 | 92.471 | yes | behavioral_test_failed, plan_step_failed, structural_check_failed |
| 3 | fail | 900.112 | 23 | 0 | 23 | 471970 | 442552 | 29418 | 7706 | 93.767 | yes | behavioral_test_failed, plan_step_failed, structural_check_failed |
