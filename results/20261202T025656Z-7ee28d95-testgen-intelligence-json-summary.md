# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-02T02:56:56.711826+00:00`
- Max tokens: `8192`
- Pass rate: 3/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 280.722 | 5 | 0 | 6 | 27551 | 23550 | 4001 | 4437 | 85.478 | no | all passed |
| 2 | pass | 313.837 | 5 | 0 | 6 | 28615 | 24614 | 4001 | 5115 | 86.018 | no | all passed |
| 3 | pass | 313.165 | 5 | 0 | 6 | 28885 | 24884 | 4001 | 5124 | 86.149 | no | all passed |
