"""
Global model (config `global_model`, CPI): one LightGBM trained across all countries,
blended into each country's published forecast.

Why: the per-country models learn from one short, noisy sample each. A model fitted on
every country at once borrows strength across them. In the 2026-10-29 experiment
(scripts/experiment_global_model.py; real-time check, ensemble members chosen from
earlier windows only) the median country went from 0% to +21% more accurate than
no-change with a 50/50 blend, and every region improved (Caribbean -9% -> +18%).

Model (settings fixed before the experiment, not tuned on it):
  - darts LightGBMModel, direct multi-horizon (output_chunk_length = H), 12 target
    lags, covariate lags -11..0 (as the production regressions)
  - each country's series scaled by its own mean/SD up to the origin, so a 3% and a
    12% inflation country share dynamics, not levels
  - trained on every country except global_model.exclude (high/hyperinflation: their
    episodes would dominate the pooled fit even after scaling)
  - one fixed covariate set for all countries (global_model.covariates), built ex-ante
    by data.build_future_covariates at each origin; a column a country lacks (no
    exchange rate) is zero, its z-scored mean

Where it is used (apply_global): countries whose headline is an ensemble get
    published = weight x global + (1 - weight) x ensemble
and their backtest (errors, RMSE, skill, DM) is recomputed for that blend, so the
reliability ratings describe what is published. Countries on the near-tie model or
no-change, and the excluded ones, keep their forecast: the global model was worse
than no-change for all six no-change countries in the experiment.
"""
import logging
import warnings

import numpy as np
import pandas as pd

from src.data import build_future_covariates, load_country_exog, load_global_exog
from src.evaluation import _paired, scored_mask
from src.metrics import diebold_mariano, skill_score, theil_u2

LAGS = 12
FC_LAGS = list(range(-(LAGS - 1), 1))
MIN_COV_OBS = 24      # a covariate with fewer observations in the window is zero-filled
MIN_EXTRA = 24        # a training series needs LAGS + H + this many observations

DEFAULT_COVARIATES = ["POILBREUSDM", "PFOODINDEXM", "DXY", "FEDFUNDS", "VIX", "er_yoy"]


def settings(config):
    g = config.get("global_model") or {}
    return {"enabled": bool(g.get("enabled", False)) and config["target"]["label"] == "cpi_yoy",
            "weight": float(g.get("weight", 0.5)),
            "exclude": set(g.get("exclude") or []),
            "covariates": list(g.get("covariates") or DEFAULT_COVARIATES)}


class GlobalModel:
    """Fits the pooled model at an origin (cached per origin and horizon) and returns
    forecasts in each country's YoY % units. `series` = {country: model-space series},
    the same series each country's own models were fitted on (results[c]["bt"])."""

    def __init__(self, series, config):
        self.config = config
        self.s = settings(config)
        self.series = series
        self.train_set = [c for c in series if c not in self.s["exclude"]]
        self._cov, self._fits = {}, {}

    def _covariates(self, c, train, H):
        from darts import TimeSeries
        key = (c, train.index[-1], H)
        if key not in self._cov:
            cfg = {**self.config, "parameters": {**self.config["parameters"], "horizon": H}}
            cols = self.s["covariates"]
            exog = pd.concat([load_global_exog(self.config), load_country_exog(c, self.config)], axis=1)
            win = exog.loc[train.index[0]:train.index[-1]]
            have = [k for k in cols if k in win.columns and win[k].notna().sum() >= MIN_COV_OBS]
            cov = build_future_covariates(c, train, cfg, kept_cols=have, verbose=False).to_dataframe()
            for k in cols:
                if k not in cov.columns:
                    cov[k] = 0.0
            self._cov[key] = TimeSeries.from_dataframe(cov[cols], freq="MS")
        return self._cov[key]

    def _prep(self, c, T, H):
        """(scaled series, covariates, mean, sd) for country c on data up to T."""
        from darts import TimeSeries
        tr = self.series[c].loc[:T]
        cov = self._covariates(c, tr, H)
        tr = tr.loc[cov.start_time():]
        mu, sd = float(tr.mean()), float(tr.std()) or 1.0
        return TimeSeries.from_series((tr - mu) / sd, freq="MS"), cov, mu, sd

    def _model(self, T, H):
        """The pooled model fitted on every training country's data up to T."""
        from darts.models import LightGBMModel
        if (T, H) not in self._fits:
            fit_s, fit_c = [], []
            for c in self.train_set:
                if self.series[c].index[0] > T:
                    continue
                ts, cov, _, _ = self._prep(c, T, H)
                if len(ts) >= LAGS + H + MIN_EXTRA:
                    fit_s.append(ts)
                    fit_c.append(cov)
            m = LightGBMModel(lags=LAGS, lags_future_covariates=FC_LAGS, output_chunk_length=H,
                              multi_models=True, n_estimators=300, learning_rate=0.03, num_leaves=15,
                              min_child_samples=20, subsample=0.8, subsample_freq=1, colsample_bytree=0.8,
                              random_state=self.config["parameters"]["seed"], verbose=-1,
                              use_static_covariates=False)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                logging.getLogger("darts").setLevel(logging.ERROR)
                m.fit(fit_s, future_covariates=fit_c)
            print(f"  [global] origin {T:%Y-%m}, H={H}: trained on {len(fit_s)} countries")
            self._fits[(T, H)] = m
        return self._fits[(T, H)]

    def forecast(self, c, T, H):
        """Country c's forecast for the H periods after T (its data up to T), YoY %."""
        ts, cov, mu, sd = self._prep(c, T, H)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            fc = self._model(T, H).predict(H, series=ts, future_covariates=cov)
        return pd.Series(fc.values().ravel() * sd + mu, index=fc.time_index)


# --------------------------------------------------------------- production stage

def eligible(r, s):
    """Countries whose published forecast gets the blend."""
    return (r is not None and r.get("bt") and "ensemble" in (r.get("fcs") or {})
            and not r.get("near_tie") and r["bt"]["name"] not in s["exclude"])


def _rescore(r, config):
    """Leaderboard rows (rmse, mae, skill, DM, Theil) for the blended 'ensemble' and
    'global', from by_origin errors, as evaluation.evaluate_models computes them."""
    by_origin = r["backtest_errors"]
    origins = sorted(by_origin["ensemble"])
    H = r["bt"]["config"]["parameters"]["horizon"]
    lb = r["leaderboard"]
    for name in ("ensemble", "global"):
        per = by_origin.get(name) or {}
        os_ = [o for o in origins if o in per]
        if not os_:
            continue
        every = np.concatenate([per[o][1] for o in os_])
        scored = np.concatenate([per[o][1][scored_mask(per[o][0], config)] for o in os_])
        row = {"rmse_yoy_pp": float(np.sqrt(np.mean(scored ** 2))) if len(scored) else np.nan,
               "mae_yoy_pp": float(np.abs(scored).mean()) if len(scored) else np.nan,
               "rmse_all_pp": float(np.sqrt(np.mean(every ** 2))), "n_origins": len(os_),
               "n_scored": len(scored), "theil_u2": np.nan, "skill_score": np.nan, "dm_pvalue": np.nan}
        e, ne = _paired(by_origin, name, "naive_seasonal", origins, config)
        if len(e):
            row["theil_u2"], row["skill_score"] = theil_u2(e, ne), skill_score(e, ne)
            _, row["dm_pvalue"] = diebold_mariano(e, ne, h=H)
        for k, v in row.items():
            lb.loc[name, k] = v
    r["leaderboard"] = lb.sort_values("rmse_yoy_pp", na_position="last")
    # Per-horizon error matrices (CI bands) and pooled residuals follow the blend too.
    for name in ("ensemble", "global"):
        per = by_origin.get(name) or {}
        arrs = [np.asarray(per[o][1], float) for o in origins if o in per]
        if arrs:
            M = np.full((len(arrs), max(len(a) for a in arrs)), np.nan)
            for i, a in enumerate(arrs):
                M[i, :len(a)] = a
            r.setdefault("errors_by_h", {})[name] = M
            r.setdefault("test_residuals", {})[name] = np.concatenate(arrs)


def apply_global(results, config):
    """Blend the global model into every eligible country's published forecast and
    backtest. Returns the GlobalModel (its fits are reused by the regional benchmark),
    or None when switched off."""
    s = settings(config)
    if not s["enabled"]:
        return None
    series = {c: r["bt"]["series"] for c, r in results.items() if r is not None and r.get("bt")}
    gm = GlobalModel(series, config)
    w = s["weight"]
    print(f"\n ===== Global model (weight {w:.0%}, trained without {', '.join(sorted(s['exclude']))}) =====")
    for c, r in results.items():
        if not eligible(r, s):
            continue
        ser, by_origin = r["bt"]["series"], r.get("backtest_errors") or {}
        # Backtest: the global model at each of the ensemble's own origins.
        g_orig = {}
        for o, (dates, e_ens) in (by_origin.get("ensemble") or {}).items():
            T = ser.index[o - 1]
            try:
                fc = gm.forecast(c, T, len(dates)).reindex(dates)
            except Exception as ex:
                print(f"  [global] {c} backtest at {T:%Y-%m} failed: {type(ex).__name__}: {ex}")
                continue
            err = fc.to_numpy() - ser.reindex(dates).to_numpy()
            if np.isfinite(err).all():
                g_orig[o] = (dates, err)
        if not g_orig:
            print(f"  [global] {c}: no usable backtest window, blend skipped")
            continue
        by_origin["ensemble_countries"] = by_origin["ensemble"]
        by_origin["global"] = g_orig
        by_origin["ensemble"] = {o: (d, w * g_orig[o][1] + (1 - w) * e)
                                 for o, (d, e) in by_origin["ensemble_countries"].items() if o in g_orig}
        # Production: the global model from the country's latest data.
        own = r["fcs"]["ensemble"]
        g_fc = gm.forecast(c, ser.index[-1], len(own)).reindex(own.index)
        if g_fc.isna().any():
            print(f"  [global] {c}: production forecast incomplete, blend skipped")
            by_origin["ensemble"] = by_origin.pop("ensemble_countries")
            by_origin.pop("global", None)
            continue
        r["fcs"]["ensemble_countries"] = own
        r["fcs"]["global"] = g_fc
        r["fcs"]["ensemble"] = w * g_fc + (1 - w) * own
        r["global_blend"] = w
        _rescore(r, config)
    return gm
