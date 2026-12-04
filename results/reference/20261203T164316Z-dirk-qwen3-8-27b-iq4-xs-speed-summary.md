# Direct HTTP speed probe

- Model: `Dirk-Qwen3.8-27B-UD-IQ4_XS`
- Server n_ctx: `131072`
- Repetitions per prompt size and cache mode: `3`

| Target prompt tokens | Cache mode | Input | Cached | New | Generated | Prefill t/s | Generation t/s | Wall s | TTFT s |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1000 | direct_cold | 1189 | 0 | 1189 | 120 | 94.3397648615082 | 9.123141868995976 | 25.643803304003086 | 12.609930505976081 |
| 1000 | direct_warm | 1189 | 1185 | 4 | 120 | 11.982218387912338 | 9.131979278234448 | 13.37192058598157 | 0.33999377698637545 |
| 5000 | direct_cold | 5189 | 0 | 5189 | 133 | 86.2288776639389 | 7.557820764219353 | 77.65076091600349 | 60.19442981801694 |
| 5000 | direct_warm | 5189 | 5185 | 4 | 133 | 10.38373077062858 | 7.551945801744603 | 17.88036433700472 | 0.4023097900208086 |
| 15000 | direct_cold | 15190 | 0 | 15190 | 146 | 66.21225618066784 | 5.054187865208643 | 258.14570635400014 | 229.4936083840439 |
| 15000 | direct_warm | 15190 | 15186 | 4 | 146 | 7.795812089745389 | 5.059122828349719 | 29.21874190599192 | 0.5569328499841504 |

- Peak process RSS bytes: `None`
- Memory reason: process peak memory is not measured by this runner
