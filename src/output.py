import pandas as pd
import numpy as np
import pdb
from pprint import pprint

import plotly.graph_objects as go
from plotly.subplots import make_subplots

from src.data import reconstruct_levels
from src.metrics import bootstrap_ci


def _load_published_medians(config):
    """Load CEPAL's published `md_<region>` columns from the CPI data file — the
    source-of-truth historical regional medians. Returns a date-indexed DataFrame
    (e.g. column 'md_R01'), or empty on any failure. These are used verbatim for
    the OBSERVED portion of each regional line so the report reconciles with the
    published series by construction (no live-recompute vintage drift); the
    forecast portion is spliced on after the last published month."""
    try:
        path = config["paths"]["data"]
        sheet = config["paths"]["sheet"]
        date = config["paths"]["date_col"]
        df = (pd.read_excel(path, sheet_name=sheet, parse_dates=[date])
                .set_index(date).sort_index())
        md_cols = [c for c in df.columns if str(c).startswith("md_")]
        return df[md_cols]
    except Exception as e:
        print(f"  [published md_ load failed: {e}]")
        return pd.DataFrame()


def aggregate_regions(results, config, min_year_n=2):
    """
    For each region in config['regions'], take each country's headline
    forecast (ensemble if it beat naive, else naive_seasonal) and compute the
    cross-country MEDIAN — unweighted, one country one vote.

    Ragged end-dates are handled per year, not by a shared window: a country
    contributes to whatever calendar years its forecast covers.  Years backed
    by fewer than `min_year_n` countries are dropped, so a single stale series
    (e.g. VCT ending 2022) can't define a year on its own, while every country
    still counts wherever it overlaps the others.

    Returns: region -> {countries, model_used, median (per-period Series),
                        annual (DataFrame index=year, cols ['median','n'])}.
    """
    regions = config.get("regions")
    if not regions:
        return {}

    is_gdp = config.get("target", {}).get("label") == "gdp_yoy"

    HISTORY_MONTHS = 36  # trailing actual window blended in, matches per-country chart

    region_results = {}
    for region, members in regions.items():
        country_series = {}
        model_used = {}
        fc_starts = []
        for c in members:
            r = results.get(c)
            if r is None:
                continue
            fc_dict = r.get("fcs_yoy") if is_gdp else r.get("fcs")
            if not fc_dict:
                continue
            # Use ensemble if it exists (models beat naive), else fall back to
            # naive_seasonal — keeps all countries in the regional median so
            # the group composition stays fixed regardless of model performance.
            if "ensemble" in fc_dict:
                model_key = "ensemble"
            elif "naive_seasonal" in fc_dict:
                model_key = "naive_seasonal"
            else:
                model_key = r.get("best_model", next(iter(fc_dict)))
            fc_s = fc_dict.get(model_key)
            if fc_s is None or not len(fc_s):
                continue

            # Blend trailing actual history into the forecast (actual takes
            # precedence on any overlap). Countries have ragged last-actual
            # dates (Dec 2025 - Mar 2026), so a forecast-only median composes
            # its earliest published months from whichever handful of countries
            # happen to have the shortest data — typically small, currency-pegged
            # economies with structurally low inflation — while bigger, higher-
            # inflation economies are still "actual" and don't contribute yet.
            # That produces a phantom drop right at the actual/forecast seam
            # that has nothing to do with the forecast itself. Blending means
            # every country contributes real data while it has it and a
            # forecast once it doesn't, so the regional median is always a
            # full, consistent panel and the chart is continuous through the seam.
            hist_s = r.get("history")
            if hist_s is not None and len(hist_s):
                cutoff = fc_s.index[0] - pd.DateOffset(months=HISTORY_MONTHS)
                # Actual periods only, so history can never win over fc_s at the seam.
                hist_recent = hist_s.loc[(hist_s.index >= cutoff) & (hist_s.index < fc_s.index[0])]
                s = pd.concat([hist_recent, fc_s])
                s = s[~s.index.duplicated(keep="first")].sort_index()
            else:
                s = fc_s

            country_series[c] = s
            model_used[c] = model_key
            fc_starts.append(fc_s.index[0])

        # Aggregate driver evidence across countries in the region.
        # RF importances: average across countries that reported the variable.
        # SARIMAX: count how many countries have a significant coefficient (p<0.10)
        # and average the sign/magnitude among those.
        driver_rf = {}
        driver_sx = {}
        for c in members:
            r = results.get(c)
            if r is None:
                continue
            for var, imp in (r.get("rf_importances") or {}).items():
                driver_rf.setdefault(var, []).append(float(imp))
            for name, coef, pval in (r.get("sarimax") or {}).get("exog_coefs", []):
                driver_sx.setdefault(name, []).append((float(coef), float(pval)))

        all_vars = sorted(set(driver_rf) | set(driver_sx),
                          key=lambda v: (0 if v == "target_lags" else 1,
                                         -np.mean(driver_rf.get(v, [0]))))
        drivers = []
        for var in all_vars:
            rf_vals   = driver_rf.get(var, [])
            sx_items  = driver_sx.get(var, [])
            sig       = [(c, p) for c, p in sx_items if p < 0.10]
            drivers.append({
                "variable":   var,
                "rf_avg":     float(np.mean(rf_vals)) if rf_vals else 0.0,
                "rf_n":       len(rf_vals),
                "sx_sig_n":   len(sig),
                "sx_n":       len(sx_items),
                "sx_avg_coef": float(np.mean([c for c, p in sig])) if sig else float("nan"),
            })

        if len(country_series) < 2:
            continue

        df = pd.DataFrame(country_series)              # period x country (ragged)

        # Annual median across countries, with a per-year contributor count.
        ann_country = df.groupby(df.index.year).mean()  # year x country (skipna)
        annual = pd.DataFrame({
            "median": ann_country.median(axis=1),
            "n":      ann_country.notna().sum(axis=1).astype(int),
        })
        annual = annual[annual["n"] >= min_year_n]
        if annual.empty:
            continue

        keep_years = set(annual.index)
        # Month-level contributor count: require at least half the region's
        # members to still be present. This prevents tail-end composition jumps
        # when ragged forecast end-dates cause low-inflation countries (e.g.
        # dollarized SLV/PAN) to drop out, leaving a non-representative subset.
        month_n      = df.notna().sum(axis=1)
        min_month_n  = max(2, len(country_series) // 2)
        median_fc    = df.median(axis=1)
        median_fc    = median_fc[
            median_fc.index.year.isin(keep_years) & (month_n >= min_month_n)
        ]
        median_fc.name = region

        # The observed portion is OUR cross-country median of the members' actual
        # data (skipna — the same rule as CEPAL's md_*, reproduced 99.6-100% on the
        # working copy's country data). md_* is no longer spliced in; it is only
        # compared against in src/regional.py (`md_check`), so the regional line is
        # built entirely from source data. Annual figures are the calendar-year mean
        # of the monthly line the user actually sees.
        ann_m = median_fc.groupby(median_fc.index.year).mean()
        n_by_yr = df.groupby(df.index.year).apply(
            lambda g: int(g.notna().any().sum()))
        annual = pd.DataFrame({"median": ann_m}).dropna()
        annual = annual[annual.index.isin(keep_years)]
        annual["n"] = [int(n_by_yr.get(y, len(country_series))) for y in annual.index]

        region_results[region] = {
            "countries":  list(country_series.keys()),
            "model_used": model_used,
            "median":     median_fc,
            "annual":     annual,
            "drivers":    drivers,
            # Boundary where the published-observed line hands off to our forecast.
            "fc_start_range": (min(fc_starts), max(fc_starts)) if fc_starts else None,
        }

    return region_results


def add_scenarios(region_results, results, config):
    """Regional scenario figures (config `scenarios`, CPI): the bottom-up median
    rebuilt with each country's scenario path in place of its headline forecast,
    reported as the change from the published median. A country whose headline is
    no-change, or where the shocked covariate didn't survive selection, keeps its
    baseline path, so the delta is what the published figure would move by.

    Adds rr["scenarios"][key] = {"label", "median", "delta" (monthly), "annual"
    (DataFrame index=year, cols ['median', 'delta'])} to each region."""
    specs = config.get("scenarios") or {}
    if not specs or config.get("target", {}).get("label") != "cpi_yoy":
        return region_results
    for key, spec in specs.items():
        swapped = {}
        for c, r in results.items():
            path = (r or {}).get("scenarios", {}).get(key)
            swapped[c] = r if path is None else {**r, "fcs": {**r["fcs"], "ensemble": path}}
        scen = aggregate_regions(swapped, config)
        for region, rr in region_results.items():
            sr = scen.get(region)
            if sr is None:
                continue
            delta = (sr["median"] - rr["median"]).reindex(rr["median"].index)
            annual = pd.DataFrame({"median": sr["annual"]["median"]})
            annual["delta"] = annual["median"] - rr["annual"]["median"].reindex(annual.index)
            rr.setdefault("scenarios", {})[key] = {
                "label": spec.get("label", key), "median": sr["median"],
                "delta": delta, "annual": annual}
    return region_results


def display_region_aggregates(region_results):
    if not region_results:
        return
    print("\n")
    print(" REGIONAL MEDIAN FORECASTS ".center(60, "="))
    for region, r in region_results.items():
        print(f"\n  {region.upper()}  ({len(r['countries'])} countries)")
        for c, mk in r["model_used"].items():
            tag = "" if mk != "naive_seasonal" else "  [naive]"
            print(f"    {c}{tag}")
        print(f"  {'year':>6} {'median':>8} {'n':>3}")
        for yr, row in r["annual"].iterrows():
            print(f"  {yr:>6} {row['median']:>+8.2f}% {int(row['n']):>3}")


def display_cpi_results(r):

    return 1

def display_results(r, config):
    if config["target"]["label"] == 'gdp_yoy' and r.get('annual') is not None:
        summary_rows = []
        for model_name, row in r['annual'].iterrows():
            summary_rows.append({
                'country': r['country'],
                'model':   model_name,
                'rmse_yoy_pp_test': r['leaderboard']['rmse_yoy_pp'].get(model_name, np.nan),
                '2025': round(row[2025], 2),
                '2026': round(row[2026], 2),
                '2027': round(row[2027], 2),
            })
        summary_df = pd.DataFrame(summary_rows)

        print("\n")
        header = f"FORECASTED YOY AVERAGES FOR {r['country'].upper()}"
        print(header.center(50, "="))
        print(summary_df.to_string(index=False))

    else:
        print("\n")
        best = r["best_model"]
        header = f"BEST FORECAST: {best} for {r['country'].upper()}"
        print(header.center(50, "="))
        fc = r["fcs"].get(best)
        if fc is None:
            avail = list(r["fcs"].keys())
            print(f"  (best model '{best}' not in fcs — degenerate? available: {avail})")
            fc = r["fcs"].get("ensemble")
            if fc is None and avail:
                fc = r["fcs"][avail[0]]
        if fc is not None:
            print(fc.to_string(index=False))

        if 'ensemble' in r["fcs"]:
            print("\n")
            header = f"ENSEMBLE FORECAST for {r['country'].upper()}"
            print(header.center(50, "="))
            print(r["fcs"]['ensemble'].to_string(index=False))
        else:
            print(f"\n  (no ensemble — no model beat naive_seasonal)")

    metric_rows = []
    for name, row in r['leaderboard'].iterrows():
        metric_rows.append({
            'country': r['country'],
            'model':   name,
            'rmse_yoy_pp': row['rmse_yoy_pp'],
            'mae_yoy_pp':  row['mae_yoy_pp'],
        })
    metric_df = pd.DataFrame(metric_rows)



    print("\n")
    header = f"MODEL EVALUATION RESULTS FOR {r['country'].upper()}"
    print(header.center(50, "="))
    print(metric_df.to_string(index=False))

def plot_country_diagnostic(target_lbl,
    country, history, fcs, best_model, log_gdp=None,
    ensemble_key=None, history_months=36,
    html_path=None, png_path=None, errors_by_h=None,
):
    """Plot observed history + best-model forecast + ensemble (+ 95% CI band)."""
    fc_start = fcs[best_model].index[0]
    cutoff = fc_start - pd.DateOffset(months=history_months)

    if target_lbl == 'gdp_yoy':
        fc_qoqs = fcs

        hist_yoy    = (np.exp(log_gdp).pct_change(4) * 100).loc[cutoff:]
        anchor_full  = log_gdp.iloc[-1]

        chart_title = "YoY GDP Growth (%)"



        def reconstruct_all(fc_qoq):# -> tuple[Never, Any, Never]:
            full_levels = reconstruct_levels(anchor_full, fc_qoq, log_gdp)
            full_log    = np.log(full_levels)
            return (
                full_levels.loc[fc_start:],
                (full_log.diff() * 100).loc[fc_start:],
                (full_levels.pct_change(4) * 100).loc[fc_start:],
            )

        # Equal-weight ensemble of all valid non-naive models.
        # More robust than top-3 by bakeoff RMSE (noisy criterion on 8 quarters).
        # NaiveSeasonal is in `valid` if it passed bakeoff, but excluded here
        # so it stays a pure benchmark and doesn't dilute the ensemble.

        best_lvl, best_qoq_fc, best_yoy = reconstruct_all(fcs[best_model])
        if ensemble_key in fcs:
            _, _, ens_yoy = reconstruct_all(fcs[ensemble_key])
        else:
            ens_yoy = None

        hist = hist_yoy.copy()

        best_fc = best_yoy
        ens_fc  = ens_yoy



    elif target_lbl == 'cpi_yoy':


        hist = history.loc[cutoff:]

        chart_title = "YoY Inflation (%)"

        def splice(fc):
            bridge = pd.Series(hist.iloc[-1], index=[hist.index[-1]])
            return pd.concat([bridge, fc])

        best_fc = splice(fcs[best_model])
        ens_fc  = splice(fcs[ensemble_key]) if ensemble_key in fcs else None

    fig = go.Figure()

    # 95% CI band around the headline forecast, added first so the lines draw on
    # top. Uses the horizon-scaled bootstrap (metrics.bootstrap_ci): the band is
    # scaled by each horizon's own backtest RMSE, so it fans out from the data.
    if target_lbl == "cpi_yoy" and errors_by_h:
        headline = ensemble_key if (ensemble_key and ensemble_key in fcs) else best_model
        pt = fcs.get(headline)
        E = errors_by_h.get(headline)
        if pt is not None and E is not None:
            lo, hi = bootstrap_ci(pt, E)
            if lo is not None:
                anchor = float(hist.iloc[-1])
                xb  = [hist.index[-1]] + list(pt.index)
                hib = [anchor] + list(hi)
                lob = [anchor] + list(lo)
                fig.add_trace(go.Scatter(
                    x=xb, y=hib, mode="lines", line=dict(width=0),
                    showlegend=False, hoverinfo="skip"))
                fig.add_trace(go.Scatter(
                    x=xb, y=lob, mode="lines", line=dict(width=0), fill="tonexty",
                    fillcolor="rgba(31,119,180,0.15)", name="95% CI", hoverinfo="skip"))

    fig.add_trace(go.Scatter(
        x=hist.index, y=hist.values, name="observed",
        line=dict(color="black", width=2.2),
        mode="lines+markers", marker=dict(size=4),
    ))

    fig.add_trace(go.Scatter(
        x=best_fc.index, y=best_fc.values, name=f"best ({best_model})",
        line=dict(color="#d62728", width=2.5),
        mode="lines+markers", marker=dict(size=5),
    ))

    if ens_fc is not None:
        fig.add_trace(go.Scatter(
            x=ens_fc.index, y=ens_fc.values, name="ensemble",
            line=dict(color="#1f77b4", width=2.5, dash="dash"),
            mode="lines+markers", marker=dict(size=5, symbol="square"),
        ))

    fig.add_vrect(
        x0=fc_start, x1=fcs[best_model].index[-1],
        fillcolor="rgba(200,200,200,0.15)", line_width=0,
        annotation_text="forecast", annotation_position="top left",
        annotation_font_color="gray",
    )
    fig.add_hline(y=0, line=dict(color="gray", width=0.5))
    fig.add_vline(x=fc_start, line=dict(color="gray", width=1, dash="dot"))

    fig.update_layout(
        height=450, width=900,
        title=dict(text=f"<b>{country}</b> — {chart_title}", x=0.02),
        yaxis_title=chart_title, xaxis_title="",
        hovermode="x unified",
        legend=dict(orientation="h", y=1.10, x=0.5, xanchor="center"),
        margin=dict(t=80, b=40, l=60, r=30),
        template="plotly_white",
    )

    if html_path:
        fig.write_html(html_path)
    if png_path:
        fig.write_image(png_path, scale=2)
    return fig