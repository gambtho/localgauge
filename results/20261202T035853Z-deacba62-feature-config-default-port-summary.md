# Go bug-fix evaluation

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `caveman-so/caveling-2-mini-GGUF:Q4_K_M`
- Started: `2026-12-02T03:58:53.451289+00:00`
- Max tokens: `8192`
- Pass rate: 2/3

| Attempt | Result | Wall s | Tools | Tool errors | Requests | Prompt | Cached | New | Generated | Cache % | Intervention | Criteria |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | pass | 889.452 | 33 | 1 | 34 | 848338 | 819197 | 29141 | 7759 | 96.565 | no | all passed |
| 2 | pass | 756.25 | 28 | 1 | 29 | 669907 | 641652 | 28255 | 5852 | 95.782 | no | all passed |
| 3 | fail | 896.046 | 37 | 1 | 38 | 990398 | 960512 | 29886 | 7553 | 96.982 | no | diff_out_of_scope |
