# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-11-30T21:07:31.184621+00:00`
- Max tokens: `8192`
- Pass rate: 3/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 202.576 | 6 | 0 | 6 | 29593 | 25499 | 4094 | 3280 | 86.166 | no | all passed |
| 2 | pass | 307.123 | 7 | 0 | 7 | 44815 | 36224 | 8591 | 5038 | 80.83 | no | all passed |
| 3 | pass | 263.737 | 6 | 0 | 6 | 33691 | 29598 | 4093 | 4635 | 87.851 | no | all passed |
