import numpy as np
import pandas as pd

from darts import TimeSeries

from src.models import build_models, fit_predict
from src.metrics import theil_u2, skill_score, diebold_mariano
from src.output import reconstruct_levels
from src.ensemble import origin_covariates, rule_members, BENCHMARKS

MAX_ORIGINS = 5  # cap on rolling-origin windows per country/model, most recent first
BENCHMARK_ONLY = BENCHMARKS  # leaderboard-only, excluded from ensemble/best_model


def scored_mask(dates, config):
    """True for test periods that count toward the decision metrics.

    Periods in evaluation.exclude_periods (2020-03..2021-06: the COVID lockdown
    shock and the 12-month base effect it leaves in YoY rates) are still forecast
    and reported (`rmse_all_pp`), but they don't decide which models beat naive,
    ensemble membership or the reliability ratings. A shock no model could have
    foreseen says little about the next two years, and squared errors that large
    would otherwise decide the ranking on their own."""
    dates = pd.DatetimeIndex(dates)
    keep = np.ones(len(dates), dtype=bool)
    for start, end in ((config.get("evaluation") or {}).get("exclude_periods") or []):
        keep &= ~((dates >= pd.Timestamp(start)) & (dates <= pd.Timestamp(end)))
    return keep


def _rmse(e):
    return float(np.sqrt(np.mean(e ** 2))) if len(e) else np.nan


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


def _origin_errors(name, model, series, series_raw, train_end, horizon, cov, target_lbl):
    """Fit on series[:train_end], forecast `horizon` steps, return (dates, errors)
    with errors = forecast - actual in target units, or None if unusable (the
    reason is printed: a silent skip once hid that a model never ran)."""
    train_o = series.iloc[:train_end]
    test_o = series.iloc[train_end: train_end + horizon]
    if len(test_o) < horizon:
        return None
    at = f"{train_o.index[-1]:%Y-%m}"

    # The whole covariate frame (built at this origin: history + projection through
    # the horizon). Regression models' covariate lags look back up to lags-1
    # periods, so the history before the training start is kept too.
    # Covariates selected at this origin can start later than the series (a
    # column the full-series selection didn't pick): train from their start.
    if cov is not None and cov.start_time() > train_o.index[0]:
        train_o = train_o.loc[cov.start_time():]
    cov_window = cov
    _, fc = fit_predict(model, train_o, horizon, cov_window)
    if isinstance(fc, Exception):
        print(f"  [backtest] {name} failed at origin {at}: {type(fc).__name__}: {fc}")
        return None

    if target_lbl == 'gdp_yoy':
        log_gdp = np.log(series_raw)
        log_gdp_train = log_gdp[log_gdp.index.isin(train_o.index)]
        anchor = float(log_gdp_train.iloc[-1])
        lvls = reconstruct_levels(anchor, fc.to_series(), log_gdp_train)
        yoy = lvls.pct_change(4) * 100
        yoy_fc = yoy[yoy.index.isin(test_o.index)]
        raw_yoy = series_raw.pct_change(4) * 100
        dates = yoy_fc.index
        fc_vals = yoy_fc.values
        test_vals = raw_yoy.reindex(dates).values
    else:
        test_ts = test_o if isinstance(test_o, TimeSeries) else TimeSeries.from_series(test_o)
        fc_in = fc.slice_intersect(test_ts)
        dates = fc_in.time_index
        fc_vals = fc_in.values().flatten()
        test_vals = test_ts.slice_intersect(fc).values().flatten()

    if len(fc_vals) == 0 or len(fc_vals) != len(test_vals):
        print(f"  [backtest] {name} at origin {at}: forecast/actual misaligned — skipped")
        return None
    err = np.asarray(fc_vals, dtype=float) - np.asarray(test_vals, dtype=float)
    if not np.isfinite(err).all():
        print(f"  [backtest] {name} at origin {at}: non-finite forecast errors — skipped")
        return None
    return pd.DatetimeIndex(dates), err


def _paired(by_origin, a, b, origins, config, scored=True):
    """Errors of models a and b on the same dates at the origins both completed."""
    ea, eb = [], []
    for o in origins:
        if o in by_origin.get(a, {}) and o in by_origin.get(b, {}):
            both = pd.concat([pd.Series(by_origin[a][o][1], index=by_origin[a][o][0]),
                              pd.Series(by_origin[b][o][1], index=by_origin[b][o][0])],
                             axis=1, join="inner")
            if scored:
                both = both[scored_mask(both.index, config)]
            ea.append(both.iloc[:, 0].to_numpy())
            eb.append(both.iloc[:, 1].to_numpy())
    if not ea:
        return np.array([]), np.array([])
    return np.concatenate(ea), np.concatenate(eb)


def evaluate_models(models, inputs, config):
    """Rolling-origin backtest. Returns (leaderboard, errors, errors_by_h, by_origin).

    leaderboard  rmse_yoy_pp / mae_yoy_pp / skill_score / dm_pvalue are scored on
                 the periods outside evaluation.exclude_periods (the decision
                 metrics); rmse_all_pp scores every period
    errors       per-model pooled errors, all periods
    errors_by_h  per-model (n_origins x H) error matrices, all periods (CI bands)
    by_origin    {model: {origin: (dates, errors)}}, for diagnostics"""
    name_      = inputs["name"]
    series     = inputs["series"]
    series_raw = inputs["series_raw"]
    target_lbl = config["target"]["label"]
    horizon    = config["parameters"]["horizon"]
    lags       = config["parameters"]["lags"]
    seasonal_k = 4 if config["target"]["frequency"] == "Q" else 12

    # Rolling-origin (pseudo-out-of-sample) backtest: at each expanding-window
    # origin, rebuild the covariates from data up to that origin (selection,
    # z-scoring and ARIMA projection: origin_covariates), re-fit every model, and
    # pool forecast errors across origins.
    min_train = max(lags + seasonal_k, 2 * seasonal_k)
    origins = _rolling_origins(len(series), horizon, min_train)
    print(f"  [rolling-origin] {len(origins)} window(s), train sizes {origins}")

    by_origin = {name: {} for name in models}
    for train_end in origins:
        fresh = build_models(models, config)
        cov_ml = cov_arima = None
        if any(m.supports_future_covariates for m in fresh.values()):
            train_o = series.iloc[:train_end]
            try:
                cov_ml, cov_arima = origin_covariates(name_, train_o, config)
            except Exception as e:
                print(f"  [backtest] covariates failed at origin {train_o.index[-1]:%Y-%m}: "
                      f"{type(e).__name__}: {e}")
        for name in models:
            cov = None if not fresh[name].supports_future_covariates else (
                cov_arima if name == "auto_arima" else cov_ml)
            out = _origin_errors(name, fresh[name], series, series_raw, train_end,
                                 horizon, cov, target_lbl)
            if out is not None:
                by_origin[name][train_end] = out

    def row(per_origin):
        os_ = [o for o in origins if o in per_origin]
        every = np.concatenate([per_origin[o][1] for o in os_])
        scored = np.concatenate([per_origin[o][1][scored_mask(per_origin[o][0], config)] for o in os_])
        return {
            "rmse_yoy_pp": _rmse(scored),
            "mae_yoy_pp":  float(np.abs(scored).mean()) if len(scored) else np.nan,
            "rmse_all_pp": _rmse(every),
            "n_origins":   len(os_),
            "n_scored":    len(scored),
        }, every

    comparison = {}
    errors = {}  # per-model pooled residual arrays (all periods)
    for name, per_origin in by_origin.items():
        if not per_origin:
            comparison[name] = {"rmse_yoy_pp": np.nan, "error": "no valid rolling-origin window"}
            continue
        comparison[name], errors[name] = row(per_origin)

    # Backtest ensemble: the production entry rule (ensemble.rule_members) applied
    # to these RMSEs, members averaged at the origins where all of them completed.
    ens_members, _ = rule_members({n: r.get("rmse_yoy_pp", np.nan) for n, r in comparison.items()},
                                  config)
    common = [o for o in origins if all(o in by_origin[n] for n in ens_members)]
    if ens_members and common:
        ens = {}
        for o in common:
            dates = by_origin[ens_members[0]][o][0]
            if all(by_origin[n][o][0].equals(dates) for n in ens_members):
                ens[o] = (dates, np.mean([by_origin[n][o][1] for n in ens_members], axis=0))
        if ens:
            by_origin["ensemble"] = ens
            comparison["ensemble"], errors["ensemble"] = row(ens)

    # Skill metrics relative to naive_seasonal, on the scored periods of the
    # origins common to both. DM uses the horizon as its autocorrelation lag.
    for name, r in comparison.items():
        r["theil_u2"] = r["skill_score"] = r["dm_pvalue"] = np.nan
        if name == "naive_seasonal" or not by_origin.get("naive_seasonal") or not by_origin.get(name):
            continue
        e, ne = _paired(by_origin, name, "naive_seasonal", origins, config)
        if not len(e):
            continue
        r["theil_u2"] = theil_u2(e, ne)
        r["skill_score"] = skill_score(e, ne)
        _, r["dm_pvalue"] = diebold_mariano(e, ne, h=horizon)

    leaderboard = (pd.DataFrame(comparison).T
                     .sort_values("rmse_yoy_pp", na_position="last"))

    # Per-horizon errors: stack each model's origin error arrays into a
    # (n_origins x H) matrix (ragged tails padded with NaN). Column h is the
    # error at forecast step h+1 across origins — this is what lets the CI band
    # scale by horizon instead of pooling every horizon into one flat array.
    # All periods, COVID included: the band describes forecast uncertainty, and
    # dropping the worst episode would make it look narrower than it is.
    errors_by_h = {}
    for name, per_origin in by_origin.items():
        arrs = [np.asarray(per_origin[o][1], dtype=float) for o in origins if o in per_origin]
        if not arrs:
            continue
        h_max = max(len(a) for a in arrs)
        M = np.full((len(arrs), h_max), np.nan)
        for i, a in enumerate(arrs):
            M[i, :len(a)] = a
        errors_by_h[name] = M

    return leaderboard, errors, errors_by_h, by_origin
