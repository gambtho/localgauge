# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-12-01T10:26:43.578416+00:00`
- Max tokens: `8192`
- Pass rate: 1/1

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 154.591 | 6 | 0 | 6 | 36331 | 29644 | 6687 | 2944 | 81.594 | no | all passed |
