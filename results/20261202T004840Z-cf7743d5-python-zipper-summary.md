# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-02T00:48:40.213793+00:00`
- Max tokens: `8192`
- Pass rate: 3/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 149.424 | 4 | 0 | 5 | 26415 | 20210 | 6205 | 1708 | 76.51 | no | all passed |
| 2 | pass | 161.321 | 4 | 0 | 5 | 26824 | 20619 | 6205 | 1942 | 76.868 | no | all passed |
| 3 | pass | 146.215 | 4 | 0 | 5 | 26272 | 20067 | 6205 | 1679 | 76.382 | no | all passed |
