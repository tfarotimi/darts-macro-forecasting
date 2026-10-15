# Research notes

This folder holds exploratory and narrative material. None of it is part of the production
pipeline.

| Doc | What it is |
|---|---|
| [phillips_curve_findings.md](phillips_curve_findings.md) | Per-country findings from the hybrid New Keynesian Phillips curve (NKPC) estimates for BRA, CHL, COL, MEX and PER |
| [retrospective.md](retrospective.md) | Narrative retrospective of the project, 2023–2026: approaches tried, what failed, lessons |

## Phillips curve work

The notebooks stay where they are, because their relative data paths depend on it:
- `philips_curve.ipynb` at the repo root is the main notebook; Chile is fully modelled;
- `src/philips_curve.ipynb` and `src/philips_curve_v0720.ipynb` are working variants.

The specification is a hybrid NKPC estimated in levels with HAC errors:

    π_t = α + ρ·π_{t-1} + β·E_t[π] + κ·gap_{t-1} + γ·supply_t + ε_t

**Inputs**, all from `data/lac_exog.xlsx`:
- `cpi_exp`, which comes from `scripts/refresh_expectations_from_hub.py`;
- the `{ISO}_Q` output-gap and real-rate-gap sheets;
- `er_yoy` and the global commodity series.

**Key caveat.** For Chile, the output-gap slope κ is not structurally stable:
- full sample 2011–2026: κ ≈ 0.05, p < 0.01;
- pre-2020: κ < 0, p = 0.30;
- excluding the 2020Q2–2023Q4 COVID surge: κ ≈ 0.00, p = 0.93.

The full-sample slope is mostly driven by the pandemic episode. Any cross-country comparison
should therefore report the ex-COVID κ alongside the full-sample κ.

**Status.** The model is not yet wired into the pipeline. The intended integration is a new
candidate model in `build_models`, which would then compete in the same rolling-origin backtest
and eligibility gate. The evaluation itself would not change.
