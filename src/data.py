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




def load_config(path):
    with open(path, "r") as f:
              return yaml.safe_load(f)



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
    s = df[country].dropna()

    cutoff = truncate_from.get(country)

    if cutoff:
        s = s[s.index >= cutoff]

    how = "start" if freq == "M" else "end"
    s.index = pd.PeriodIndex(s.index, freq=freq).to_timestamp(how=how).normalize()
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
    print(df.index[0])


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

def load_country_exog(country, config):
    """Load country-specific exogenous covariates, normalise to month-end index."""
    exog_path = config["exog"]["exog_data_path"]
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
    """
    Iteratively drop the highest-VIF column until all VIF < threshold.
    Regime dummies (regime_*) are exempt — they're deterministic policy
    interventions, not statistical features, so collinearity with macro
    variables during their active period is structural rather than redundant.
    """
    cols = list(df.dropna().columns)
    protected = {c for c in cols if str(c).startswith("regime_")}
    while True:
        clean = df[cols].dropna()
        non_protected = [c for c in cols if c not in protected]
        if len(non_protected) <= 1:
            break
        vifs = [variance_inflation_factor(clean.values, i) for i in range(len(cols))]
        # Only consider non-protected columns for dropping
        max_vif = -1
        drop_idx = None
        for i, c in enumerate(cols):
            if c in protected:
                continue
            if vifs[i] > max_vif:
                max_vif = vifs[i]
                drop_idx = i
        if drop_idx is None or max_vif < threshold:
            break
        drop = cols[drop_idx]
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

    ts = TimeSeries.from_series(s, freq=freq)
    mdl = AutoARIMA()
    mdl.fit(ts)
    fc = mdl.predict(horizon)
    return fc.to_series().rename(s.name)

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

    projected = {}
    for col in exog_cols:
        obs_s = exog_obs[col].dropna()
        fc_s = project_covariate(obs_s, freq, projection_length)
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
