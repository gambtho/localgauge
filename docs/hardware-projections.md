# Hardware projection scenarios

> **projection, exploratory scenario, not a measurement or a purchasing guarantee.**

The model projects accepted tasks per hour from explicit published prefill/decode and concurrency inputs. It is calibrated only to Localgauge's measured RTX 4060 Ti rows; it is not a hardware ranking, purchase recommendation, or guarantee.

## Method

The baseline attempt uses phase fractions for prefill, decode, and residual agent/tool time. At concurrency, decode uses the stated engine batch-scaling factor and a calibrated overlap credit; prefill is serialized by the interference input; the quality multiplier and C4 host limit reduce accepted throughput. C1 uses the same phase model with no batching or host cap.

The published inputs are identified by external corpus row IDs in `evidence/projection/inputs.json`. The model ignores prices, power, thermals, used-card condition, model behavior changes, and any quality effect not represented by the explicit pass-rate multiplier.

## Scenarios

| Candidate | Concurrency | Low | High | Label |
|---|---:|---:|---:|---|
| RTX 4060 Ti Q4_K_M calibration | C1 | 22.2 | 22.2 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| RTX 4060 Ti Q4_K_M calibration | C2 | 31.3 | 31.3 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| RTX 4060 Ti Q4_K_M calibration | C4 | 37.0 | 37.0 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| RTX 3090 IQ4_XS | C1 | 53.6 | 65.1 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| RTX 3090 IQ4_XS | C2 | 87.5 | 133.0 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| RTX 3090 IQ4_XS | C4 | 109.8 | 227.0 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| Radeon AI PRO R9700 Q4 | C1 | 51.5 | 78.8 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| Radeon AI PRO R9700 Q4 | C2 | 72.5 | 151.9 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| Radeon AI PRO R9700 Q4 | C4 | 73.2 | 261.2 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| M5 Max oMLX Q4 | C1 | 53.8 | 69.2 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| M5 Max oMLX Q4 | C2 | 87.3 | 124.8 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| M5 Max oMLX Q4 | C4 | 102.6 | 205.8 | projection, exploratory scenario, not a measurement or a purchasing guarantee |

The RTX 3090, Radeon AI PRO R9700, and M5 Max ranges overlap at C2. That overlap is a reason to treat the outputs as scenarios rather than a ranking.

## Sensitivity analysis

Low/high values vary four independent inputs: quantization quality (pass-rate multiplier), prefill interference, host CPU/verifier capacity at C4, and concurrency scaling. Each dimension is explicit in the input file; calibration is tested separately from those candidate sensitivities.

## Rerun

```bash
python3 scripts/hardware_projection.py --write
python3 scripts/hardware_projection.py --check
```

`--check` validates corpus row references, recalculates the CSV and this page, and refuses stale generated output.
