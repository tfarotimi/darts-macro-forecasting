import numpy as np
import pandas as pd

from darts import TimeSeries

from src.models import build_models, fit_predict

def evaluate_models(models, inputs, config):

    series = inputs["series"]
    train = inputs["train"]
    test = inputs["test"]
    future_cov_train = inputs["future_cov_train"]

    target_lbl = config["target"]["label"]

    comparison = {}


    for name, m in build_models(models, config).items():
        _, fc = fit_predict(m, train, config["parameters"]["horizon"], future_cov_train)


        if isinstance(fc, Exception):
            comparison[name] = {"rmse_yoy_pp": np.nan, "error": str(fc)[:80]}
            continue

        #test using yoy_pct for gdp

        if target_lbl == "gdp_yoy":
            anchor_train = train.iloc[-1]
            test = (np.exp(series).pct_change(4) * 100)[-config["parameters"]["test"]:]

        test_ts = TimeSeries.from_series(test)

        diff = (fc - test_ts).values()

        comparison[name] = {
            "rmse_yoy_pp": float(np.sqrt((diff ** 2).mean())),
            "mae_yoy_pp":  float(np.abs(diff).mean()),
        }

    leaderboard = (pd.DataFrame(comparison).T
                     .sort_values("rmse_yoy_pp", na_position="last"))

    return leaderboard