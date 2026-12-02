# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-12-01T11:04:32.190783+00:00`
- Max tokens: `8192`
- Pass rate: 1/1

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 430.202 | 6 | 0 | 7 | 58608 | 49537 | 9071 | 6811 | 84.523 | no | all passed |
