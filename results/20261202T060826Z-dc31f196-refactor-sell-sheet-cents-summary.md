# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-02T06:08:26.331603+00:00`
- Max tokens: `8192`
- Pass rate: 3/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 290.061 | 17 | 2 | 18 | 181450 | 169287 | 12163 | 2441 | 93.297 | no | all passed |
| 2 | pass | 288.726 | 17 | 2 | 18 | 181414 | 169251 | 12163 | 2428 | 93.295 | no | all passed |
| 3 | pass | 289.531 | 17 | 2 | 18 | 181450 | 169287 | 12163 | 2444 | 93.297 | no | all passed |
