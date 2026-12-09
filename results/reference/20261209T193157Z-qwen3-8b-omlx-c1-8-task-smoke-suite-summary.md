# Multi-task coding evaluation summary

- Benchmark commit: `7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f`
- Selection seed: `20261130`
- Task count: 8
- Overall pass rate: 1/8 (12.5%)

## Per language

| Language | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go | 0/4 (0.0%) | 130.563 | 32.641 | 13 / 1 | unknown | unknown | unknown | unknown | no_edit: 3, tool_error: 1 |
| python | 1/4 (25.0%) | 117.672 | 29.418 | 5 / 1 | unknown | unknown | unknown | unknown | no_edit: 3 |

## Per task

| Task | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go-alphametics | 0/1 (0.0%) | 45.085 | 45.085 | 0 / 0 | unknown | unknown | unknown | unknown | no_edit: 1 |
| go-octal | 0/1 (0.0%) | 14.84 | 14.84 | 2 / 0 | 3 | 4608 | 1088 | 246 | no_edit: 1 |
| go-paasio | 0/1 (0.0%) | 50.84 | 50.84 | 10 / 1 | 11 | 22528 | 3024 | 1208 | tool_error: 1 |
| go-poker | 0/1 (0.0%) | 19.798 | 19.798 | 1 / 0 | 2 | 1280 | 221 | 54 | no_edit: 1 |
| python-list-ops | 1/1 (100.0%) | 25.373 | 25.373 | 3 / 1 | 4 | 6400 | 1670 | 564 | none |
| python-pig-latin | 0/1 (0.0%) | 15.551 | 15.551 | 0 / 0 | unknown | unknown | unknown | unknown | no_edit: 1 |
| python-two-bucket | 0/1 (0.0%) | 44.62 | 44.62 | 1 / 0 | 2 | 3328 | 1896 | 1073 | no_edit: 1 |
| python-zipper | 0/1 (0.0%) | 32.128 | 32.128 | 1 / 0 | 2 | 2816 | 1271 | 777 | no_edit: 1 |
