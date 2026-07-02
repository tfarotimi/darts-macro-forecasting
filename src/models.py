import numpy as np
import pandas as pd
import yaml

from pathlib import Path
from darts import TimeSeries
from darts.models import (
    NaiveSeasonal, ExponentialSmoothing, AutoARIMA,
    LinearRegressionModel, RandomForestModel, Theta
)
from darts.models.forecasting.forecasting_model import LocalForecastingModel
from darts.utils.utils import SeasonalityMode


class AtkesonOhanian(LocalForecastingModel):
    """Atkeson & Ohanian (2001) naive benchmark: forecast = average of the
    trailing `k` periods, held flat across the whole horizon. Parameter-free,
    no covariates — the classic baseline forecasters are judged against."""

    def __init__(self, k=4):
        super().__init__()
        self.k = k
        self.mean_val = None

    @property
    def supports_multivariate(self):
        return True

    def fit(self, series, verbose=None):
        super().fit(series, verbose=verbose)
        self.mean_val = np.mean(series[-self.k:].values(copy=False), axis=0)
        return self

    def predict(self, n, num_samples=1, verbose=None, show_warnings=True, random_state=None):
        super().predict(n, num_samples, verbose=verbose)
        forecast = np.tile(self.mean_val, (n, 1))
        return self._build_forecast_series(forecast)


def build_models(model_names, config):
    """Model suite. NaiveSeasonal and ao_benchmark are benchmark-only (excluded
    from the ensemble blend and from best_model selection — see ensemble.py)."""
    lags = config["parameters"]["lags"]
    fc_lags = list(range(lags))
    seed = config["parameters"]["seed"]

    seasonal_k = 4 if config["target"]["frequency"] == "Q" else 12


    registry = {
        "naive_seasonal": NaiveSeasonal(K=seasonal_k),
        "ets":            ExponentialSmoothing(),
        "auto_arima":     AutoARIMA(max_p=3, max_q=3, max_order=5),
        "theta":          Theta(season_mode=SeasonalityMode.ADDITIVE),
        "ao_benchmark":   AtkesonOhanian(k=seasonal_k),
        "linreg":         LinearRegressionModel(
                              lags=lags,
                              lags_future_covariates=fc_lags,
                          ),
        "random_forest":  RandomForestModel(
                              lags=lags,
                              lags_future_covariates=fc_lags,
                              n_estimators=400, max_depth=6,
                              random_state=seed,
                          ),
    }

    return {name: registry[name] for name in model_names}

def fit_predict(model, train_series, horizon, future_cov=None, debug=False):
    """
    Fit model and predict horizon steps.
    Passes future_cov only to models that support it.
    """
    freq = train_series.index.freq

    try:
        ts = TimeSeries.from_series(train_series, freq=freq)
        if future_cov is not None and model.supports_future_covariates:
            model.fit(ts, future_covariates=future_cov)
            fc = model.predict(horizon, future_covariates=future_cov)
        else:
            model.fit(ts)
            fc = model.predict(horizon)
        return model, fc
    except Exception as e:
        if debug:
            raise
        return model, e