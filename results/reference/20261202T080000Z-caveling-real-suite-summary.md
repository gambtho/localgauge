# Multi-task coding evaluation summary

- Benchmark commit: `205e4c81cba50465206d368a118814691f799602`
- Selection seed: `20261202`
- Task count: 10
- Overall pass rate: 14/30 (46.7%)

## Per language

| Language | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| go | 14/27 (51.9%) | 17832.834 | 660.475 | 556 / 22 | 575 | 9419247 | 665743 | 118327 | timeout: 9, tool_error: 4 |
| python | 0/3 (0.0%) | 2701.1 | 900.367 | 46 / 2 | 49 | 442220 | 24939 | 30971 | timeout: 3 |

## Per task

| Task | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| bugfix-dhlisting-json | 0/3 (0.0%) | 1081.396 | 360.465 | 51 / 3 | 54 | 486884 | 35676 | 11071 | tool_error: 3 |
| bugfix-intelligence-json | 3/3 (100.0%) | 1942.231 | 647.41 | 91 / 0 | 94 | 1475703 | 66782 | 14632 | none |
| ci-paths-filter | 0/3 (0.0%) | 2701.1 | 900.367 | 46 / 2 | 49 | 442220 | 24939 | 30971 | timeout: 3 |
| feature-config-default-port | 2/3 (66.7%) | 2541.748 | 847.249 | 98 / 3 | 101 | 2421361 | 87282 | 21164 | tool_error: 1 |
| plan-dh-cert-resolution | 0/3 (0.0%) | 2701.017 | 900.339 | 65 / 0 | 67 | 1208593 | 88169 | 22385 | timeout: 3 |
| recover-migration-index | 3/3 (100.0%) | 2388.047 | 796.016 | 101 / 10 | 103 | 2102302 | 88434 | 16436 | none |
| refactor-sell-sheet-cents | 3/3 (100.0%) | 868.318 | 289.439 | 51 / 6 | 54 | 507825 | 36489 | 7313 | none |
| refactor-shared-helpers | 0/3 (0.0%) | 2700.894 | 900.298 | 57 / 0 | 54 | 891744 | 122082 | 7665 | timeout: 3 |
| review-config-default-port | 0/3 (0.0%) | 2701.459 | 900.486 | 27 / 0 | 30 | 251787 | 128826 | 2985 | timeout: 3 |
| testgen-intelligence-json | 3/3 (100.0%) | 907.724 | 302.575 | 15 / 0 | 18 | 73048 | 12003 | 14676 | none |
