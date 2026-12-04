# Multi-task coding evaluation summary

- Benchmark commit: `7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f`
- Selection seed: `20261130`
- Task count: 10
- Overall pass rate: 2/30 (6.7%)

## Per language

| Language | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go | 0/15 (0.0%) | 12870.239 | 858.016 | 30 / 0 | 45 | 53742 | 57822 | 75606 | out_of_tokens: 9, timeout: 6 |
| python | 2/15 (13.3%) | 13029.964 | 868.664 | 35 / 0 | 47 | 62192 | 54167 | 68166 | out_of_tokens: 7, timeout: 6 |

## Per task

| Task | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go-alphametics | 0/3 (0.0%) | 2481.813 | 827.271 | 6 / 0 | 9 | 14394 | 13788 | 24918 | out_of_tokens: 3 |
| go-octal | 0/3 (0.0%) | 2344.501 | 781.5 | 6 / 0 | 9 | 13683 | 10470 | 24933 | out_of_tokens: 3 |
| go-paasio | 0/3 (0.0%) | 2641.525 | 880.508 | 6 / 0 | 9 | 12939 | 17232 | 24951 | out_of_tokens: 3 |
| go-poker | 0/3 (0.0%) | 2701.08 | 900.36 | 6 / 0 | 9 | 5163 | 7125 | 375 | timeout: 3 |
| go-robot-simulator | 0/3 (0.0%) | 2701.32 | 900.44 | 6 / 0 | 9 | 7563 | 9207 | 429 | timeout: 3 |
| python-bowling | 0/3 (0.0%) | 2700.863 | 900.288 | 6 / 0 | 9 | 7455 | 9180 | 327 | timeout: 3 |
| python-list-ops | 2/3 (66.7%) | 2644.18 | 881.393 | 8 / 0 | 11 | 17567 | 12899 | 17700 | out_of_tokens: 1 |
| python-pig-latin | 0/3 (0.0%) | 2544.639 | 848.213 | 6 / 0 | 9 | 14979 | 13278 | 24894 | out_of_tokens: 3 |
| python-two-bucket | 0/3 (0.0%) | 2439.555 | 813.185 | 6 / 0 | 9 | 16287 | 11370 | 24876 | out_of_tokens: 3 |
| python-zipper | 0/3 (0.0%) | 2700.727 | 900.242 | 9 / 0 | 9 | 5904 | 7440 | 369 | timeout: 3 |
