# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-01T20:40:29.488384+00:00`
- Max tokens: `8192`
- Pass rate: 3/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 276.432 | 4 | 0 | 4 | 13615 | 9580 | 4035 | 1235 | 70.364 | no | all passed |
| 2 | pass | 261.285 | 4 | 0 | 4 | 13439 | 9404 | 4035 | 1069 | 69.975 | no | all passed |
| 3 | pass | 255.688 | 4 | 0 | 4 | 13402 | 9367 | 4035 | 1035 | 69.893 | no | all passed |
