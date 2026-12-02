# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-12-01T10:14:19.323367+00:00`
- Max tokens: `8192`
- Pass rate: 1/1

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 181.797 | 5 | 0 | 5 | 24853 | 20780 | 4073 | 4350 | 83.612 | no | all passed |
