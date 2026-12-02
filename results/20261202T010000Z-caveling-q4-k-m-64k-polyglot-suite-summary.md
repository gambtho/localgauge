# Multi-task coding evaluation summary

- Benchmark commit: `7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f`
- Selection seed: `20261130`
- Task count: 10
- Overall pass rate: 24/30 (80.0%)

## Per language

| Language | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go | 12/15 (80.0%) | 4900.047 | 326.67 | 56 / 5 | 71 | 313981 | 81287 | 34306 | timeout: 3 |
| python | 12/15 (80.0%) | 8255.031 | 550.335 | 52 / 0 | 61 | 188396 | 73328 | 38367 | timeout: 3 |

## Per task

| Task | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go-alphametics | 3/3 (100.0%) | 557.854 | 185.951 | 13 / 1 | 16 | 62496 | 16606 | 8669 | none |
| go-octal | 3/3 (100.0%) | 197.599 | 65.866 | 9 / 0 | 12 | 24508 | 8964 | 2109 | none |
| go-paasio | 3/3 (100.0%) | 357.804 | 119.268 | 9 / 0 | 12 | 33794 | 16509 | 4610 | none |
| go-poker | 3/3 (100.0%) | 1085.772 | 361.924 | 19 / 4 | 22 | 185434 | 30244 | 18474 | none |
| go-robot-simulator | 0/3 (0.0%) | 2701.018 | 900.339 | 6 / 0 | 9 | 7749 | 8964 | 444 | timeout: 3 |
| python-bowling | 1/3 (33.3%) | 2518.547 | 839.516 | 11 / 0 | 11 | 32838 | 12998 | 4370 | timeout: 2 |
| python-list-ops | 3/3 (100.0%) | 793.405 | 264.468 | 12 / 0 | 12 | 28351 | 12105 | 3339 | none |
| python-pig-latin | 3/3 (100.0%) | 2079.526 | 693.175 | 9 / 0 | 12 | 33422 | 19204 | 13052 | none |
| python-two-bucket | 2/3 (66.7%) | 2406.593 | 802.198 | 8 / 0 | 11 | 32889 | 10406 | 12277 | timeout: 1 |
| python-zipper | 3/3 (100.0%) | 456.96 | 152.32 | 12 / 0 | 15 | 60896 | 18615 | 5329 | none |
