import warnings
import pandas as pd
import numpy as np
from statsmodels.tsa.arima.model import ARIMA as SMARIMA
from statsmodels.stats.diagnostic import het_arch

from src.data import build_future_covariates, reconstruct_levels
from src.models import build_models, fit_predict


TREE_MODELS = ("random_forest",)   # models the leaf-exhaustion check applies to


def _is_degenerate(fc_series, lags, tol=1e-4):
    """Detect leaf-exhaustion / fixed-point convergence in a multi-step forecast.

    Tree models (RandomForest, XGBoost) use recursive prediction: once the
    forecast horizon exceeds `lags`, every input is the model's own prior output.
    The series then collapses to a repeating leaf-node mean.  We flag this by
    checking whether the tail has essentially zero variance.  A tolerance of
    1e-4 pp is tight enough that real economic forecasts never trip it, but the
    repeating-decimal signature (e.g. 2.680003, 2.680003, ...) always does.

    The tail window anchors to the END of the series (last 8 steps), not just
    `lags` steps in: the single transitional value right at the `lags`
    boundary (still partly influenced by real lagged inputs) can inflate the
    tail's std just enough to dodge a window that starts exactly at `lags`,
    letting an otherwise fully-collapsed forecast slip through.
    """
    n = len(fc_series)
    start = max(lags, n - 8)
    tail = fc_series.iloc[start:]
    if len(tail) < 3:
        return False
    return float(tail.std()) < tol


def _is_sustained_deflation(fc_series, threshold=-2.0, consec=3):
    """Return True if the forecast has `consec` or more consecutive months
    below `threshold` percent.  Sustained CPI deflation at this magnitude has
    never been observed in any LAC economy and signals extrapolation breakdown
    (e.g. a linear trend model running past the end of a disinflation episode).
    The model stays in fcs for diagnostics but is excluded from the ensemble."""
    count = 0
    for v in fc_series:
        if v < threshold:
            count += 1
            if count >= consec:
                return True
        else:
            count = 0
    return False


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

    # Longest-first so a longer component name is preferred when we have to
    # fall back to substring matching (prevents "rm" stealing "itcrm").
    cols_by_len = sorted(future_cov_cols, key=len, reverse=True)

    def _attribute(name):
        """Map a Darts lagged-feature name to its covariate (or target bucket).

        Darts names look like ``{component}_futcov_lag{k}`` (future cov),
        ``{component}_pastcov_lag{k}`` (past cov), or ``{idx}_target_lag{-k}``
        (autoregressive target lag).  We split on the covariate marker and match
        the *exact* component, so a short name no longer absorbs a longer one's
        importance.  Substring matching is only a last-ditch fallback.
        """
        for marker in ("_futcov_lag", "_pastcov_lag"):
            if marker in name:
                comp = name.split(marker)[0]
                if comp in grouped:
                    return comp
                for col in cols_by_len:        # darts may sanitise names
                    if col in name:
                        return col
                return None
        return None  # target lag (or unrecognised) -> autoregressive bucket

    if feature_names is not None:
        for name, imp in zip(feature_names, fi):
            comp = _attribute(name)
            grouped[comp if comp is not None else "target_lags"] += float(imp)
    else:
        # Positional fallback — derive lag counts from the model itself rather
        # than trusting default args (the configured lags may differ).  Names
        # are virtually always available on modern Darts, so this is best-effort.
        model_lags = getattr(rf_model, "lags", None) or {}
        n_tgt = len(model_lags.get("target", range(lags)))
        n_cov = len(model_lags.get("future", range(fc_lags)))
        if n_tgt + n_cov * len(future_cov_cols) != len(fi):
            return {}
        grouped["target_lags"] = float(fi[:n_tgt].sum())
        offset = n_tgt
        for col in future_cov_cols:
            grouped[col] = float(fi[offset:offset + n_cov].sum())
            offset += n_cov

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
             arima_cols, ml_cols, test_residuals=None, print_summary=True,
             observed=None, errors_by_h=None):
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
    excluded = {}  # model -> reason, surfaced in the report so a good test-set
                    # RMSE that never makes it into "best"/"ensemble" is explained

    # Build both covariate sets from FULL series for final forecast
    cov_ml_full    = build_future_covariates(country, series, config, kept_cols=ml_cols)
    if list(arima_cols) != list(ml_cols):
        cov_arima_full = build_future_covariates(country, series, config, kept_cols=arima_cols)
    else:
        cov_arima_full = cov_ml_full

    def cov_for(name):
        return cov_arima_full if name == "auto_arima" else cov_ml_full

    lags = config["parameters"]["lags"]
    val_models = build_models(valid, config)

    # Defaults so the return dict is always well-formed even when no model
    # produces a forecast (e.g. a gappy series where every model returns NaN,
    # leaving `valid` empty or every iteration hitting a `continue`). Without
    # these the function raised UnboundLocalError and the country dropped out
    # of every regional median entirely.
    log_gdp = None
    annual_df = None
    # For CPI, the displayed/aggregated history is the ORIGINAL gappy actuals
    # (NaN-excluded in the regional median, matching md_*), not the
    # gap-interpolated series the models were fit on.
    history = (observed if observed is not None else series).copy()

    for name in valid:
        m = val_models[name]
        model, fc = fit_predict(m, series, horizon, cov_for(name))

        if isinstance(fc, Exception):
            excluded[name] = "fit failed on full series"
            continue

        # Only tree models can collapse onto a repeating leaf value. A flat path is
        # the design of the benchmarks (random-walk naive, Atkeson-Ohanian) and a
        # normal outcome for ARIMA/ETS converging to their long-run level, so they
        # are not checked (checking them threw out the naive fallback itself).
        if name in TREE_MODELS and _is_degenerate(fc.to_series(), lags):
            print(f"  [degenerate] {name} converged to a fixed point after {lags} steps — excluded")
            excluded[name] = "forecast collapsed to a fixed point"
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
        # CPI: history is the gappy `observed` series set before the loop.

    # Single eligibility gate shared by "best individual model" AND ensemble
    # membership: must have actually produced a forecast (survived the
    # degeneracy check on the final full-series refit), must beat naive_seasonal
    # on rolling-origin RMSE, and — for CPI — must not imply sustained deflation
    # over the full horizon. A model can win the 12-month rolling-origin RMSE
    # test and still blow up over a 21+ month extrapolation (e.g. ets in BOL
    # trending to -22%); gating both selections the same way means "best" and
    # "ensemble" never disagree, and a short-horizon RMSE win can't surface a
    # forecast nothing else would touch.
    naive_rmse = leaderboard["rmse_yoy_pp"].get("naive_seasonal", np.inf)

    # Origin-jump check: a model whose FIRST forecast step lands far from the latest
    # actual has mis-estimated the level (e.g. theta for ARG fitted through the
    # 2023-24 surge: 33.7% actual -> 59.5% next month). Measured in YoY % units;
    # tolerance = max(2pp, 5x the country's typical |monthly change| over 5 years).
    if target_lbl == "gdp_yoy":
        obs_disp = (series_raw.pct_change(4) * 100).dropna()
        disp = fcs_yoy
    else:
        obs_disp = (observed if observed is not None else series).dropna()
        disp = fcs
    last_obs = float(obs_disp.iloc[-1]) if len(obs_disp) else np.nan
    typ_chg = float(obs_disp.diff().dropna().iloc[-60:].abs().median()) if len(obs_disp) > 2 else 0.0
    jump_tol = max(2.0, 5 * typ_chg)

    ensemble_members = []
    for n in leaderboard.index:
        if n not in fcs or n in ("naive_seasonal", "ao_benchmark", "ensemble"):
            continue
        if leaderboard["rmse_yoy_pp"].get(n, np.inf) >= naive_rmse:
            continue
        if target_lbl == "cpi_yoy" and _is_sustained_deflation(fcs[n]):
            print(f"  [deflation-excl] {n} excluded — forecast implies sustained deflation")
            excluded[n] = "forecast implies sustained deflation (>2% for 3+ months)"
            continue
        first = disp.get(n)
        if first is not None and len(first) and not np.isnan(last_obs):
            jump = float(first.iloc[0]) - last_obs
            if abs(jump) > jump_tol:
                print(f"  [origin-jump-excl] {n} excluded — first forecast {jump:+.1f}pp from latest actual")
                excluded[n] = (f"forecast starts {jump:+.1f}pp from the latest actual "
                               f"(limit ±{jump_tol:.1f}pp)")
                continue
        ensemble_members.append(n)

    # leaderboard.index is already sorted ascending by RMSE, so the first
    # eligible entry is the best individual model that passed every gate.
    # If nothing beats naive, be honest about it rather than silently
    # surfacing the least-bad failure as "best".
    best_model = ensemble_members[0] if ensemble_members else "naive_seasonal"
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
        "excluded":    excluded,
        "log_gdp": log_gdp,
        "fcs":         fcs,
        "fcs_yoy":     fcs_yoy,
        "history":     history,
        "future_cov":  cov_ml_full,
        "future_cov_arima": cov_arima_full,
        "sarimax":     sarimax_diag,
        "rf_importances": rf_importances,
        "test_residuals": test_residuals or {},
        "errors_by_h": errors_by_h or {},
    }
