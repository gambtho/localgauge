# Historical measurements

In the supplied runs, prompt speed fell as context grew, from 323.7 t/s at 32K to 137.3 t/s at 128K, with a severe cliff near VRAM limits. The 2026-11-30 brief supplied everything below. It is **previously observed, not reproduced** by the first benchmark run. Current results belong in `results/reference/` with their own JSON evidence.

## Best supplied configurations

For 5,728 prompt tokens and 256 generated tokens:

| Context | CPU expert layers | Physical batch | KV cache | Prompt t/s | Generation t/s |
|---|---:|---:|---|---:|---:|
| 32K | 6 | 256 | Q8_0 | 323.7 | 23.89 |
| 64K | 6 | 128 | Q8_0 | 192.9 | 18.58 |
| 128K | 6 | 64 | Q4_0 | 137.3 | 16.96 |

Earlier runs showed a severe cliff near VRAM limits. WSL GPU paging was suspected, not proven. Raising CPU expert layers from 6 to 8 did not help; shrinking physical batch did.

## Supplied long-context observations

64K Q8: 5,728 prompt tokens produced 192.9 prompt t/s and 18.58 generation t/s; 15,228 produced 176.4/16.85; 31,628 produced 148.5/16.62; 48,428 produced 134.5/16.24; 61,028 produced 132.7/16.89.

128K Q4: 15,266 prompt tokens produced 137.3 prompt t/s and 17.39 generation t/s; 61,059 produced 99.0/15.71; 119,853 produced 73.4/14.30.

A synthetic retrieval test recovered five random IDs at 1%, 25%, 50%, 75% and 95% of context, including 119,853 input tokens. It measured retrieval, not long-context reasoning.

## Supplied cache observation (64K)

For the same 15,228-token prompt, 15,224 tokens were cached and 4 were new. Reported cold prefill was 82.96 seconds; warm was about 0.29 seconds.

A `cache_prompt: false` request still populated state reused by a later cache-enabled request. The runner now records target `cache_n` for each cold and warm run.

## Supplied full-Pi observation

The brief's command produced a 20,490-token prompt, 0 cached tokens, 111.62 seconds of prefill (183.57 t/s), 223 generated tokens in 12.59 seconds (17.63 t/s), and 125.46 seconds total. The recorded cause was full Pi's instruction and tool payload, including global skills and instructions.

This number is historical. The new harness must measure full Pi and pi-local again from structured server responses.
