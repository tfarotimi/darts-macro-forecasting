import numpy as np
import pandas as pd

from darts import TimeSeries

from src.models import build_models, fit_predict
from src.metrics import theil_u2, skill_score, diebold_mariano
from src.output import reconstruct_levels

def evaluate_models(models, inputs, config):

    series = inputs["series"]
    train = inputs["train"]
    test = inputs["test"]
    cov_arima = inputs["future_cov_arima"]
    cov_ml    = inputs["future_cov_ml"]
    series_raw = inputs["series_raw"]

    def cov_for(name):
        return cov_arima if name == "auto_arima" else cov_ml

    raw_yoy = series_raw.pct_change(4).dropna() * 100
    raw_yoy_test = raw_yoy[raw_yoy.index.isin(test.index)]

    target_lbl = config["target"]["label"]

    comparison = {}
    errors = {}  # per-model residual arrays for DM / Theil U2

    for name, m in build_models(models, config).items():
        _, fc = fit_predict(m, train, config["parameters"]["horizon"], cov_for(name))

        if isinstance(fc, Exception):
            comparison[name] = {"rmse_yoy_pp": np.nan, "error": str(fc)[:80]}
            continue

        if target_lbl == 'gdp_yoy':
            log_gdp = np.log(series_raw)
            log_gdp_train = log_gdp[log_gdp.index.isin(train.index)]
            anchor_train = float(log_gdp_train.iloc[-1])
            lvls = reconstruct_levels(anchor_train, fc.to_series(), log_gdp_train)
            yoy = lvls.pct_change(4) * 100
            yoy_fc = yoy[yoy.index.isin(test.index)]
            fc_vals = yoy_fc.values
            test_vals = raw_yoy_test.values
        else:
            test_ts = test if isinstance(test, TimeSeries) else TimeSeries.from_series(test)
            fc_vals = fc.slice_intersect(test_ts).values().flatten()
            test_vals = test_ts.slice_intersect(fc).values().flatten()

        diff = fc_vals - test_vals
        errors[name] = diff

        comparison[name] = {
            "rmse_yoy_pp": float(np.sqrt((diff ** 2).mean())),
            "mae_yoy_pp":  float(np.abs(diff).mean()),
        }

    # Build test-set ensemble using same "beats naive" rule as production
    naive_err = errors.get("naive_seasonal")
    naive_rmse = comparison.get("naive_seasonal", {}).get("rmse_yoy_pp", np.inf)
    ens_members = [
        n for n, row in comparison.items()
        if n != "naive_seasonal"
        and n in errors
        and row.get("rmse_yoy_pp", np.inf) < naive_rmse
    ]
    if ens_members:
        ens_err = np.mean([errors[n] for n in ens_members], axis=0)
        comparison["ensemble"] = {
            "rmse_yoy_pp": float(np.sqrt((ens_err ** 2).mean())),
            "mae_yoy_pp":  float(np.abs(ens_err).mean()),
        }
        errors["ensemble"] = ens_err

    # Post-hoc skill metrics relative to naive_seasonal baseline
    for name, row in comparison.items():
        if naive_err is None or name == "naive_seasonal" or name not in errors:
            row["theil_u2"] = np.nan
            row["skill_score"] = np.nan
            row["dm_pvalue"] = np.nan
            continue
        e = errors[name]
        row["theil_u2"] = theil_u2(e, naive_err)
        row["skill_score"] = skill_score(e, naive_err)
        _, p = diebold_mariano(e, naive_err)
        row["dm_pvalue"] = p

    leaderboard = (pd.DataFrame(comparison).T
                     .sort_values("rmse_yoy_pp", na_position="last"))

    return leaderboard, errors
