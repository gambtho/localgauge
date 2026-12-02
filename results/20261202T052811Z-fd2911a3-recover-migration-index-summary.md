# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-02T05:28:11.002141+00:00`
- Max tokens: `8192`
- Pass rate: 3/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 744.246 | 28 | 4 | 29 | 578291 | 549220 | 29071 | 4940 | 94.973 | no | all passed |
| 2 | pass | 840.86 | 37 | 2 | 38 | 848971 | 818687 | 30284 | 5608 | 96.433 | no | all passed |
| 3 | pass | 802.941 | 36 | 4 | 36 | 763474 | 734395 | 29079 | 5888 | 96.191 | no | all passed |
