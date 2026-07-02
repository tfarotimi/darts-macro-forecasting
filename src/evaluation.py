import numpy as np
import pandas as pd

from darts import TimeSeries

from src.models import build_models, fit_predict
from src.metrics import theil_u2, skill_score, diebold_mariano
from src.output import reconstruct_levels

MAX_ORIGINS = 5  # cap on rolling-origin windows per country/model, most recent first
BENCHMARK_ONLY = ("naive_seasonal", "ao_benchmark")  # leaderboard-only, excluded from ensemble/best_model


def _rolling_origins(n_obs, horizon, min_train):
    """Non-overlapping expanding-window origins (stride = horizon), most recent
    first and capped at MAX_ORIGINS, returned oldest-to-newest. Falls back to a
    single origin (matching the old fixed train/test split) on short series."""
    last = n_obs - horizon
    if last < min_train:
        return [last] if last > 0 else []
    origins, t = [], last
    while t >= min_train and len(origins) < MAX_ORIGINS:
        origins.append(t)
        t -= horizon
    return sorted(origins)


def _origin_errors(model, series, series_raw, train_end, horizon, cov, target_lbl):
    """Fit on series[:train_end], forecast `horizon` steps, return the forecast
    error array (forecast - actual) in target units, or None if unusable."""
    train_o = series.iloc[:train_end]
    test_o = series.iloc[train_end: train_end + horizon]
    if len(test_o) < horizon:
        return None

    # Slice to the full remaining pre-built covariate range, not just through
    # test_o's last date — regression models (linreg/random_forest) use forward
    # lags_future_covariates that reach past the forecast horizon's end.
    cov_window = cov.slice(train_o.index[0], cov.end_time()) if cov is not None else None
    _, fc = fit_predict(model, train_o, horizon, cov_window)
    if isinstance(fc, Exception):
        return None

    if target_lbl == 'gdp_yoy':
        log_gdp = np.log(series_raw)
        log_gdp_train = log_gdp[log_gdp.index.isin(train_o.index)]
        anchor = float(log_gdp_train.iloc[-1])
        lvls = reconstruct_levels(anchor, fc.to_series(), log_gdp_train)
        yoy = lvls.pct_change(4) * 100
        yoy_fc = yoy[yoy.index.isin(test_o.index)]
        raw_yoy = series_raw.pct_change(4).dropna() * 100
        test_vals = raw_yoy[raw_yoy.index.isin(test_o.index)].values
        fc_vals = yoy_fc.values
    else:
        test_ts = test_o if isinstance(test_o, TimeSeries) else TimeSeries.from_series(test_o)
        fc_vals = fc.slice_intersect(test_ts).values().flatten()
        test_vals = test_ts.slice_intersect(fc).values().flatten()

    if len(fc_vals) == 0 or len(fc_vals) != len(test_vals):
        return None
    return fc_vals - test_vals


def _aligned_pool(by_origin, names, origins):
    """Restrict each model in `names` to the origins where ALL of them produced
    a valid error array, in matching order — avoids shape mismatches when models
    fail at different origins."""
    common = [o for o in origins if all(o in by_origin.get(n, {}) for n in names)]
    pooled = {
        n: (np.concatenate([by_origin[n][o] for o in common]) if common else np.array([]))
        for n in names
    }
    return pooled, common


def evaluate_models(models, inputs, config):
    series     = inputs["series"]
    cov_arima  = inputs["future_cov_arima"]
    cov_ml     = inputs["future_cov_ml"]
    series_raw = inputs["series_raw"]
    target_lbl = config["target"]["label"]
    horizon    = config["parameters"]["horizon"]
    lags       = config["parameters"]["lags"]
    seasonal_k = 4 if config["target"]["frequency"] == "Q" else 12

    def cov_for(name):
        if name == "auto_arima":
            return cov_arima
        if name == "ao_benchmark":
            return None
        return cov_ml

    # Rolling-origin (pseudo-out-of-sample) backtest: re-fit every model at each
    # expanding-window origin and pool forecast errors across origins, instead of
    # scoring off a single fixed train/test split.
    min_train = max(lags + seasonal_k, 2 * seasonal_k)
    origins = _rolling_origins(len(series), horizon, min_train)
    print(f"  [rolling-origin] {len(origins)} window(s), train sizes {origins}")

    by_origin = {name: {} for name in models}
    for train_end in origins:
        fresh = build_models(models, config)
        for name in models:
            diff = _origin_errors(fresh[name], series, series_raw, train_end,
                                   horizon, cov_for(name), target_lbl)
            if diff is not None:
                by_origin[name][train_end] = diff

    comparison = {}
    errors = {}  # per-model pooled residual arrays for DM / Theil U2 / bootstrap CI
    for name, per_origin in by_origin.items():
        if not per_origin:
            comparison[name] = {"rmse_yoy_pp": np.nan, "error": "no valid rolling-origin window"}
            continue
        pooled = np.concatenate([per_origin[o] for o in origins if o in per_origin])
        errors[name] = pooled
        comparison[name] = {
            "rmse_yoy_pp": float(np.sqrt((pooled ** 2).mean())),
            "mae_yoy_pp":  float(np.abs(pooled).mean()),
            "n_origins":   len(per_origin),
        }

    # Ensemble using the same "beats naive" rule as production, pooled over the
    # origins common to every ensemble member
    naive_rmse = comparison.get("naive_seasonal", {}).get("rmse_yoy_pp", np.inf)
    ens_members = [
        n for n, row in comparison.items()
        if n not in BENCHMARK_ONLY and n in by_origin and by_origin[n]
        and row.get("rmse_yoy_pp", np.inf) < naive_rmse
    ]
    if ens_members:
        _, common = _aligned_pool(by_origin, ens_members, origins)
        if common:
            ens_per_origin = {o: np.mean([by_origin[n][o] for n in ens_members], axis=0) for o in common}
            by_origin["ensemble"] = ens_per_origin
            ens_err = np.concatenate([ens_per_origin[o] for o in common])
            errors["ensemble"] = ens_err
            comparison["ensemble"] = {
                "rmse_yoy_pp": float(np.sqrt((ens_err ** 2).mean())),
                "mae_yoy_pp":  float(np.abs(ens_err).mean()),
                "n_origins":   len(common),
            }

    # Post-hoc skill metrics relative to naive_seasonal, pooled over the origins
    # common to both series being compared
    for name, row in comparison.items():
        if name == "naive_seasonal" or not by_origin.get("naive_seasonal") or not by_origin.get(name):
            row["theil_u2"] = np.nan
            row["skill_score"] = np.nan
            row["dm_pvalue"] = np.nan
            continue
        aligned, common = _aligned_pool(by_origin, [name, "naive_seasonal"], origins)
        if not common:
            row["theil_u2"] = np.nan
            row["skill_score"] = np.nan
            row["dm_pvalue"] = np.nan
            continue
        e, ne = aligned[name], aligned["naive_seasonal"]
        row["theil_u2"] = theil_u2(e, ne)
        row["skill_score"] = skill_score(e, ne)
        _, p = diebold_mariano(e, ne)
        row["dm_pvalue"] = p

    leaderboard = (pd.DataFrame(comparison).T
                     .sort_values("rmse_yoy_pp", na_position="last"))

    # Per-horizon errors: stack each model's origin error arrays into a
    # (n_origins x H) matrix (ragged tails padded with NaN). Column h is the
    # error at forecast step h+1 across origins — this is what lets the CI band
    # scale by horizon instead of pooling every horizon into one flat array.
    errors_by_h = {}
    for name, per_origin in by_origin.items():
        if not per_origin:
            continue
        arrs = [np.asarray(per_origin[o], dtype=float)
                for o in origins if o in per_origin]
        if not arrs:
            continue
        h_max = max(len(a) for a in arrs)
        M = np.full((len(arrs), h_max), np.nan)
        for i, a in enumerate(arrs):
            M[i, :len(a)] = a
        errors_by_h[name] = M

    return leaderboard, errors, errors_by_h
