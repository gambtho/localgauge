# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Started: `2026-12-01T11:11:52.616651+00:00`
- Max tokens: `8192`
- Pass rate: 0/1

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 900.378 | 6 | 0 | 7 | 57161 | 47711 | 9450 | 14827 | 83.468 | yes | test_failed |
