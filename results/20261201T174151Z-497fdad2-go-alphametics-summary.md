# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-01T17:41:51.676809+00:00`
- Max tokens: `8192`
- Pass rate: 3/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 164.454 | 5 | 0 | 6 | 30058 | 24462 | 5596 | 2224 | 81.383 | no | all passed |
| 2 | pass | 224.359 | 4 | 0 | 5 | 26341 | 21786 | 4555 | 4170 | 82.708 | no | all passed |
| 3 | pass | 169.041 | 4 | 1 | 5 | 22703 | 16248 | 6455 | 2275 | 71.568 | no | all passed |
