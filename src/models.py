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
from darts.utils.utils import ModelMode, SeasonalityMode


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


class TargetConvergence(LocalForecastingModel):
    """Convergence to the central-bank target: an AR(1) on the gap between
    inflation and the official target, with the long-run level FIXED at the target
    (ARIMA estimates its own mean from the past instead).

        gap_t = phi * gap_{t-1} + e_t,   gap = inflation - target
        forecast_h = target + phi**h * gap_T

    phi is estimated by least squares on the training window (clipped to [0, 0.999]);
    each month closes (1 - phi) of the remaining gap. Only built for countries
    with a target in `country_target` or an `implied_anchor` (forecast.forecast_series)."""

    def __init__(self, target=0.0):
        super().__init__()
        self.target = float(target)
        self.phi = None
        self.last_gap = None

    @property
    def supports_multivariate(self):
        return False

    def fit(self, series, verbose=None):
        super().fit(series, verbose=verbose)
        gap = series.values(copy=False).flatten() - self.target
        x, y = gap[:-1], gap[1:]
        denom = float(np.dot(x, x))
        self.phi = float(np.clip(np.dot(x, y) / denom, 0.0, 0.999)) if denom > 0 else 0.0
        self.last_gap = float(gap[-1])
        return self

    def predict(self, n, num_samples=1, verbose=None, show_warnings=True, random_state=None):
        super().predict(n, num_samples, verbose=verbose)
        h = np.arange(1, n + 1)
        fc = self.target + self.last_gap * self.phi ** h
        return self._build_forecast_series(fc.reshape(-1, 1))


def build_models(model_names, config):
    """Model suite. NaiveSeasonal and ao_benchmark are benchmark-only (excluded
    from the ensemble blend and from best_model selection — see ensemble.py)."""
    lags = config["parameters"]["lags"]
    # Covariate lags -(lags-1)..0: this month and the previous lags-1. In darts,
    # non-negative future-covariate lags are FUTURE months; the old range(lags)
    # (0..11) regressed this month's CPI on the next 11 months' covariates.
    fc_lags = list(range(-(lags - 1), 1))
    seed = config["parameters"]["seed"]

    seasonal_k = 4 if config["target"]["frequency"] == "Q" else 12


    registry = {
        # Random walk ("stays where it is"): K=1. The targets carry no seasonality
        # (CPI is YoY, GDP is SA growth), so a K=12/4 seasonal naive just replays
        # last year's level — it jumped e.g. JAM 7.9% -> 2.1% at the origin. On YoY
        # data this is also what the Atkeson-Ohanian benchmark amounts to.
        "naive_seasonal": NaiveSeasonal(K=1),
        # No seasonal component in ETS or theta: the targets have none (see above).
        # Left to their defaults, ETS fitted a 12-month season plus an UNDAMPED trend
        # (straight-line extrapolation over the horizon), and theta searched for a
        # "season" up to half the sample and replayed 30-87-month inflation cycles
        # forward as if they were calendar patterns (BRA: 75 months, 4.2% -> 7.9%).
        "ets":            ExponentialSmoothing(trend=ModelMode.ADDITIVE, damped=True,
                                               seasonal=SeasonalityMode.NONE),
        "auto_arima":     AutoARIMA(max_p=3, max_q=3, max_order=5),
        "theta":          Theta(season_mode=SeasonalityMode.NONE),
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
    if "target_ar" in model_names:
        # forecast_series sets _target_value (and drops target_ar where there is none)
        registry["target_ar"] = TargetConvergence(target=config.get("_target_value", 0.0))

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