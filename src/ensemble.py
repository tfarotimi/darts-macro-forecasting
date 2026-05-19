import warnings
import pandas as pd
import numpy as np
from statsmodels.tsa.arima.model import ARIMA as SMARIMA

from src.data import build_future_covariates, reconstruct_levels
from src.models import build_models, fit_predict


def select_exog(train_series, future_cov, alpha=0.10):
    """
    Drop exogenous variables whose ARIMA p-value > alpha.

    Fits a cheap ARIMA(2,0,1) on the training window to get p-values for each
    exog column.  Since VIF pruning already removed collinearity, one-pass
    elimination is valid: variables are approximately orthogonal, so dropping
    several at once doesn't distort the remaining p-values meaningfully.

    Returns the list of column names that survive (falls back to all columns if
    the fit fails or everything would be dropped).
    """
    all_cols = list(future_cov.components)
    if not all_cols:
        return all_cols

    # Slice exog to the training window
    try:
        fc_df = future_cov.to_dataframe()
        exog = fc_df.loc[train_series.index[0]:train_series.index[-1]]
        if exog.isnull().any().any():
            exog = exog.dropna()
    except Exception:
        return all_cols

    target = train_series.to_series() if hasattr(train_series, "to_series") else train_series
    target = target.loc[exog.index]

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            sm_fit = SMARIMA(target, exog=exog, order=(2, 0, 1)).fit()
    except Exception as e:
        print(f"  [pval] screening fit failed ({e}), keeping all columns")
        return all_cols

    pvals = sm_fit.pvalues
    dropped = [c for c in all_cols if c in pvals.index and pvals[c] > alpha]
    kept   = [c for c in all_cols if c not in dropped]

    for c in dropped:
        print(f"  [pval] dropping {c} (p={pvals[c]:.3f})")
    if dropped:
        print(f"  [pval] remainder: {kept or '(none)'}")

    return kept if kept else all_cols  # never drop everything


def print_sarimax_summary(model, series, future_cov=None):
    """Refit AutoARIMA order with statsmodels for a full summary table."""

    fitted = model.model.model_
    p, q, P, Q, s, d, D = fitted["arma"]
    seasonal_order = (P, D, Q, s) if s > 1 else (0, 0, 0, 0)

    exog = None
    if future_cov is not None:
        # Convert darts TimeSeries to DataFrame, then align to series index
        exog = future_cov.to_dataframe().loc[series.index]


    sm_fit = SMARIMA(
        series, exog=exog,
        order=(p, d, q),
        seasonal_order=seasonal_order,
    ).fit()

    def stars(p):
        return "***" if p < 0.01 else "**" if p < 0.05 else "*" if p < 0.1 else ""

    order_str = f"ARIMA({p},{d},{q})"
    if any([P, D, Q]):
        order_str += f"({P},{D},{Q})[{s}]"

    params = sm_fit.params
    pvals  = sm_fit.pvalues

    arma_rows = [(n, params[n], pvals[n]) for n in params.index
                if n.startswith(("ar.", "ma."))]
    exog_rows = [(n, params[n], pvals[n]) for n in params.index
                if n not in ("const", "sigma2") and not n.startswith(("ar.", "ma."))]

    print(f"\n  order : {order_str}  |  n={int(sm_fit.nobs)}"
        f"  |  AIC={sm_fit.aic:.1f}  BIC={sm_fit.bic:.1f}")
    print(f"  LB(Q) p={sm_fit.test_serial_correlation('ljungbox')[0][1][0]:.3f}"
        f"  |  JB p={sm_fit.test_normality('jarquebera')[0][1]:.3f}")

    if arma_rows:
        print("  --- AR/MA ---")
        for n, c, pv in arma_rows:
            print(f"    {n:<10} {c:+.4f}  {stars(pv)}")

    if exog_rows:
        print("  --- exog ---")
        for n, c, pv in exog_rows:
            print(f"    {n:<14} {c:+.4f}  {stars(pv)}")

    return sm_fit

def ensemble(country, series_raw, series, leaderboard, config, kept_cols, print_summary=True):
    """
    Forecast using full series and best-performing models. Display sarimax summary,

    Returns:
        country,
        metrics of best performing models,
        best model,
        all forecasts,
        history (preceding  2years),
        arima-projected exogenous variable forecasts used in forecast

    """

    target_lbl = config["target"]["label"]
    horizon = config["parameters"]["horizon"]
    test = config["parameters"]["test"]
    valid = leaderboard.dropna(subset=["rmse_yoy_pp"]).index.tolist()

    fcs = {}
    annual = {}
    yoy_df = {}

    # Build covariates from FULL series for final forecast
    future_cov_full = build_future_covariates(country, series, config, kept_cols=kept_cols)


    val_models = build_models(valid, config)

    for name in valid:
        m = val_models[name]
        model, fc = fit_predict(m, series, horizon, future_cov_full)

        if isinstance(fc, Exception):
            continue

        if name == "auto_arima" and print_summary:
            print(f"\n  --- SARIMAX summary for {country} ---")
            try:
                print_sarimax_summary(model, series, future_cov_full)
            except Exception as e:
                print(f"  [summary failed: {e}]")

        fcs[name] = fc.to_series()

        log_gdp = None
        annual_df = None

        if target_lbl == 'gdp_yoy':

            log_gdp = np.log(series_raw)

            anchor_full = float(log_gdp.iloc[-1])

            fc = fcs[name]

            full = reconstruct_levels(anchor_full, fc, log_gdp)
            yoy = full.pct_change(4) * 100
            history = yoy.copy()
            ann = yoy.groupby(yoy.index.year).mean()
            annual[name] = {
                2025: ann.get(2025, np.nan),
                2026: ann.get(2026, np.nan),
                2027: ann.get(2027, np.nan),
            }
            yoy_df[name] = pd.DataFrame(yoy).dropna()["2026-01-01":"2027-12-31"]

            annual_df = pd.DataFrame(annual).T
        elif target_lbl == 'cpi_yoy':
            history = series.copy()

    best_model = leaderboard.index[0]
    naive_rmse = leaderboard["rmse_yoy_pp"].get("naive_seasonal", np.inf)
    ensemble_members = [
        n for n in valid
        if n in fcs
        and n != "naive_seasonal"
        and leaderboard["rmse_yoy_pp"].get(n, np.inf) < naive_rmse
    ]
    if ensemble_members:
        fcs["ensemble"] = (pd.concat([fcs[n] for n in ensemble_members], axis=1)
                             .mean(axis=1))
    return {
        "country":     country,
        "yoy": yoy_df,
        "leaderboard": leaderboard,
        "annual":annual_df,
        "best_model":  best_model,
        "log_gdp": log_gdp,
        "fcs":         fcs,
        "history":     history,
        "future_cov":  future_cov_full,
    }
