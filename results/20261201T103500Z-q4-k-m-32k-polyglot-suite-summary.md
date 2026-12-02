# Multi-task coding evaluation summary

- Benchmark commit: `7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f`
- Selection seed: `20261130`
- Task count: 10
- Overall pass rate: 6/10 (60.0%)

## Per language

| Language | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go | 3/5 (60.0%) | 1257.966 | 251.593 | 27 / 0 | 30 | 148311 | 33834 | 28168 | ran_out_of_tokens_or_turns: 2 |
| python | 3/5 (60.0%) | 1248.019 | 249.604 | 22 / 0 | 24 | 99951 | 26105 | 28332 | ran_out_of_tokens_or_turns: 2 |

## Per task

| Task | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go-alphametics | 0/1 (0.0%) | 336.101 | 336.101 | 2 / 0 | 3 | 4903 | 4515 | 8320 | ran_out_of_tokens_or_turns: 1 |
| go-octal | 1/1 (100.0%) | 82.264 | 82.264 | 6 / 0 | 7 | 23779 | 3747 | 1493 | none |
| go-paasio | 1/1 (100.0%) | 166.946 | 166.946 | 9 / 0 | 8 | 42415 | 5778 | 3158 | none |
| go-poker | 1/1 (100.0%) | 322.39 | 322.39 | 8 / 0 | 9 | 71505 | 11594 | 6857 | none |
| go-robot-simulator | 0/1 (0.0%) | 350.265 | 350.265 | 2 / 0 | 3 | 5709 | 8200 | 8340 | ran_out_of_tokens_or_turns: 1 |
| python-bowling | 0/1 (0.0%) | 350.798 | 350.798 | 3 / 0 | 3 | 5622 | 7117 | 8320 | ran_out_of_tokens_or_turns: 1 |
| python-list-ops | 1/1 (100.0%) | 181.797 | 181.797 | 5 / 0 | 5 | 20780 | 4073 | 4350 | none |
| python-pig-latin | 1/1 (100.0%) | 192.494 | 192.494 | 6 / 0 | 7 | 38352 | 4486 | 4412 | none |
| python-two-bucket | 0/1 (0.0%) | 368.339 | 368.339 | 2 / 0 | 3 | 5553 | 3742 | 8306 | ran_out_of_tokens_or_turns: 1 |
| python-zipper | 1/1 (100.0%) | 154.591 | 154.591 | 6 / 0 | 6 | 29644 | 6687 | 2944 | none |
