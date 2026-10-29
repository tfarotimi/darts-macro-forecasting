import warnings
import pandas as pd
import numpy as np
from statsmodels.tsa.arima.model import ARIMA as SMARIMA
from statsmodels.stats.diagnostic import het_arch

from src.data import build_future_covariates, reconstruct_levels, scenario_shocks
from src.models import build_models, fit_predict


TREE_MODELS = ("random_forest",)   # models the leaf-exhaustion check applies to
BENCHMARKS = ("naive_seasonal", "ao_benchmark")   # scored, never ensemble members


def entry_rule(config):
    """(min_skill, max_gap_to_best) from config `ensemble`; defaults reproduce the
    old rule (any model with a lower RMSE than naive, however marginally)."""
    e = config.get("ensemble") or {}
    return float(e.get("min_skill", 0.0)), float(e.get("max_gap_to_best", np.inf))


def rule_members(rmse, config):
    """Models that may join the ensemble on backtest RMSE alone, best first, and
    {model: reason} for the candidates the rule turns away.

    A model joins when it is at least `min_skill` more accurate than the naive
    benchmark (RMSE <= (1 - min_skill) x naive) AND within `max_gap_to_best` of
    the best model (RMSE <= (1 + max_gap) x best). Equal weights otherwise: with
    5 backtest windows, estimated weights are too noisy to beat a simple average,
    but a near-naive member must not dilute a clearly better one (CPI CHL
    2026-10-26: AutoARIMA alone 2.28pp, averaged with a near-naive target_ar 3.09pp).
    Shared by the backtest ensemble row (evaluation.py) and production (ensemble)."""
    naive = rmse.get("naive_seasonal", np.nan)
    cand = {n: v for n, v in rmse.items()
            if n not in BENCHMARKS and n != "ensemble" and v is not None and np.isfinite(v)}
    if not cand or naive is None or not np.isfinite(naive):
        return [], {}
    min_skill, max_gap = entry_rule(config)
    best = min(cand.values())
    keep, why = [], {}
    for n in sorted(cand, key=cand.get):
        skill = 1 - cand[n] / naive
        if not cand[n] < naive * (1 - min_skill):
            if skill > 0:      # beat naive but not by enough; losers need no note
                why[n] = (f"only {skill:.0%} more accurate than no-change in the backtest "
                          f"(needs {min_skill:.0%})")
        elif cand[n] > best * (1 + max_gap):
            why[n] = (f"backtest error {cand[n] / best - 1:.0%} above the best model's "
                      f"(limit {max_gap:.0%})")
        else:
            keep.append(n)
    return keep, why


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


def select_exog(train_series, future_cov, alpha=0.10, verbose=True):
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

    if verbose:
        for c in dropped:
            print(f"  [pval] dropping {c} (p={pvals[c]:.3f})")
        if dropped:
            print(f"  [pval] remainder: {kept or '(none)'}")

    return kept if kept else all_cols  # never drop everything


def origin_covariates(name, train, config):
    """(cov_ml, cov_arima) as they would have been built at the end of `train`:
    VIF pruning, the AutoARIMA significance screen, z-scoring and the ARIMA(1,d,0)
    projection all use data up to the origin only. The backtest scores what a
    forecaster could have produced then; until 2026-10-27 it fed the models the
    covariates' ACTUAL future values (oil, FX ... over the test window), which
    flattered every covariate model against the naive benchmark."""
    cov_ml = build_future_covariates(name, train, config, verbose=False)
    arima_cols = select_exog(train, cov_ml, verbose=False)
    if list(arima_cols) != list(cov_ml.components):
        cov_arima = build_future_covariates(name, train, config, kept_cols=arima_cols, verbose=False)
    else:
        cov_arima = cov_ml
    return cov_ml, cov_arima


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
    # Exclude meta-rows: "ensemble" is derived from the others, not a fittable model
    valid = [n for n in leaderboard.dropna(subset=["rmse_yoy_pp"]).index.tolist()
             if n != "ensemble"]

    fcs = {}
    fcs_yoy = {}  # GDP only: YoY-reconstructed forecasts per model
    annual = {}
    yoy_df = {}
    sarimax_diag = None
    rf_importances = {}
    fitted = {}    # name -> model fitted on the full series (scenario re-predictions)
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
    # History = observed actuals in the units the report and the regional median
    # use. CPI: the ORIGINAL gappy series (NaN-excluded in the regional median),
    # not the gap-interpolated one the models were fit on. GDP: observed YoY. Until
    # 2026-10-27 the GDP model loop overwrote this with the last model's actuals +
    # forecast path, which then leaked into the regional median.
    if target_lbl == "gdp_yoy":
        history = (series_raw.pct_change(4) * 100).dropna()
    else:
        history = (observed if observed is not None else series).copy()

    for name in valid:
        m = val_models[name]
        model, fc = fit_predict(m, series, horizon, cov_for(name))

        if isinstance(fc, Exception):
            print(f"  [fit-failed] {name}: {type(fc).__name__}: {fc}")
            excluded[name] = f"fit failed on full series ({type(fc).__name__})"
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
        fitted[name] = model

        if target_lbl == 'gdp_yoy':

            log_gdp = np.log(series_raw)

            anchor_full = float(log_gdp.iloc[-1])

            fc = fcs[name]

            full = reconstruct_levels(anchor_full, fc, log_gdp)
            yoy = full.pct_change(4) * 100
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
    # Ensemble entry rule on backtest RMSE (rule_members): min skill vs naive and
    # max gap to the best model. Then the forecast-based sanity checks below.
    rule_ok, rule_why = rule_members(leaderboard["rmse_yoy_pp"].to_dict(), config)
    excluded.update({n: w for n, w in rule_why.items() if n in fcs})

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

    def sane(n):
        """Forecast-based checks every published model must pass."""
        if target_lbl == "cpi_yoy" and _is_sustained_deflation(fcs[n]):
            print(f"  [deflation-excl] {n} excluded — forecast implies sustained deflation")
            excluded[n] = "forecast implies sustained deflation (>2% for 3+ months)"
            return False
        first = disp.get(n)
        if first is not None and len(first) and not np.isnan(last_obs):
            jump = float(first.iloc[0]) - last_obs
            if abs(jump) > jump_tol:
                print(f"  [origin-jump-excl] {n} excluded — first forecast {jump:+.1f}pp from latest actual")
                excluded[n] = (f"forecast starts {jump:+.1f}pp from the latest actual "
                               f"(limit ±{jump_tol:.1f}pp)")
                return False
        return True

    ensemble_members = [n for n in rule_ok if n in fcs and sane(n)]

    # Near-tie fallback (config ensemble.near_tie): when no model beats no-change, the
    # closest model within that margin of it is published instead of a flat line. The
    # backtest can't tell them apart (in 2026-10 five of the six no-change countries had
    # a model at 1.00-1.01x its error), and a flat line is not a usable forecast. It is
    # always rated low reliability (report._country_trust, results["near_tie"]).
    near_tie = False
    tol = float((config.get("ensemble") or {}).get("near_tie", 0.0))
    naive_rmse = leaderboard["rmse_yoy_pp"].get("naive_seasonal", np.nan)
    if not ensemble_members and tol > 0 and np.isfinite(naive_rmse):
        rmse = leaderboard["rmse_yoy_pp"].dropna()
        close = [n for n in rmse.sort_values().index
                 if n in fcs and n not in BENCHMARKS and n != "ensemble" and rmse[n] <= naive_rmse * (1 + tol)]
        pick = next((n for n in close if sane(n)), None)
        if pick:
            ensemble_members, near_tie = [pick], True
            print(f"  [near-tie] no model beats no-change; publishing {pick} "
                  f"({rmse[pick] / naive_rmse:.2f}x its backtest error)")

    # Members are sorted ascending by RMSE, so the first is the best individual model
    # that passed every gate. If nothing beats naive (and no near tie), be honest about
    # it rather than silently surfacing the least-bad failure as "best".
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

    # Scenarios (CPI): the headline path again with shocked covariates. The members
    # are already fitted on the full series and the shock only moves the covariates
    # over the horizon, so each member just predicts again; members without
    # covariates, and countries whose headline is no-change, keep the baseline path.
    scenarios, shocks_used = {}, {}
    if target_lbl == "cpi_yoy" and ensemble_members:
        for key, spec in (config.get("scenarios") or {}).items():
            shocks = scenario_shocks(country, series, config, spec)
            hit_ml = {c: v for c, v in shocks.items() if c in list(ml_cols)}
            hit_arima = {c: v for c, v in shocks.items() if c in list(arima_cols)}
            shocks_used[key] = {**hit_ml, **hit_arima}
            cov_s = {"ml": build_future_covariates(country, series, config, kept_cols=ml_cols,
                                                   verbose=False, shocks=hit_ml) if hit_ml else None,
                     "arima": build_future_covariates(country, series, config, kept_cols=arima_cols,
                                                      verbose=False, shocks=hit_arima) if hit_arima else None}
            paths = []
            for n in ensemble_members:
                cov = cov_s["arima" if n == "auto_arima" else "ml"]
                if cov is None or not fitted[n].supports_future_covariates:
                    paths.append(fcs[n])
                    continue
                try:
                    paths.append(fitted[n].predict(horizon, future_covariates=cov).to_series())
                except Exception as e:
                    print(f"  [scenario {key}] {n} re-predict failed ({e}); baseline path kept")
                    paths.append(fcs[n])
            scenarios[key] = pd.concat(paths, axis=1).mean(axis=1)

    return {
        "country":     country,
        "yoy": yoy_df,
        "leaderboard": leaderboard,
        "annual":annual_df,
        "best_model":  best_model,
        "ensemble_members": ensemble_members,
        "near_tie":    near_tie,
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
        "scenarios":   scenarios,
        "scenario_shocks": shocks_used,
    }
