# Multi-task coding evaluation summary

- Benchmark commit: `7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f`
- Selection seed: `20261130`
- Task count: 5
- Overall pass rate: 9/15 (60.0%)

## Per language

| Language | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go | 9/15 (60.0%) | 8923.635 | 594.909 | 102 / 7 | 89 | 363780 | 74781 | 34264 | timeout: 6 |

## Per task

| Task | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go-alphametics | 2/3 (66.7%) | 2668.999 | 889.666 | 28 / 6 | 28 | 166226 | 20463 | 15335 | timeout: 1 |
| go-octal | 3/3 (100.0%) | 383.084 | 127.695 | 12 / 0 | 15 | 34245 | 8805 | 2034 | none |
| go-paasio | 3/3 (100.0%) | 876.592 | 292.197 | 21 / 0 | 18 | 71550 | 15938 | 4664 | none |
| go-poker | 1/3 (33.3%) | 2294.526 | 764.842 | 23 / 1 | 19 | 83584 | 19618 | 11557 | timeout: 2 |
| go-robot-simulator | 0/3 (0.0%) | 2700.434 | 900.145 | 18 / 0 | 9 | 8175 | 9957 | 674 | timeout: 3 |
