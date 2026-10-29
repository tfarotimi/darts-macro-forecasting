"""
Rebuild the report (<target>_report_<date>.html) and forecast tables for an existing run, without
re-forecasting, from the results.pkl the pipeline saves in each run folder.
Use it after changing the report layout.

Usage:
    python scripts/rebuild_report.py outputs/diagnostics/cpi/2026-10-15_0930
    python scripts/rebuild_report.py            # newest CPI run that has results.pkl
"""
import pickle
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.report import build_forecast_tables, build_html_report, output_names  # noqa: E402


def _latest_run():
    runs = sorted(Path("outputs/diagnostics").rglob("results.pkl"), key=lambda p: p.stat().st_mtime)
    if not runs:
        sys.exit("No run folder with results.pkl found (runs from before 2026-10-15 don't have one).")
    return runs[-1].parent


def main():
    run = Path(sys.argv[1]) if len(sys.argv) > 1 else _latest_run()
    pkl = run / "results.pkl"
    if not pkl.exists():
        sys.exit(f"{pkl} not found — this run predates results.pkl; re-run the forecast once.")
    with open(pkl, "rb") as f:
        d = pickle.load(f)
    # Presentation settings (the `report:` block) come from the CURRENT config, so
    # layout changes apply to old runs; everything else stays as the run used it.
    from src.data import load_config
    current = load_config("configs/gdp.yaml" if d["config"]["target"]["label"] == "gdp_yoy"
                          else "configs/cpi.yaml")
    d["config"] = {**d["config"], "report": current.get("report", {})}
    names = output_names(d["config"], run)
    # Runs saved before weo_eop existed: fetch the December-on-December WEO now.
    weo_eop = d.get("weo_eop")
    eop_ind = current["target"].get("weo_eop_indicator")
    if weo_eop is None and eop_ind:
        from src.data import fetch_weo_forecasts
        weo_eop = fetch_weo_forecasts(d["config"]["countries"], indicator=eop_ind)
    build_html_report(d["results"], d["config"], names["report"],
                      region_results=d["region_results"], weo=d["weo"], stale=d.get("stale"),
                      weo_eop=weo_eop)
    build_forecast_tables(d["results"], d["config"], names["tables"],
                          region_results=d["region_results"], weo=d["weo"])
    print(f"Rebuilt {names['report']} and {names['tables']}")


if __name__ == "__main__":
    main()
