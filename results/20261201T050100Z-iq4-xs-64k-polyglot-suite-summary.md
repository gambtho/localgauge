# Multi-task coding evaluation summary

- Benchmark commit: `7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f`
- Selection seed: `20261130`
- Task count: 10
- Overall pass rate: 6/10 (60.0%)

## Per language

| Language | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go | 3/5 (60.0%) | 1555.259 | 311.052 | 25 / 1 | 27 | 179452 | 28784 | 32907 | ran_out_of_tokens_or_turns: 2 |
| python | 3/5 (60.0%) | 1553.335 | 310.667 | 22 / 0 | 25 | 113853 | 34399 | 30973 | ran_out_of_tokens_or_turns: 2 |

## Per task

| Task | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go-alphametics | 0/1 (0.0%) | 350.225 | 350.225 | 2 / 0 | 3 | 4900 | 4512 | 8320 | ran_out_of_tokens_or_turns: 1 |
| go-octal | 1/1 (100.0%) | 84.663 | 84.663 | 3 / 0 | 4 | 9033 | 3410 | 1408 | none |
| go-paasio | 1/1 (100.0%) | 235.434 | 235.434 | 6 / 0 | 7 | 42616 | 5973 | 4341 | none |
| go-poker | 1/1 (100.0%) | 492.338 | 492.338 | 12 / 1 | 10 | 117199 | 6692 | 10499 | none |
| go-robot-simulator | 0/1 (0.0%) | 392.599 | 392.599 | 2 / 0 | 3 | 5704 | 8197 | 8339 | ran_out_of_tokens_or_turns: 1 |
| python-bowling | 0/1 (0.0%) | 393.822 | 393.822 | 3 / 0 | 4 | 12935 | 8084 | 8354 | ran_out_of_tokens_or_turns: 1 |
| python-list-ops | 1/1 (100.0%) | 183.554 | 183.554 | 6 / 0 | 6 | 27153 | 4120 | 3806 | none |
| python-pig-latin | 1/1 (100.0%) | 457.329 | 457.329 | 6 / 0 | 7 | 47975 | 12229 | 8634 | none |
| python-two-bucket | 0/1 (0.0%) | 401.103 | 401.103 | 2 / 0 | 3 | 5550 | 3739 | 8306 | ran_out_of_tokens_or_turns: 1 |
| python-zipper | 1/1 (100.0%) | 117.527 | 117.527 | 5 / 0 | 5 | 20240 | 6227 | 1873 | none |
