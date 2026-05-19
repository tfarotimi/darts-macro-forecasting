import numpy as np
import pandas as pd

from darts import TimeSeries

from src.models import build_models, fit_predict
from src.output import reconstruct_levels

def evaluate_models(models, inputs, config):

    series = inputs["series"]
    train = inputs["train"]
    test = inputs["test"]
    future_cov_train = inputs["future_cov_train"]
    series_raw = inputs["series_raw"]

    raw_yoy = series_raw.pct_change(4).dropna() * 100
    raw_yoy_test = raw_yoy[raw_yoy.index.isin(test.index)]
    print("raw_yoy_test", raw_yoy_test)

    target_lbl = config["target"]["label"]

    comparison = {}



    for name, m in build_models(models, config).items():
        _, fc = fit_predict(m, train, config["parameters"]["horizon"], future_cov_train)


        if isinstance(fc, Exception):
            comparison[name] = {"rmse_yoy_pp": np.nan, "error": str(fc)[:80]}
            continue

        #test using yoy_pct for gdp
        if target_lbl == 'gdp_yoy':

            log_gdp = np.log(series_raw)
            log_gdp_train = log_gdp[log_gdp.index.isin(train.index)]

            anchor_train = float(log_gdp_train.iloc[-1])
            print(f"--- {name} ---")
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

        comparison[name] = {
            "rmse_yoy_pp": float(np.sqrt((diff ** 2).mean())),
            "mae_yoy_pp":  float(np.abs(diff).mean()),
        }

    leaderboard = (pd.DataFrame(comparison).T
                     .sort_values("rmse_yoy_pp", na_position="last"))

    return leaderboard