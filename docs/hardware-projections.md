# Hardware projection scenarios

> **projection, exploratory scenario, not a measurement or a purchasing guarantee.**

The model projects accepted tasks per hour from explicit prefill/decode bounds and scenario assumptions. The cited external rows are published measurements; phase-fit, batch-scaling, overlap-credit, quality, interference, and host-limit ranges are exploratory assumptions. The calibration uses Localgauge's measured RTX 4060 Ti rows; none of the candidate outputs is a hardware ranking, purchase recommendation, or guarantee.

## Method

The baseline attempt uses phase fractions for prefill, decode, and residual agent/tool time. At concurrency, decode uses the stated engine batch-scaling factor and a calibrated overlap credit; prefill is serialized by the interference input; the quality multiplier and C4 host limit reduce accepted throughput. C1 uses the same phase model with no batching or host cap.

The [projection inputs](../evidence/projection/inputs.json) identify external corpus row IDs and the assumptions for every bound. The model ignores prices, power, thermals, used-card condition, model behavior changes, and any quality effect not represented by the explicit pass-rate multiplier.

## Scenarios

| Candidate | Concurrency | Low | High | Label |
|---|---:|---:|---:|---|
| RTX 4060 Ti Q4\_K\_M calibration | C1 | 22.2 | 22.2 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| RTX 4060 Ti Q4\_K\_M calibration | C2 | 31.3 | 31.3 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| RTX 4060 Ti Q4\_K\_M calibration | C4 | 37.0 | 37.0 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| RTX 3090 IQ4\_XS | C1 | 53.5 | 65.1 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| RTX 3090 IQ4\_XS | C2 | 87.1 | 133.0 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| RTX 3090 IQ4\_XS | C4 | 109.2 | 227.0 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| Radeon AI PRO R9700 Q4 | C1 | 42.1 | 79.0 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| Radeon AI PRO R9700 Q4 | C2 | 56.8 | 152.2 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| Radeon AI PRO R9700 Q4 | C4 | 56.1 | 261.8 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| M5 Max oMLX Q4 | C1 | 44.3 | 69.2 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| M5 Max oMLX Q4 | C2 | 70.9 | 124.7 | projection, exploratory scenario, not a measurement or a purchasing guarantee |
| M5 Max oMLX Q4 | C4 | 82.2 | 205.7 | projection, exploratory scenario, not a measurement or a purchasing guarantee |

The RTX 4060 Ti C1/C2 calibration uses 64K context. Its C4 value is raw measured throughput at 32K context without a matched same-context quality baseline, so it is not comparable as a quality-qualified rate. The RTX 3090, Radeon AI PRO R9700, and M5 Max ranges overlap at C2; treat all outputs as scenarios rather than a ranking.

## Sensitivity analysis

Low/high values vary prefill throughput, decode throughput, aggregate batch scaling, overlap credit, quantization quality (pass-rate multiplier), prefill interference, and host CPU/verifier capacity at C4. The rate pairs are tied to cited published rows where available; all other factors are explicit exploratory assumptions. Calibration is tested separately from candidate sensitivities.

## Rerun

```bash
python3 scripts/hardware_projection.py --write
python3 scripts/hardware_projection.py --check
```

`--check` validates corpus row references, recalculates the CSV and this page, and refuses stale generated output.
