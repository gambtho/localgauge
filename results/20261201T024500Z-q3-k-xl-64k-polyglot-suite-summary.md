# Multi-task coding evaluation summary

- Benchmark commit: `7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f`
- Selection seed: `20261130`
- Task count: 10
- Overall pass rate: 3/10 (30.0%)

## Per language

| Language | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go | 1/5 (20.0%) | 1686.34 | 337.268 | 13 / 0 | 18 | 51940 | 28407 | 41443 | ran_out_of_tokens_or_turns: 4 |
| python | 2/5 (40.0%) | 1448.565 | 289.713 | 19 / 0 | 20 | 69789 | 32323 | 35463 | ran_out_of_tokens_or_turns: 3 |

## Per task

| Task | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go-alphametics | 0/1 (0.0%) | 328.072 | 328.072 | 2 / 0 | 3 | 4900 | 4512 | 8320 | ran_out_of_tokens_or_turns: 1 |
| go-octal | 1/1 (100.0%) | 57.563 | 57.563 | 3 / 0 | 4 | 8855 | 3410 | 1010 | none |
| go-paasio | 0/1 (0.0%) | 332.888 | 332.888 | 2 / 0 | 3 | 4369 | 5644 | 8322 | ran_out_of_tokens_or_turns: 1 |
| go-poker | 0/1 (0.0%) | 340.852 | 340.852 | 2 / 0 | 3 | 4202 | 6409 | 8322 | ran_out_of_tokens_or_turns: 1 |
| go-robot-simulator | 0/1 (0.0%) | 626.965 | 626.965 | 4 / 0 | 5 | 29614 | 8432 | 15469 | ran_out_of_tokens_or_turns: 1 |
| python-bowling | 0/1 (0.0%) | 339.063 | 339.063 | 3 / 0 | 3 | 5619 | 7114 | 8320 | ran_out_of_tokens_or_turns: 1 |
| python-list-ops | 1/1 (100.0%) | 312.106 | 312.106 | 6 / 0 | 6 | 30669 | 10864 | 7295 | none |
| python-pig-latin | 0/1 (0.0%) | 330.059 | 330.059 | 2 / 0 | 3 | 5102 | 4375 | 8312 | ran_out_of_tokens_or_turns: 1 |
| python-two-bucket | 0/1 (0.0%) | 326.823 | 326.823 | 3 / 0 | 3 | 5527 | 3743 | 8322 | ran_out_of_tokens_or_turns: 1 |
| python-zipper | 1/1 (100.0%) | 140.514 | 140.514 | 5 / 0 | 5 | 22872 | 6227 | 3214 | none |
