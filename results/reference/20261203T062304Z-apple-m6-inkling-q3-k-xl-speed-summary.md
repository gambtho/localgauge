# Direct HTTP speed probe

- Machine: `machines/apple-m6-mac-mini-24gb.json`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL`
- Server n_ctx: `65536`
- Runtime: `llama.cpp b12651-f5e6915c2, Metal`
- Endpoint binding: Tailscale IPv4 only; loopback unavailable
- Repetitions per prompt size and cache mode: `3`

| Target prompt tokens | Cache mode | Input | Cached | New | Generated | Prefill t/s | Generation t/s | Wall s | TTFT s |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1000 | direct_cold | 1028 | 0 | 1028 | 256 | 25.01820634257284 | 14.039079512061056 | 59.44092720904155 | 41.16187772549019 |
| 1000 | direct_warm | 1028 | 1024 | 4 | 256 | 14.839657500704883 | 14.015762071061342 | 18.452660624985583 | 0.3402884588235294 |
| 15000 | direct_cold | 15028 | 0 | 15028 | 256 | 22.737090122154427 | 13.141385955496773 | 680.0307222499978 | 661.0202095411764 |
| 15000 | direct_warm | 15028 | 15024 | 4 | 256 | 13.918949954415439 | 13.638644280249432 | 19.02023841702612 | 0.36069907058823525 |
| 5000 | direct_cold | 5028 | 0 | 5028 | 256 | 23.7709475743145 | 13.91144953212522 | 229.86942616698798 | 211.59058623529413 |
| 5000 | direct_warm | 5028 | 5024 | 4 | 256 | 15.363874154506801 | 13.973727529081657 | 18.523524624994025 | 0.33191386666666667 |

- Peak process physical footprint: `15 GB` (macOS `footprint`)
- Peak RSS bytes: `null` (a separate RSS counter was not available without a different measurement tool)
- Memory reason: physical footprint includes unified-memory/GPU mappings and is the available non-admin process measurement.
- Reasoning control: server `--reasoning-budget 0`.
