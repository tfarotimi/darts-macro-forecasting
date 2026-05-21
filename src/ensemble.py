import warnings
import pandas as pd
import numpy as np
from statsmodels.tsa.arima.model import ARIMA as SMARIMA
from statsmodels.stats.diagnostic import het_arch

from src.data import build_future_covariates, reconstruct_levels
from src.models import build_models, fit_predict


def extract_rf_importances(rf_model, future_cov_cols, lags=12, fc_lags=12):
    """
    Return {variable_name: aggregated_importance} from a fitted Darts
    RandomForestModel.  Sums importance across all lag features per variable.

    Tries name-based grouping first (using whatever attribute Darts exposes
    for feature names); falls back to positional grouping if names aren't
    available.  Positional layout: [target_lag_-L, ..., target_lag_-1,
    cov1_lag_0, ..., cov1_lag_{F-1}, cov2_lag_0, ...].
    """
    # Locate the underlying sklearn estimator
    sk = None
    for attr in ("model", "_model", "estimator", "_estimator"):
        cand = getattr(rf_model, attr, None)
        if cand is None:
            continue
        if hasattr(cand, "feature_importances_"):
            sk = cand
            break
        # Sometimes Darts wraps sklearn one level deeper
        nested = getattr(cand, "model", None) or getattr(cand, "estimator", None)
        if nested is not None and hasattr(nested, "feature_importances_"):
            sk = nested
            break

    if sk is None:
        return {}
    fi = sk.feature_importances_

    # Try name-based grouping first
    feature_names = None
    for attr in ("lagged_feature_names_", "lagged_feature_names",
                 "feature_names_in_"):
        cand = getattr(rf_model, attr, None) or getattr(sk, attr, None)
        if cand is not None and len(cand) == len(fi):
            feature_names = [str(n) for n in cand]
            break

    grouped = {"target_lags": 0.0}
    for col in future_cov_cols:
        grouped[col] = 0.0

    if feature_names is not None:
        for name, imp in zip(feature_names, fi):
            matched = False
            for col in future_cov_cols:
                if col in name:
                    grouped[col] += float(imp)
                    matched = True
                    break
            if not matched:
                grouped["target_lags"] += float(imp)
    else:
        # Positional fallback
        expected = lags + fc_lags * len(future_cov_cols)
        if len(fi) != expected:
            return {}
        grouped["target_lags"] = float(fi[:lags].sum())
        offset = lags
        for col in future_cov_cols:
            grouped[col] = float(fi[offset:offset + fc_lags].sum())
            offset += fc_lags

    return {k: v for k, v in grouped.items() if v > 0}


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
    # Regime dummies go through the same significance filter as everything else.
    # We did try exempting them ("always keep policy controls"), but with small
    # samples (e.g. ARG n=47), forcing dummies the data can't identify just
    # consumes degrees of freedom and breaks AR/MA identification.  Letting the
    # p-value decide is empirically the better trade-off for forecast quality.
    dropped = [c for c in all_cols if c in pvals.index and pvals[c] > alpha]
    kept   = [c for c in all_cols if c not in dropped]

    for c in dropped:
        print(f"  [pval] dropping {c} (p={pvals[c]:.3f})")
    if dropped:
        print(f"  [pval] remainder: {kept or '(none)'}")

    return kept if kept else all_cols  # never drop everything


def sarimax_diagnostics(model, series, future_cov=None, verbose=True):
    """
    Refit AutoARIMA order with statsmodels, print summary, and return a
    structured dict of coefficients and residual diagnostics for downstream
    reporting (HTML / Excel).
    """
    fitted = model.model.model_
    p, q, P, Q, s, d, D = fitted["arma"]
    seasonal_order = (P, D, Q, s) if s > 1 else (0, 0, 0, 0)

    exog = None
    if future_cov is not None:
        exog = future_cov.to_dataframe().loc[series.index]

    sm_fit = SMARIMA(
        series, exog=exog,
        order=(p, d, q),
        seasonal_order=seasonal_order,
    ).fit()

    def stars(pv):
        return "***" if pv < 0.01 else "**" if pv < 0.05 else "*" if pv < 0.1 else ""

    order_str = f"ARIMA({p},{d},{q})"
    if any([P, D, Q]):
        order_str += f"({P},{D},{Q})[{s}]"

    params = sm_fit.params
    pvals  = sm_fit.pvalues

    arma_rows = [(n, float(params[n]), float(pvals[n])) for n in params.index
                 if n.startswith(("ar.", "ma."))]
    exog_rows = [(n, float(params[n]), float(pvals[n])) for n in params.index
                 if n not in ("const", "sigma2") and not n.startswith(("ar.", "ma."))]

    # Residual diagnostics
    lb_p = float(sm_fit.test_serial_correlation("ljungbox")[0][1][0])
    jb_p = float(sm_fit.test_normality("jarquebera")[0][1])
    try:
        arch_p = float(het_arch(sm_fit.resid.dropna(), nlags=12)[1])
    except Exception:
        arch_p = float("nan")

    diagnostics = {
        "order":        order_str,
        "n":            int(sm_fit.nobs),
        "aic":          float(sm_fit.aic),
        "bic":          float(sm_fit.bic),
        "converged":    bool(sm_fit.mle_retvals.get("converged", False))
                        if hasattr(sm_fit, "mle_retvals") else None,
        "lb_pvalue":    lb_p,
        "jb_pvalue":    jb_p,
        "arch_pvalue":  arch_p,
        "arma_coefs":   arma_rows,
        "exog_coefs":   exog_rows,
    }

    if verbose:
        print(f"\n  order : {order_str}  |  n={int(sm_fit.nobs)}"
              f"  |  AIC={sm_fit.aic:.1f}  BIC={sm_fit.bic:.1f}")
        print(f"  LB(Q) p={lb_p:.3f}  |  JB p={jb_p:.3f}  |  ARCH-LM p={arch_p:.3f}")
        if arma_rows:
            print("  --- AR/MA ---")
            for n, c, pv in arma_rows:
                print(f"    {n:<10} {c:+.4f}  {stars(pv)}")
        if exog_rows:
            print("  --- exog ---")
            for n, c, pv in exog_rows:
                print(f"    {n:<14} {c:+.4f}  {stars(pv)}")

    return diagnostics

def ensemble(country, series_raw, series, leaderboard, config,
             arima_cols, ml_cols, test_residuals=None, print_summary=True):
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
    # Exclude meta-rows: "ensemble" is derived from the others, not a fittable model
    valid = [n for n in leaderboard.dropna(subset=["rmse_yoy_pp"]).index.tolist()
             if n != "ensemble"]

    fcs = {}
    fcs_yoy = {}  # GDP only: YoY-reconstructed forecasts per model
    annual = {}
    yoy_df = {}
    sarimax_diag = None
    rf_importances = {}

    # Build both covariate sets from FULL series for final forecast
    cov_ml_full    = build_future_covariates(country, series, config, kept_cols=ml_cols)
    if list(arima_cols) != list(ml_cols):
        cov_arima_full = build_future_covariates(country, series, config, kept_cols=arima_cols)
    else:
        cov_arima_full = cov_ml_full

    def cov_for(name):
        return cov_arima_full if name == "auto_arima" else cov_ml_full

    val_models = build_models(valid, config)

    for name in valid:
        m = val_models[name]
        model, fc = fit_predict(m, series, horizon, cov_for(name))

        if isinstance(fc, Exception):
            continue

        if name == "auto_arima":
            if print_summary:
                print(f"\n  --- SARIMAX summary for {country} ---")
            try:
                sarimax_diag = sarimax_diagnostics(model, series, cov_arima_full,
                                                   verbose=print_summary)
            except Exception as e:
                print(f"  [summary failed: {e}]")

        if name == "random_forest":
            try:
                rf_importances = extract_rf_importances(model, list(ml_cols))
            except Exception as e:
                print(f"  [rf importance failed: {e}]")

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

            # YoY forecast series indexed at the forecast dates only —
            # used by the report's narrative, value table, and CI overlay.
            fcs_yoy[name] = yoy.loc[fc.index]

            annual_df = pd.DataFrame(annual).T
        elif target_lbl == 'cpi_yoy':
            history = series.copy()

    # Best individual model (ensemble is a meta-row, can't be refit on full series)
    best_model = next(
        (m for m in leaderboard.index if m not in ("ensemble", "naive_seasonal")),
        leaderboard.index[0],
    )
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
        if target_lbl == 'gdp_yoy':
            anchor_full = float(np.log(series_raw).iloc[-1])
            ens_qoq = fcs["ensemble"]
            ens_full = reconstruct_levels(anchor_full, ens_qoq, np.log(series_raw))
            ens_yoy = ens_full.pct_change(4) * 100
            fcs_yoy["ensemble"] = ens_yoy.loc[ens_qoq.index]
            # Also populate the annual table for the ensemble
            ann = ens_yoy.groupby(ens_yoy.index.year).mean()
            annual["ensemble"] = {
                2025: ann.get(2025, np.nan),
                2026: ann.get(2026, np.nan),
                2027: ann.get(2027, np.nan),
            }
            annual_df = pd.DataFrame(annual).T
    return {
        "country":     country,
        "yoy": yoy_df,
        "leaderboard": leaderboard,
        "annual":annual_df,
        "best_model":  best_model,
        "ensemble_members": ensemble_members,
        "log_gdp": log_gdp,
        "fcs":         fcs,
        "fcs_yoy":     fcs_yoy,
        "history":     history,
        "future_cov":  cov_ml_full,
        "future_cov_arima": cov_arima_full,
        "sarimax":     sarimax_diag,
        "rf_importances": rf_importances,
        "test_residuals": test_residuals or {},
    }
