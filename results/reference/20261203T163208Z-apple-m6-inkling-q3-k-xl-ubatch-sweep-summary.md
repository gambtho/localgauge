# Apple M6 Inkling Q3_K_XL ubatch and attention sweep

- Runtime: `llama.cpp b12651-f5e6915c2`, Metal, all layers on Metal, q8 K/V, batch 2048, one repetition, no CPU-resident MoE layers.
- Prompt tests: 512 and 4096 tokens; generation test: 128 tokens.
- Selection: ubatch 256, because it had the highest measured 4096-token prefill rate in the valid q8 sweep and fit at 64K.

| Ubatch | Flash | K/V | 512 prefill t/s | 4096 prefill t/s | 128-token generation t/s |
|---:|---|---|---:|---:|---:|
| 64 | on | q8_0 | 25.433495 | 23.734525 | 15.143053 |
| 128 | on | q8_0 | 25.657704 | 23.574676 | 11.402831 |
| 256 | on | q8_0 | 25.767741 | **24.611240** | 13.948613 |
| 512 | on | q8_0 | 25.605623 | 24.499956 | 14.377728 |
| 1024 | on | q8_0 | 24.874409 | 24.409887 | 15.006168 |
| 2048 | on | q8_0 | 21.564095 | 24.241608 | 13.377631 |
| 64 | off | f16 | 22.747519 | 22.518317 | 14.698489 |

llama.cpp b12651 rejected the q8 K/V plus flash-attention-off cell with `quantized V cache requires flash_attn to be enabled`. The f16 plus flash-off follow-up did not exceed 100 t/s or improve prefill.

All three top sweep settings (ubatch 256, 512 and 1024) loaded a real one-slot 64K server at 14 GB peak physical footprint. The selected ubatch-256 process reached 15 GB after the full 15K speed matrix. A post-matrix `memory_pressure` reading reported 61% system-wide memory free on the 24 GB host, exceeding the about-4-GB headroom floor under that measured metric.
