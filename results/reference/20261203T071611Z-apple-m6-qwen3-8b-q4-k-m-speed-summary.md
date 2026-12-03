# Direct HTTP speed probe

- Machine: `machines/apple-m6-mac-mini-24gb.json`
- Model: `Qwen/Qwen3-8B-GGUF:Q4_K_M`
- Server n_ctx: `32768`
- Runtime: `llama.cpp b12651-f5e6915c2, Metal`
- Endpoint binding: Tailscale IPv4 only; loopback unavailable
- Repetitions per prompt size and cache mode: `3`

| Target prompt tokens | Cache mode | Input | Cached | New | Generated | Prefill t/s | Generation t/s | Wall s | TTFT s |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1000 | direct_cold | 1032 | 0 | 1032 | 46 | 777.8945289592344 | 28.2256066466913 | 2.9239489580504596 | 2.9239453750196844 |
| 1000 | direct_warm | 1032 | 1031 | 1 | 46 | 28.1579095567945 | 27.711492571780465 | 1.6637522500241175 | 1.6637490840512328 |
| 15000 | direct_cold | 15033 | 0 | 15033 | 256 | 497.78870950437687 | 19.82070578190974 | 43.09713829099201 | 42.59333991596941 |
| 15000 | direct_warm | 15033 | 15032 | 1 | 256 | 18.975692138370746 | 19.814482055266865 | 12.947648959001526 | 12.446763791958801 |
| 5000 | direct_cold | 5032 | 0 | 5032 | 45 | 677.8431762933778 | 23.995449590195896 | 9.295591500005685 | 9.295587291999254 |
| 5000 | direct_warm | 5032 | 5031 | 1 | 45 | 23.05103499147112 | 24.214714071005247 | 1.869773417012766 | 1.8697702920180745 |

- Peak process physical footprint: `7.8 GB` (macOS `footprint`)
- Peak RSS bytes: `null` (a separate RSS counter was not available without a different measurement tool)
- Memory reason: physical footprint includes unified-memory/GPU mappings and is the available non-admin process measurement.
- Reasoning control: server `--reasoning-budget 0`.
