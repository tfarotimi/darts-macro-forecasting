import warnings
import pandas as pd
import numpy as np
import yaml

from pathlib import Path
from darts import TimeSeries
from darts.models import (
    NaiveSeasonal, ExponentialSmoothing, AutoARIMA,
    LinearRegressionModel, RandomForestModel,
)
from statsmodels.stats.outliers_influence import variance_inflation_factor
from statsmodels.tsa.arima.model import ARIMA as SMARIMA
from statsmodels.tsa.stattools import adfuller




def load_config(path):
    with open(path, "r") as f:
              return yaml.safe_load(f)


def fetch_weo_forecasts(countries, indicator="PCPIPCH"):
    """Pull IMF WEO forecasts via the public DataMapper API.  `indicator` is the
    WEO code matching the target: PCPIPCH (CPI inflation, annual avg %) or
    NGDP_RPCH (real GDP growth, %).  Returns {iso3: {year: pct}} for years 2024+.
    Empty dict on failure."""
    import requests
    try:
        r = requests.get(
            f"https://www.imf.org/external/datamapper/api/v1/{indicator}",
            timeout=20,
        )
        r.raise_for_status()
        vals = r.json()["values"][indicator]
        return {
            c: {int(yr): float(v) for yr, v in vals[c].items() if int(yr) >= 2024}
            for c in countries if c in vals
        }
    except Exception as e:
        print(f"[WEO] fetch failed: {e}")
        return {}



def load_country(country:str, config:dict):
    """Load a single series."""

    target_data_path = config["paths"]["data"]
    sheet = config["paths"]["sheet"]
    date = config["paths"]["date_col"]

    truncate_from = config["truncate_from"]

    target_lbl = config["target"]["label"]
    freq = config["target"]["frequency"]

    df = (pd.read_excel(target_data_path, sheet_name=sheet, parse_dates=[date])
            .set_index(date).sort_index())

    # The data file uses a few non-ISO column names (e.g. HON, BHM); map the
    # config's ISO code to the actual column when an alias is defined.
    col = (config.get("country_aliases") or {}).get(country, country)
    s = df[col].dropna()

    cutoff = truncate_from.get(country)

    if cutoff:
        s = s[s.index >= cutoff]

    # Monthly targets anchor to month-START so they line up with the covariate
    # grid (_prepare_sheet resamples exog with "MS"); quarterly/other pass through
    # unchanged ("QE" already matches the covariate's quarter-end anchor).
    resample_freq = "MS" if freq == "M" else freq
    s = s.resample(resample_freq).mean()
    s.name = target_lbl
    return s

def apply_transform(series, transform, freq):
    if transform == 'log':
        return np.log(series)

    elif transform == "yoy_pct":
        periods = 12 if freq == 'M' else 4
        return series.pct_change(periods).dropna() * 100

    elif transform == "none":
        return series

    raise ValueError(f"Unknown transform: {transform}")


def reconstruct_levels(anchor_log, fc_series, history_log):
    """Cumsum forecast log-diffs onto the anchor, exp, splice with history."""
    fc_log_levels = anchor_log + fc_series.cumsum()
    full_log = pd.concat([history_log, fc_log_levels])
    return np.exp(full_log)




def _prepare_sheet(df, source_freq, target_freq, date_col):
    """Set date index, normalize to period-start, resample to target_freq."""

    if df is None:
        return None


    df = df.set_index(date_col).sort_index()

    how = "start" if target_freq == "M" else "end"
    df.index = pd.PeriodIndex(df.index, freq = source_freq).to_timestamp(how=how).normalize()

    if source_freq != target_freq:

        if target_freq == 'M':
            if source_freq == 'D':
                df = df.resample("MS").mean()
            else:
                df = df.resample("MS").ffill()
        else:
            df = df.resample("QE").mean()

    return df

#def fetch exog_data
#return

#def prune_exog
#return


def load_global_exog(config: dict):
    """Load global exogenous covariates, normalise to month-end index."""
    exog_path = config["exog"]["exog_data_path"]
    date = config["exog"]["date_col"]
    target_freq = config["target"]["frequency"]


    all_freqs = pd.read_excel(exog_path, sheet_name = None, parse_dates = [date])
    m_df = all_freqs.get("global_M")
    q_df = all_freqs.get("global_Q")
    d_df = all_freqs.get("global_D")

    m_df = _prepare_sheet(m_df, "M", target_freq=target_freq, date_col=date)
    q_df = _prepare_sheet(q_df, "Q", target_freq=target_freq, date_col=date)
    d_df = _prepare_sheet(d_df, "D", target_freq=target_freq, date_col=date)


    dfs = [df for df in [m_df, q_df, d_df] if df is not None]

    if not dfs:
        return None

    return pd.concat(dfs, axis = 1)

def load_country_exog(country, config, path=None):
    """Load country-specific exogenous covariates, normalise to month-end index.
    `path` overrides exog.exog_data_path — e.g. the Phillips-curve notebooks read
    the gap sheets from data/phillips_curve_inputs.xlsx, which the forecasting
    pipeline deliberately does not load."""
    exog_path = path or config["exog"]["exog_data_path"]
    date = config["exog"]["date_col"]
    target_freq = config["target"]["frequency"]

    allfreqs  = pd.read_excel(exog_path, sheet_name=None, parse_dates=[date])

    m_df = allfreqs.get(f"{country}_M")
    q_df = allfreqs.get(f"{country}_Q")
    d_df = allfreqs.get(f"{country}_D")


    m_df = _prepare_sheet(m_df, "M", target_freq=target_freq, date_col=date)
    q_df = _prepare_sheet(q_df, "Q", target_freq=target_freq,
                            date_col=date)

    d_df = _prepare_sheet(d_df, "D", target_freq=target_freq,
                            date_col=date)

    dfs = [df for df in [m_df, q_df, d_df] if df is not None]

    if not dfs:
        return None

    return pd.concat(dfs, axis=1)

def prune_vif(df, threshold = 5.0):
    """Iteratively drop the highest-VIF column until all VIF < threshold."""
    cols = list(df.dropna().columns)
    while True:
        clean = df[cols].dropna()
        if len(cols) <= 1:
            break
        # VIF needs an intercept in the design matrix: without one statsmodels
        # computes an uncentered R^2, so any regressor with a non-zero mean
        # (expectations, FEDFUNDS, VIX levels) looks collinear and was dropped.
        X = np.column_stack([np.ones(len(clean)), clean.values])
        vifs = [variance_inflation_factor(X, i + 1) for i in range(len(cols))]
        max_vif = max(vifs)
        if max_vif < threshold:
            break
        drop = cols[vifs.index(max_vif)]
        print(f"    [VIF] dropping {drop} (VIF={max_vif:.1f})")
        cols.remove(drop)
    print(f"    [VIF] remainder: {cols}")
    return df[cols]



def _is_regime_dummy(name, series):
    """Regime dummies are named regime_* and have values in {0, 1}."""
    if not str(name).startswith("regime_"):
        return False
    vals = pd.Series(series).dropna().unique()
    return set(vals.tolist()).issubset({0, 1, 0.0, 1.0})


def build_regime_dummies(country, dates, config):
    """Generate step-function regime dummy columns based on the config."""
    regimes = (config.get("regimes") or {}).get(country, [])
    if not regimes:
        return pd.DataFrame(index=dates)
    df = pd.DataFrame(index=dates)
    for r in regimes:
        start = pd.Timestamp(r["start"])
        df[f"regime_{r['name']}"] = (df.index >= start).astype(int)
    return df


def project_covariate(obs_series, freq, horizon):
    """
    Forecast a single exog variable HORIZON months forward via AutoARIMA.
    Falls back to flat extrapolation if the series is too short, and to
    a step-function extension (last value carries forward) for regime dummies.
    """
    s = obs_series.dropna()

    # Regime dummies are deterministic step functions — no ARIMA needed.
    if _is_regime_dummy(s.name, s):
        idx = pd.date_range(
            s.index[-1] + pd.DateOffset(months=1),
            periods=horizon, freq=freq,
        )
        return pd.Series(s.iloc[-1], index=idx, name=s.name)

    if len(s) < 24:
        idx = pd.date_range(
            s.index[-1] + pd.DateOffset(months=1),
            periods=horizon, freq=freq,
        )
        return pd.Series(s.iloc[-1], index=idx, name=s.name)

    # ARIMA(1,d,0) — ADF test selects d∈{0,1} per covariate.
    # Stationary series (VIX, yield curve, policy rates) get d=0 so the
    # projection mean-reverts; non-stationary series (oil, food, FX) get d=1.
    # p=1, q=0 fixed — no grid search, model selection stays on the target.
    inferred = pd.infer_freq(s.index) or ("MS" if freq == "M" else freq)
    offset = pd.DateOffset(months=1) if freq == "M" else pd.DateOffset(months=3)
    idx = pd.date_range(s.index[-1] + offset, periods=horizon, freq=inferred)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            adf_p = adfuller(s.values, maxlag=2, autolag=None)[1]
            d = 0 if adf_p < 0.05 else 1
            fc_vals = SMARIMA(s.values, order=(1, d, 0)).fit(disp=False).forecast(horizon)
        return pd.Series(fc_vals, index=idx, name=s.name)
    except Exception:
        return pd.Series(s.iloc[-1], index=idx, name=s.name)

def build_future_covariates(country, series, config, kept_cols = None):
    """
    Build a multivariate future-covariate TimeSeries.

    1. Trim exog to the inflation series time range
    2. Project each covariate forward via AutoARIMA
    3. Z-score normalise on the observed window only
    4. Return a darts TimeSeries spanning [series_start, series_end + horizon]
    """


    LAGS = config["parameters"]["lags"]
    g_exog_raw = load_global_exog(config)
    c_exog_raw = load_country_exog(country, config)

    # Combine global and country-specific exogenous variables
    exog_raw = pd.concat([g_exog_raw, c_exog_raw], axis=1)

    series_start = series.index[0]
    series_end   = series.index[-1]
    exog_obs = exog_raw.loc[series_start:series_end].copy()

    # Some sources (e.g. yfinance on thinly-traded pegged currencies) have
    # missing months, producing an irregular index that Darts rejects.
    # Reindex to a strict monthly grid and forward-fill interior gaps so the
    # covariate frame stays aligned with the target series.
    freq = config["target"]["frequency"]
    if freq == "M":
        full_idx = pd.date_range(series_start, series_end, freq="MS")
        exog_obs = exog_obs.reindex(full_idx).ffill()

    # Append regime dummies (step functions) if configured for this country.
    # They flow through VIF + significance pruning like any other exog.
    regime_df = build_regime_dummies(country, exog_obs.index, config)
    if not regime_df.empty:
        exog_obs = pd.concat([exog_obs, regime_df], axis=1)

    print("all cols", list(exog_obs.columns))

    if kept_cols is not None:
        exog_obs = exog_obs[kept_cols]
    else:
        exog_obs = prune_vif(exog_obs, threshold=5.0)   # remove multicollinearity causing exog vars

    exog_cols = exog_obs.columns
    print("exog_cols", list(exog_cols))

    horizon = config["parameters"]["horizon"]
    freq = config["target"]["frequency"]

    projection_length = horizon + LAGS - 1

    # Project every covariate to a COMMON end = series_end + projection_length,
    # rather than a fixed count from each column's own last observation. Country
    # exog often ends earlier than the global exog; projecting a fixed length from
    # each would leave short columns, and the final .dropna() would truncate the
    # whole covariate down to the shortest — silently starving future-covariate
    # models (linreg / random_forest / auto_arima) at long horizons (e.g. n=21).
    pfreq = "M" if freq == "M" else "Q"
    target_period = series_end.to_period(pfreq) + projection_length

    projected = {}
    for col in exog_cols:
        obs_s = exog_obs[col].dropna()
        n_project = (target_period - obs_s.index[-1].to_period(pfreq)).n
        fc_s = project_covariate(obs_s, freq, n_project)
        full = pd.concat([obs_s, fc_s])
        projected[col] = full

    cov_df = pd.DataFrame(projected).dropna()

    # Z-score normalise using ONLY the observed window stats.
    # Skip regime dummies — they should stay as {0,1} indicators so their
    # coefficient is directly interpretable as "regime effect on target."
    for col in exog_cols:
        if _is_regime_dummy(col, exog_obs[col]):
            continue
        mu  = exog_obs[col].mean()
        std = exog_obs[col].std()
        if std > 0:
            cov_df[col] = (cov_df[col] - mu) / std
        else:
            cov_df[col] = 0.0

    future_cov = TimeSeries.from_dataframe(cov_df, freq=freq)

    return future_cov
