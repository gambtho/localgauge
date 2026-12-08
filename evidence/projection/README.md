# Projection model inputs and outputs

`inputs.json` is the explicit input contract for the hardware phase model. Published candidate rates point to row IDs in `evidence/external/rows.csv`; the RTX 4060 Ti calibration points to Localgauge's measured C1/C2/C4 rows in `docs/concurrency.md` and is labelled as measured input, not external evidence.

The model assumes an attempt-time mix of 0.155 prefill, 0.747 decode, and 0.098 residual. At concurrency it applies:

- the configured aggregate decode batch-scaling factor;
- a calibrated overlap credit;
- serialized prefill interference;
- a quantization-quality pass-rate multiplier;
- a C4 host CPU/verifier capacity limit.

The measured calibration uses effective C2 and C4 scaling factors back-solved to 31.281 and 37.039 tasks/hour while keeping the published phase fractions. C4 is retained as raw measured throughput because it has no matched same-context C1 quality baseline.

## Reproduce

```bash
python3 scripts/hardware_projection.py --write
python3 scripts/hardware_projection.py --check
python3 -m unittest tests.test_hardware_projection
```

`scenarios.csv` and `docs/hardware-projections.md` are generated. `--check` fails if either is stale or if a published input row ID is missing from the external corpus.

## Limits

The model ignores prices, power, thermals, used-hardware condition, prompt-cache changes, model-behavior changes as token cost falls, and quality effects beyond the explicit multiplier. Every output is a projection and exploratory scenario, not a measurement or a purchasing guarantee.
