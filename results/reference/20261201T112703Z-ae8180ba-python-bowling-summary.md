# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-12-01T11:27:03.151673+00:00`
- Max tokens: `8192`
- Pass rate: 1/1

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 810.396 | 11 | 0 | 11 | 152866 | 138982 | 13884 | 14551 | 90.918 | no | all passed |
