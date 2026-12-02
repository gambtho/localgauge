# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-11-30T21:20:25.756796+00:00`
- Max tokens: `8192`
- Pass rate: 3/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 415.884 | 6 | 0 | 7 | 52958 | 42513 | 10445 | 6929 | 80.277 | no | all passed |
| 2 | pass | 351.296 | 6 | 0 | 7 | 47970 | 38808 | 9162 | 5654 | 80.901 | no | all passed |
| 3 | pass | 302.729 | 6 | 0 | 7 | 43809 | 35940 | 7869 | 4879 | 82.038 | no | all passed |
