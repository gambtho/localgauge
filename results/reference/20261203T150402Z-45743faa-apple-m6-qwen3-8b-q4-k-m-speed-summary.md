# Direct HTTP speed probe

- Model: `Qwen/Qwen3-8B-GGUF:Q4_K_M`
- Server n_ctx: `32768`
- Repetitions per prompt size and cache mode: `3`

| Target prompt tokens | Cache mode | Input | Cached | New | Generated | Prefill t/s | Generation t/s | Wall s | TTFT s |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1000 | direct_cold | 1032 | 0 | 1032 | 46 | 783.6663282422866 | 28.230387565580756 | 2.919253124971874 | 1.4338343749986961 |
| 1000 | direct_warm | 1032 | 1031 | 1 | 46 | 26.19378159624905 | 27.62185072538049 | 1.6726710419752635 | 0.15693670901237056 |
| 15000 | direct_cold | 15033 | 0 | 15033 | 256 | 501.35746376956115 | 19.636016026377252 | 43.08178537496133 | 30.00565100001404 |
| 15000 | direct_warm | 15033 | 15032 | 1 | 256 | 19.64752342967169 | 19.135616440000913 | 13.397582458972465 | 0.07177412498276681 |
| 5000 | direct_cold | 5032 | 0 | 5032 | 77 | 678.764007432412 | 24.168776929503174 | 10.568906875036191 | 7.542152083013207 |
| 5000 | direct_warm | 5032 | 5031 | 1 | 77 | 21.30152305889871 | 24.00696454676746 | 3.2238880840013735 | 0.1927051249658689 |

- Peak process RSS bytes: `None`
- Peak process physical footprint: `7.8 GB`
- Memory reason: process peak memory is not measured by this runner
