"""Oil and exchange-rate pass-through study (CPI): one ARDL per country, written to
its own report next to the forecast runs. See src/passthrough.py for the model.

    python passthrough.py --config configs/cpi.yaml
    python passthrough.py --config configs/cpi.yaml --countries BRA CHL MEX
    python passthrough.py --config configs/cpi.yaml --forecast-run outputs/diagnostics/cpi/2026-10-27_1557
"""
import argparse
import pickle
import re
from datetime import datetime
from pathlib import Path

from src.data import load_config
from src.passthrough import regional_effects, run_all
from src.passthrough_report import build_passthrough_excel, build_passthrough_report


def latest_forecast_run(config):
    """Newest forecast run folder (<diag_dir>/<YYYY-MM-DD_HHMM>) with a results.pkl."""
    base = Path(config["paths"].get("diag_dir", "diagnostics"))
    runs = sorted(p for p in base.iterdir()
                  if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{4}(_\d+)?", p.name)
                  and (p / "results.pkl").exists())
    return runs[-1] if runs else None


def main(config_path, countries=None, oil_shock=20.0, fx_shock=10.0, forecast_run=None):
    config = load_config(config_path)
    if config["target"]["label"] != "cpi_yoy":
        raise SystemExit("pass-through is estimated for CPI only (configs/cpi.yaml)")
    run_id = datetime.now().strftime("%Y-%m-%d_%H%M")
    out = Path(config["paths"].get("diag_dir", "diagnostics")) / f"passthrough_{run_id}"
    out.mkdir(parents=True, exist_ok=True)
    print("***** PASS-THROUGH (one ARDL per country) *****")
    results = run_all(config, oil_shock, fx_shock, countries)

    # Regional figures = the published forecast moved by each country's effect, then
    # the same bottom-up median (needs a forecast run's results.pkl).
    fc_dir = Path(forecast_run) if forecast_run else latest_forecast_run(config)
    regional, fc_label = {}, "no forecast run (regional figures not computed)"
    if fc_dir and (fc_dir / "results.pkl").exists():
        with open(fc_dir / "results.pkl", "rb") as f:
            fc = pickle.load(f)
        regional = {v: regional_effects(fc["results"], fc["config"], results, v, config) for v in ("oil", "fx")}
        fc_label = f"the forecast of run {fc_dir.name}"
        print(f"[regional] applied to {fc_dir}")
    else:
        print("[regional] no forecast run with results.pkl found: regional figures skipped")

    with open(out / "results.pkl", "wb") as f:
        pickle.dump({"results": results, "config": config, "regional": regional, "fc_label": fc_label,
                     "oil_shock": oil_shock, "fx_shock": fx_shock}, f)
    report = build_passthrough_report(results, config, out / f"cpi_passthrough_{run_id[:10]}.html",
                                      oil_shock, fx_shock, regional, fc_label)
    build_passthrough_excel(results, out / "passthrough.xlsx", config, oil_shock, fx_shock, regional)
    print(f"\nReport written to {report}")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Oil and exchange-rate pass-through to CPI inflation")
    ap.add_argument("--config", required=True)
    ap.add_argument("--countries", nargs="*", help="subset of the config's countries (default: all)")
    ap.add_argument("--oil-shock", type=float, default=20.0, help="percent move in the oil price (default 20)")
    ap.add_argument("--fx-shock", type=float, default=10.0, help="percent depreciation (default 10)")
    ap.add_argument("--forecast-run", help="forecast run folder whose forecasts the regional figures shift "
                                           "(default: the newest with a results.pkl)")
    a = ap.parse_args()
    main(a.config, a.countries, a.oil_shock, a.fx_shock, a.forecast_run)
