# Multi-task coding evaluation summary

- Benchmark commit: `7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f`
- Selection seed: `20261130`
- Task count: 10
- Overall pass rate: 16/30 (53.3%)

## Per language

| Language | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go | 7/15 (46.7%) | 5691.589 | 379.439 | 60 / 1 | 69 | 277873 | 88882 | 90825 | ran_out_of_tokens_or_turns: 8 |
| python | 9/15 (60.0%) | 5792.248 | 386.15 | 75 / 0 | 81 | 387146 | 100395 | 94962 | ran_out_of_tokens_or_turns: 6 |

## Per task

| Task | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go-alphametics | 0/3 (0.0%) | 1475.625 | 491.875 | 6 / 0 | 9 | 14700 | 13536 | 24960 | ran_out_of_tokens_or_turns: 3 |
| go-octal | 3/3 (100.0%) | 324.081 | 108.027 | 11 / 0 | 14 | 36641 | 10320 | 4054 | none |
| go-paasio | 3/3 (100.0%) | 809.992 | 269.997 | 25 / 0 | 22 | 117856 | 17302 | 11016 | none |
| go-poker | 1/3 (33.3%) | 1589.827 | 529.942 | 12 / 1 | 15 | 91558 | 23133 | 25775 | ran_out_of_tokens_or_turns: 2 |
| go-robot-simulator | 0/3 (0.0%) | 1492.064 | 497.355 | 6 / 0 | 9 | 17118 | 24591 | 25020 | ran_out_of_tokens_or_turns: 3 |
| python-bowling | 0/3 (0.0%) | 1492.091 | 497.364 | 12 / 0 | 12 | 38571 | 24189 | 25107 | ran_out_of_tokens_or_turns: 3 |
| python-list-ops | 3/3 (100.0%) | 773.436 | 257.812 | 19 / 0 | 19 | 91321 | 16778 | 12953 | none |
| python-pig-latin | 3/3 (100.0%) | 1069.909 | 356.636 | 18 / 0 | 21 | 117261 | 27476 | 17462 | none |
| python-two-bucket | 1/3 (33.3%) | 1505.244 | 501.748 | 10 / 0 | 13 | 65950 | 12163 | 25184 | ran_out_of_tokens_or_turns: 2 |
| python-zipper | 2/3 (66.7%) | 951.568 | 317.189 | 16 / 0 | 16 | 74043 | 19789 | 14256 | ran_out_of_tokens_or_turns: 1 |
