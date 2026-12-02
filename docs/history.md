# Historical measurements

Everything below was supplied from the 2026-11-30 experiment brief. It is **previously observed, not reproduced** by the first benchmark run. Current results belong in `results/reference/` and must stand on their own JSON evidence.

## Best supplied configurations

For 5,728 prompt tokens and 256 generated tokens:

| Context | CPU expert layers | Physical batch | KV cache | Prompt t/s | Generation t/s |
|---|---:|---:|---|---:|---:|
| 32K | 6 | 256 | Q8_0 | 323.7 | 23.89 |
| 64K | 6 | 128 | Q8_0 | 192.9 | 18.58 |
| 128K | 6 | 64 | Q4_0 | 137.3 | 16.96 |

Earlier runs reported a severe performance cliff near VRAM limits. WSL GPU paging was suspected but not proven. Increasing CPU expert layers from 6 to 8 did not help; shrinking the physical batch did.

## Supplied long-context observations

64K Q8: 5,728 prompt tokens produced 192.9 prompt t/s and 18.58 generation t/s; 15,228 produced 176.4/16.85; 31,628 produced 148.5/16.62; 48,428 produced 134.5/16.24; 61,028 produced 132.7/16.89.

128K Q4: 15,266 prompt tokens produced 137.3 prompt t/s and 17.39 generation t/s; 61,059 produced 99.0/15.71; 119,853 produced 73.4/14.30.

A supplied synthetic retrieval test recovered five random IDs at 1%, 25%, 50%, 75%, and 95% of context, including 119,853 input tokens. That was a retrieval result, not a long-context reasoning assessment.

## Supplied cache observation (64K)

With an identical 15,228-token prompt, 15,224 tokens were cached and 4 were new. Reported cold prefill was 82.96 seconds; reported warm prefill was about 0.29 seconds.

A supplied `cache_prompt: false` request still populated state that a later cache-enabled request reused. This history is why the current runner records target `cache_n` for every cold and warm run.

## Supplied full-Pi observation

The command in the brief produced a 20,490-token prompt, 0 cached tokens, 111.62 seconds of prefill (183.57 t/s), 223 generated tokens in 12.59 seconds (17.63 t/s), and 125.46 seconds total. The likely cause recorded at the time was the full Pi instruction and tool payload, including global skills and instruction payload.

That number is historical context only. The new harness must measure both full Pi and pi-local again from current structured server responses.
