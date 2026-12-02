# Multi-task coding evaluation summary

- Benchmark commit: `7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f`
- Selection seed: `20261130`
- Task count: 10
- Overall pass rate: 8/10 (80.0%)

## Per language

| Language | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go | 3/5 (60.0%) | 2638.181 | 527.636 | 28 / 0 | 31 | 172410 | 32574 | 40626 | timeout: 2 |
| python | 5/5 (100.0%) | 2302.77 | 460.554 | 35 / 0 | 37 | 309007 | 39322 | 42905 | none |

## Per task

| Task | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go-alphametics | 0/1 (0.0%) | 900.268 | 900.268 | 5 / 0 | 6 | 27155 | 4873 | 12922 | timeout: 1 |
| go-octal | 1/1 (100.0%) | 124.571 | 124.571 | 3 / 0 | 4 | 9501 | 3413 | 1786 | none |
| go-paasio | 1/1 (100.0%) | 282.762 | 282.762 | 8 / 0 | 7 | 38506 | 5767 | 4280 | none |
| go-poker | 1/1 (100.0%) | 430.202 | 430.202 | 6 / 0 | 7 | 49537 | 9071 | 6811 | none |
| go-robot-simulator | 0/1 (0.0%) | 900.378 | 900.378 | 6 / 0 | 7 | 47711 | 9450 | 14827 | timeout: 1 |
| python-bowling | 1/1 (100.0%) | 810.396 | 810.396 | 11 / 0 | 11 | 138982 | 13884 | 14551 | none |
| python-list-ops | 1/1 (100.0%) | 221.582 | 221.582 | 5 / 0 | 5 | 20452 | 4073 | 4184 | none |
| python-pig-latin | 1/1 (100.0%) | 485.486 | 485.486 | 5 / 0 | 6 | 36113 | 8608 | 9160 | none |
| python-two-bucket | 1/1 (100.0%) | 613.932 | 613.932 | 7 / 0 | 8 | 74634 | 6001 | 12173 | none |
| python-zipper | 1/1 (100.0%) | 171.374 | 171.374 | 7 / 0 | 7 | 38826 | 6756 | 2837 | none |
