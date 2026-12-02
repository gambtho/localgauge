# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-02T02:38:22.684826+00:00`
- Max tokens: `8192`
- Pass rate: 0/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | fail | 352.257 | 17 | 1 | 18 | 174186 | 162294 | 11892 | 3696 | 93.173 | no | behavioral_test_failed |
| 2 | fail | 375.525 | 17 | 1 | 18 | 174188 | 162296 | 11892 | 3679 | 93.173 | no | behavioral_test_failed |
| 3 | fail | 353.614 | 17 | 1 | 18 | 174186 | 162294 | 11892 | 3696 | 93.173 | no | behavioral_test_failed |
