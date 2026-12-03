# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-12-01T11:44:16.347198+00:00`
- Max tokens: `8192`
- Pass rate: 1/1

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 485.486 | 5 | 0 | 6 | 44721 | 36113 | 8608 | 9160 | 80.752 | no | all passed |
