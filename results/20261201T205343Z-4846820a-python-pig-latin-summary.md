# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-01T20:53:43.903103+00:00`
- Max tokens: `8192`
- Pass rate: 3/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 861.347 | 3 | 0 | 4 | 17293 | 8845 | 8448 | 5095 | 51.148 | no | all passed |
| 2 | pass | 749.042 | 3 | 0 | 4 | 19408 | 15022 | 4386 | 5721 | 77.401 | no | all passed |
| 3 | pass | 469.137 | 3 | 0 | 4 | 15925 | 9555 | 6370 | 2236 | 60.0 | no | all passed |
