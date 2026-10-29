"""
Regional benchmark. The PUBLISHED regional forecast is always bottom-up:

  bottom_up  forecast every member country, then take the cross-country median
             of their headline forecasts (forecast-then-aggregate), built by
             output.aggregate_regions. Chosen (2026-10) for coherence — the
             regional number is always the median of the country numbers in the
             same report — and because a median series has no single DGP to
             model (the median country keeps changing).

This module only benchmarks it against
  direct     the regional median series forecast directly with the same model
             bakeoff and eligibility gate a country gets (aggregate-then-forecast)
and naive, so the report shows how much accuracy (if any) bottom-up gives up.

Backtest (common to both, per region):
  - L  = last period where at least MIN_COVERAGE of members have observed data
  - H  = steps from L to parameters.forecast_end (the production horizon)
  - origins T_k = L - k*H, k = 1..MAX_ORIGINS (non-overlapping, like evaluation.py)
  - at each T_k both methods refit their production headline models (country
    ensemble members, or the region's own) on data <= T_k, with covariates
    rebuilt from data <= T_k (ensemble.origin_covariates), forecast to T_k + H,
    and are scored against the OBSERVED regional median over (T_k, T_k + H].
  - pooled RMSE per method + Diebold-Mariano (direct vs bottom-up) are reported;
    nothing is switched. RMSEs score the periods outside
    evaluation.exclude_periods (2020-21); rmse_*_all score every period.

The observed regional median is the skipna cross-country median — the same rule
as CEPAL's published md_* (reproduced 99.6-100% on the working copy's country
data). md_* is no longer an input; when present it is only compared against,
and the gap is reported as `md_check`.
"""
import numpy as np
import pandas as pd

from src.data import reconstruct_levels
from src.ensemble import origin_covariates
from src.evaluation import MAX_ORIGINS, scored_mask
from src.forecast import forecast_series
from src.metrics import diebold_mariano
from src.models import build_models, fit_predict
from src.output import _load_published_medians

MIN_COVERAGE = 0.5      # share of members that must report for a period to count as observed
HISTORY_MONTHS = 36     # trailing actuals shown before the forecast (matches aggregate_regions)


def _freq(config):
    m = config["target"]["frequency"] == "M"
    return ("MS" if m else "QE"), ("M" if m else "Q")


def _period_start(p, pfreq):
    """Period -> the timestamp convention the series use (month start / quarter end)."""
    return p.to_timestamp(how="start") if pfreq == "M" else p.to_timestamp(how="end").normalize()


def _headline_members(r):
    return r.get("ensemble_members") or ["naive_seasonal"]


def _headline_fc(r, is_gdp):
    """Same headline rule as aggregate_regions: ensemble if it exists, else naive."""
    d = (r.get("fcs_yoy") if is_gdp else r.get("fcs")) or {}
    return d.get("ensemble", d.get("naive_seasonal"))


def _regional_config(config):
    """Config for forecasting a regional median series: it is already in YoY %
    units, so no transform and no GDP level reconstruction; no country regimes."""
    tgt = dict(config["target"])
    tgt["transform"] = "none"
    if tgt["label"] == "gdp_yoy":
        tgt["label"] = "gdp_yoy_regional"
    return {**config, "target": tgt, "regimes": {}, "force_naive": []}


def headline_at(bt, members, origin, dates):
    """Refit `members` on bt['series'] up to `origin`, forecast through dates[-1],
    average in model space (as the production ensemble does), convert to YoY %,
    and return the values at `dates`. None if the series is too short."""
    cfg = bt["config"]
    series = bt["series"]
    seasonal_k = 4 if cfg["target"]["frequency"] == "Q" else 12
    min_train = max(bt["lags"] + seasonal_k, 2 * seasonal_k)

    k = series.index.searchsorted(origin, side="right")   # iloc keeps the index freq
    train = series.iloc[:k]
    if len(train) < min_train:
        return None
    _, pfreq = _freq(cfg)
    steps = (dates[-1].to_period(pfreq) - train.index[-1].to_period(pfreq)).n
    if steps < 1:
        return None

    # Covariates as they stood at the origin, projected far enough for `steps`
    # (more than H when the member's data ends before the origin).
    cfg = {**cfg, "parameters": {**cfg["parameters"], "horizon": steps}}
    models = build_models(members, cfg)
    cov_ml = cov_arima = None
    if any(m.supports_future_covariates for m in models.values()):
        try:
            cov_ml, cov_arima = origin_covariates(bt["name"], train, cfg)
        except Exception as e:
            print(f"  [regional backtest] {bt['name']}: covariates failed at {origin:%Y-%m}: {e}")
    fcs = []
    for n in members:
        cov = None if not models[n].supports_future_covariates else (
            cov_arima if n == "auto_arima" else cov_ml)
        tr = train.loc[cov.start_time():] if cov is not None else train
        _, fc = fit_predict(models[n], tr, steps, cov)
        if isinstance(fc, Exception):
            print(f"  [regional backtest] {bt['name']} {n} failed at {origin:%Y-%m}: "
                  f"{type(fc).__name__}: {fc}")
            continue
        s = fc.to_series()
        if not s.isna().all():
            fcs.append(s)
    if not fcs:
        return None
    fc = pd.concat(fcs, axis=1).mean(axis=1)

    if bt["target_lbl"] == "gdp_yoy":
        log_gdp = np.log(bt["series_raw"])
        log_train = log_gdp[log_gdp.index <= train.index[-1]]
        lv = reconstruct_levels(float(log_train.iloc[-1]), fc, log_train)
        fc = (lv.pct_change(4) * 100).loc[fc.index]
    return fc.reindex(dates)


def _with_global(gm, r, fc, origin, dates):
    """The country's backtest forecast with the global model blended in, as published
    (global_model.apply_global), when the country's headline uses the blend."""
    w = r.get("global_blend")
    if gm is None or not w or fc is None:
        return fc
    series = r["bt"]["series"]
    train_end = series.index[series.index.searchsorted(origin, side="right") - 1]
    steps = (dates[-1].to_period("M") - train_end.to_period("M")).n
    try:
        g = gm.forecast(r["bt"]["name"], train_end, steps).reindex(dates)
    except Exception as e:
        print(f"  [regional backtest] {r['bt']['name']}: global model failed at {origin:%Y-%m}: {e}")
        return fc
    return w * g + (1 - w) * fc


def _backtest(region, members, results, direct, r_obs, last, H, config, cache, gm=None):
    falias, pfreq = _freq(config)
    need = max(2, int(np.ceil(len(members) / 2)))
    errs = {"bottom_up": [], "direct": [], "naive": []}
    used = []
    for k in range(1, MAX_ORIGINS + 1):
        origin = _period_start(last.to_period(pfreq) - k * H, pfreq)
        dates = pd.date_range(origin, periods=H + 1, freq=falias)[1:]
        actual = r_obs.reindex(dates)

        country_fcs = {}
        for c in members:
            key = (c, origin, H)
            if key not in cache:
                cache[key] = _with_global(gm, results[c],
                                          headline_at(results[c]["bt"], _headline_members(results[c]),
                                                      origin, dates), origin, dates)
            if cache[key] is not None:
                country_fcs[c] = cache[key]
        if len(country_fcs) < need:
            continue
        panel = pd.DataFrame(country_fcs)
        bu = panel.median(axis=1).where(panel.notna().sum(axis=1) >= need)

        dr = headline_at(direct["bt"], _headline_members(direct), origin, dates)
        nv = headline_at(direct["bt"], ["naive_seasonal"], origin, dates)
        if dr is None or nv is None:
            continue

        ok = actual.notna() & bu.notna() & dr.notna() & nv.notna()
        if not ok.any():
            continue
        errs["bottom_up"].append((bu - actual)[ok])
        errs["direct"].append((dr - actual)[ok])
        errs["naive"].append((nv - actual)[ok])
        used.append(origin)

    if not used:
        return None
    every = {m: pd.concat(v) for m, v in errs.items()}
    keep = scored_mask(every["naive"].index, config)
    if not keep.any():
        return None
    scored = {m: e[keep].to_numpy() for m, e in every.items()}
    rmse = {m: float(np.sqrt(np.mean(e ** 2))) for m, e in scored.items()}
    rmse_all = {m: float(np.sqrt(np.mean(e.to_numpy() ** 2))) for m, e in every.items()}
    _, p = diebold_mariano(scored["direct"], scored["bottom_up"], h=H)
    return {
        "rmse_bottom_up": rmse["bottom_up"],
        "rmse_direct":    rmse["direct"],
        "rmse_naive":     rmse["naive"],
        "rmse_bottom_up_all": rmse_all["bottom_up"],
        "rmse_direct_all":    rmse_all["direct"],
        "rmse_naive_all":     rmse_all["naive"],
        "n_scored":       int(keep.sum()),
        "n_points":       int(len(keep)),
        "dm_pvalue":      float(p),
        "n_origins":      len(used),
        "origins":        [o.strftime("%Y-%m") for o in used],
        "horizon":        H,
    }


def _md_check(md_pub, region, r_obs):
    """Max |our observed median - CEPAL published md_<region>| over the overlap."""
    pub = md_pub.get(f"md_{region}") if len(md_pub) else None
    if pub is None or pub.dropna().empty:
        return None
    pub = pub.dropna()
    both = pd.concat([r_obs, pub], axis=1, keys=["ours", "pub"]).dropna()
    if both.empty:
        return None
    d = (both["ours"] - both["pub"]).abs()
    recent = d[d.index >= d.index.max() - pd.DateOffset(months=24)]
    return {
        "max_abs_diff": float(d.max()),
        "share_within_0.01": float((d < 0.01).mean()),
        "max_abs_diff_24m": float(recent.max()),
        "last_published": pub.index.max().strftime("%Y-%m"),
    }


def add_regional_benchmark(region_results, results, config, global_model=None):
    """Augment aggregate_regions output (the published bottom-up medians, which
    are never replaced) with md_check and — unless config `regional_benchmark`
    is false — a direct regional forecast and the common backtest scoring
    bottom-up, direct and naive. With `global_model` (global_model.apply_global),
    the bottom-up side blends it in where the country's published forecast does."""
    if not region_results:
        return region_results
    run_benchmark = config.get("regional_benchmark", True)
    is_gdp = config["target"]["label"] == "gdp_yoy"
    falias, pfreq = _freq(config)
    md_pub = pd.DataFrame() if is_gdp else _load_published_medians(config)
    cfg_r = _regional_config(config)
    cache = {}

    for region, rr in region_results.items():
        members = [c for c in config["regions"][region]
                   if results.get(c) is not None and results[c].get("bt")
                   and results[c].get("observed_yoy") is not None]
        rr["median_bottom_up"] = rr["median"]
        rr["annual_bottom_up"] = rr["annual"]
        if len(members) < 2:
            continue

        panel = pd.DataFrame({c: results[c]["observed_yoy"] for c in members}).sort_index()
        cov = panel.notna().sum(axis=1)
        need = max(2, int(np.ceil(MIN_COVERAGE * len(members))))
        covered = cov[cov >= need]
        if covered.empty:
            continue
        start, last = covered.index.min(), covered.index.max()
        r_obs = panel.median(axis=1).where(cov >= need).dropna()
        rr["md_check"] = _md_check(md_pub, region, r_obs)
        rr["last_observed"] = last      # last period with >= half the members observed
        if not run_benchmark:
            continue

        # Regional series to forecast directly: observed median through `last`,
        # with members whose data ends earlier carried by their own headline
        # forecasts (same blending bottom-up uses), so the latest periods keep
        # the full panel composition instead of only the early reporters.
        fill = pd.DataFrame({c: _headline_fc(results[c], is_gdp) for c in members
                             if _headline_fc(results[c], is_gdp) is not None})
        blend = panel.combine_first(fill)
        idx = pd.date_range(start, last, freq=falias)
        series = blend.reindex(idx).median(axis=1).interpolate(limit_area="inside").dropna()
        series = series.asfreq(falias)
        series.name = region

        print(f"\n ===== Direct regional forecast {region} ({len(members)} members, "
              f"{series.index[0]:%Y-%m}..{series.index[-1]:%Y-%m}) =====")
        try:
            direct = forecast_series(region, series, series, series, cfg_r,
                                     config["models"], observed_yoy=series,
                                     print_summary=False)
        except Exception as e:
            import traceback; traceback.print_exc()
            rr["backtest"] = {"error": f"direct forecast failed: {e}"}
            continue

        H = direct["bt"]["config"]["parameters"]["horizon"]
        bt = _backtest(region, members, results, direct, r_obs, last, H, config, cache, global_model)
        rr["backtest"] = bt or {"error": "no usable backtest origin"}

        # Direct production line: trailing actual median + direct headline forecast.
        d_fc = _headline_fc(direct, False)
        if d_fc is None or not len(d_fc):
            continue
        hist = series[series.index >= d_fc.index[0] - pd.DateOffset(months=HISTORY_MONTHS)]
        line = pd.concat([hist, d_fc]).sort_index()
        line = line[~line.index.duplicated(keep="first")]
        line.name = region
        ann = line.groupby(line.index.year).mean()
        n_bu = rr["annual"]["n"] if "n" in rr["annual"] else None
        annual = pd.DataFrame({"median": ann})
        annual["n"] = [int(n_bu.get(y, len(members))) if n_bu is not None else len(members)
                       for y in annual.index]
        annual = annual[annual.index.isin(rr["annual"].index)] if len(rr["annual"]) else annual

        rr["median_direct"] = line
        rr["annual_direct"] = annual
        rr["direct_models"] = _headline_members(direct)
        rr["direct_leaderboard"] = direct["leaderboard"]

    return region_results


def display_regional_benchmark(region_results):
    if not region_results:
        return
    print("\n" + " REGIONAL BENCHMARK (published = bottom-up median) ".center(72, "="))
    print(f"  {'region':<7}{'RMSE bu':>9}{'RMSE dir':>10}{'RMSE naive':>12}"
          f"{'DM p':>7}{'orig':>6}  md_ check (max abs diff, 24m)")
    for reg, rr in region_results.items():
        bt = rr.get("backtest") or {}
        md = rr.get("md_check") or {}
        md_s = f"{md['max_abs_diff_24m']:.2f}" if md else "-"
        if "rmse_bottom_up" in bt:
            print(f"  {reg:<7}{bt['rmse_bottom_up']:>9.3f}{bt['rmse_direct']:>10.3f}"
                  f"{bt['rmse_naive']:>12.3f}{bt['dm_pvalue']:>7.2f}{bt['n_origins']:>6}  {md_s}")
        else:
            print(f"  {reg:<7}  {bt.get('error', 'benchmark not run')}  md_ check: {md_s}")
