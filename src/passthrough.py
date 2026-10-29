"""
Oil and exchange-rate pass-through to CPI inflation, one ARDL per country.

Separate from the forecast (pipeline.py): the forecast is an ensemble chosen for
accuracy, which can't say how much an oil or currency shock moves inflation (trees
don't extrapolate, univariate members can't see the shock, SARIMAX is same-month
only). This module estimates that effect with one transparent model and checks
whether the data actually pin it down.

Model, per country, in 12-month changes (the CPI workbook holds YoY rates only, so
monthly changes can't be recovered):

    pi_t = c + sum_{j in 1,2,12,13} a_j pi_{t-j}
             + sum_{k in 0,3,6,9,12} (b_k oil_{t-k} + g_k fx_{t-k})
             + d dxy_t + v vix_t + e_t                       (HAC s.e., 12 lags)

pi = YoY CPI inflation, oil = 12-month log change of Brent (USD), fx = 12-month log
change of national currency per USD (dropped for pegs / dollarised economies),
dxy = 12-month log change of the dollar index, vix = VIX level. Lags 12 and 13 of
pi capture the base effect (a past jump leaving the 12-month window). DXY and VIX
are confounders (they move oil, currencies and LAC inflation together) and stay in;
inflation expectations and food prices are mediators of an oil shock (oil moves
them, they move inflation) and stay out, so the estimate is the total effect.

A scenario is a permanent step in the oil price (or exchange rate) LEVEL: the
12-month change is up for 12 months, then back to zero; the response path of YoY
inflation comes from iterating the ARDL. Bands: 10th-90th percentile over draws of
the coefficients from their estimated (HAC) distribution.
"""
import warnings

import numpy as np
import pandas as pd
import statsmodels.api as sm

AR_LAGS = [1, 2, 12, 13]
X_LAGS = [0, 3, 6, 9, 12]
HORIZON = 36
REGION_DRAWS = 200   # coefficient draws kept per country, for the 80% range of the regional figures
FX_MIN_SD = 2.0      # pp; a currency whose 12-month change varies less is treated as pegged


def _monthly(s):
    s = s.copy()
    s.index = pd.DatetimeIndex(s.index).to_period("M").to_timestamp()
    return s.groupby(level=0).last()


def _l12(level):
    return 100 * np.log(level.where(level > 0)).diff(12)


def load_inputs(config):
    """CPI YoY (one column per country) and the covariate LEVELS, monthly."""
    p = config["paths"]
    cpi = pd.read_excel(p["data"], sheet_name=p["sheet"], parse_dates=[p["date_col"]]).set_index(p["date_col"])
    cpi = cpi.apply(pd.to_numeric, errors="coerce")
    cpi.index = pd.DatetimeIndex(cpi.index).to_period("M").to_timestamp()
    date = config["exog"]["date_col"]
    sheets = pd.read_excel(config["exog"]["exog_data_path"], sheet_name=None, parse_dates=[date])
    g = sheets["global_M_raw"].set_index(date)
    glob = {c: _monthly(g[c]).dropna() for c in ("POILBREUSDM", "DXY", "VIX")}
    er = {k[:-6]: _monthly(v.set_index(date)["er"]).dropna()
          for k, v in sheets.items() if k.endswith("_M_raw") and "er" in v.columns}
    return cpi, glob, er


def country_levels(c, glob, er):
    """Level series the design is built from (fx only for a floating currency)."""
    lv = {"oil": glob["POILBREUSDM"], "dxy": glob["DXY"], "vix": glob["VIX"]}
    if c in er and _l12(er[c]).std() >= FX_MIN_SD:
        lv["fx"] = er[c]
    return lv


def _x_series(levels):
    """Regressor series from levels: 12-month log changes, VIX in levels."""
    return {k: (v if k == "vix" else _l12(v)) for k, v in levels.items()}


def columns(levels):
    """Regressor names: inflation lags, oil (and fx) lags, the two controls."""
    cols = [f"pi_L{k}" for k in AR_LAGS]
    shocked = ["oil"] + (["fx"] if "fx" in levels else [])
    cols += [f"{v}_L{k}" for v in shocked for k in X_LAGS]
    return cols + ["dxy", "vix"]


def _value(col, t, y, xs):
    name, _, lag = col.partition("_L")
    k = int(lag) if lag else 0
    src = y if name == "pi" else xs[name]
    return src.get(t - pd.DateOffset(months=k), np.nan)


def design(y, xs, cols):
    idx = y.index
    X = {}
    for c in cols:
        name, _, lag = c.partition("_L")
        src = y if name == "pi" else xs[name]
        X[c] = src.reindex(idx - pd.DateOffset(months=int(lag) if lag else 0)).values
    X = pd.DataFrame(X, index=idx)
    d = pd.concat([y.rename("y"), X], axis=1).dropna()
    return d["y"], sm.add_constant(d[cols])


def fit(y, levels, end=None):
    xs = _x_series(levels)
    cols = columns(levels)
    yy, X = design(y if end is None else y.loc[:end], xs, cols)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return sm.OLS(yy, X).fit(cov_type="HAC", cov_kwds={"maxlags": 12})


def response(res, var, shock_pct, horizon=HORIZON, draws=1000, seed=0):
    """YoY inflation response (pp) to a permanent `shock_pct`% step in var's level at
    h=0. Returns (point path, 10th pct, 90th pct, price-level path at the point)."""
    s = 100 * np.log(1 + shock_pct / 100)
    names = list(res.params.index)
    P = np.vstack([res.params.values,
                   np.random.default_rng(seed).multivariate_normal(res.params.values,
                                                                   res.cov_params().values, draws)])
    ar = {k: names.index(f"pi_L{k}") for k in AR_LAGS}
    xb = {k: names.index(f"{var}_L{k}") for k in X_LAGS if f"{var}_L{k}" in names}
    r = np.zeros((P.shape[0], horizon))
    for h in range(horizon):
        acc = sum(P[:, i] * r[:, h - k] for k, i in ar.items() if h - k >= 0)
        acc = acc + sum(P[:, i] * s for k, i in xb.items() if 0 <= h - k < 12)
        r[:, h] = acc
    point = r[0]
    # Price level: monthly change m(h) = r(h) - r(h-1) + m(h-12), zero before the shock.
    m = np.zeros(horizon)
    for h in range(horizon):
        m[h] = point[h] - (point[h - 1] if h else 0) + (m[h - 12] if h >= 12 else 0)
    return (point, np.percentile(r[1:], 10, axis=0), np.percentile(r[1:], 90, axis=0), np.cumsum(m),
            r[1:REGION_DRAWS + 1])


def summarize(res, var, shock_pct):
    point, lo, hi, level, draws = response(res, var, shock_pct)
    peak = int(np.argmax(np.abs(point)))
    # Half-life: months after the peak until the effect is half the peak (None: not
    # within the horizon). The effect decays toward zero but never reaches it exactly.
    half = np.where(np.abs(point[peak:]) <= abs(point[peak]) / 2)[0]
    names = [f"{var}_L{k}" for k in X_LAGS]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        p = float(res.wald_test(", ".join(f"{n} = 0" for n in names), scalar=True).pvalue)
    return {"y1": point[:12].mean(), "y1_lo": lo[:12].mean(), "y1_hi": hi[:12].mean(),
            "y2": point[12:24].mean(), "y3": point[24:36].mean(), "peak": point[peak], "peak_month": peak + 1,
            "half_life": int(half[0]) if len(half) else None,
            "level_12m": level[11], "level_24m": level[23], "wald_p": p, "path": point, "lo": lo, "hi": hi,
            "draws": draws}


def _held(series, T, steps=13):
    """Series observed to T, then held at its value at T (no-change assumption)."""
    s = series.loc[:T]
    idx = pd.date_range(T + pd.DateOffset(months=1), periods=steps, freq="MS")
    return pd.concat([s, pd.Series(s.iloc[-1], index=idx)])


def forecast_test(y, levels, origins=20, step=6, h=12):
    """Pseudo-out-of-sample check: does knowing oil (fx) improve 1-12-month YoY
    forecasts? At each origin the full ARDL and the same model without the oil (fx)
    lags are fitted on data up to the origin and iterated forward, with covariate
    LEVELS held at their origin value (as in the production forecast). Returns
    {var: (rmse_with, rmse_without, origins where `with` is better, n origins)}."""
    out = {}
    T_last = y.index[-1] - pd.DateOffset(months=h)
    Ts = [T_last - pd.DateOffset(months=step * i) for i in range(origins)]
    for var in [v for v in ("oil", "fx") if v in levels]:
        err = {"with": [], "without": []}
        wins = used = 0
        for T in Ts:
            if T not in y.index or y.loc[:T].dropna().shape[0] < 120:
                continue
            used += 1
            xs = _x_series({k: _held(v, T) for k, v in levels.items()})
            se = {}
            for tag in ("with", "without"):
                cols = [c for c in columns(levels) if tag == "with" or not c.startswith(f"{var}_L")]
                yy, X = design(y.loc[:T], _x_series(levels), cols)
                res = sm.OLS(yy, X).fit()
                ye = y.loc[:T].copy()
                for i in range(1, h + 1):
                    t = T + pd.DateOffset(months=i)
                    row = [1.0] + [_value(c, t, ye, xs) for c in cols]
                    ye.loc[t] = float(np.dot(res.params.values, row))
                fc = ye.loc[T + pd.DateOffset(months=1):]
                e = (fc - y.reindex(fc.index)).dropna()
                err[tag] += list(e.values)
                se[tag] = float((e ** 2).mean()) if len(e) else np.nan
            wins += int(se["with"] < se["without"])
        rmse = {k: float(np.sqrt(np.mean(np.square(v)))) if v else np.nan for k, v in err.items()}
        out[var] = (rmse["with"], rmse["without"], wins, used)
    return out


def run_country(c, y, levels, oil_shock=20.0, fx_shock=10.0):
    """Every estimate the report shows for one country."""
    out = {"country": c, "n": None, "has_fx": "fx" in levels, "start": None}
    res = fit(y, levels)
    out["n"], out["start"] = int(res.nobs), res.model.data.row_labels[0]
    # Size of each shock in SDs of the variable's own 12-month change over the sample:
    # far beyond history (a 10% move for a crawling peg) the estimate is extrapolation.
    xs = _x_series(levels)
    out["shock_sd"] = {v: abs(100 * np.log(1 + sh / 100)) / float(xs[v].loc[y.index[0]:].std())
                       for v, sh in (("oil", oil_shock), ("fx", fx_shock)) if v in levels}
    out["oil"] = summarize(res, "oil", oil_shock)
    if "fx" in levels:
        out["fx"] = summarize(res, "fx", fx_shock)
    # Stability: re-estimate on samples ending 0, 2, 4, 6, 8 years before the latest data.
    stab = {}
    for yrs in (8, 6, 4, 2, 0):
        end = y.index[-1] - pd.DateOffset(years=yrs)
        try:
            r = fit(y, levels, end=end)
            stab[end.year] = {"oil": summarize(r, "oil", oil_shock)["y1"],
                              "fx": summarize(r, "fx", fx_shock)["y1"] if "fx" in levels else np.nan}
        except Exception:
            continue
    out["stability"] = stab
    out["forecast"] = forecast_test(y, levels)
    return out


def run_all(config, oil_shock=20.0, fx_shock=10.0, countries=None):
    """Estimates per country. High-inflation economies (config passthrough.
    max_mean_inflation, and force_naive) are not estimated and come back as
    {"excluded": reason}: pass-through rises with the inflation level itself (prices
    are re-indexed more often), so one fixed coefficient can't describe them, and
    their estimates were unstable or exploded (CUB forecasts, HTI never fading)."""
    cpi, glob, er = load_inputs(config)
    alias = config.get("country_aliases") or {}
    trunc = config.get("truncate_from") or {}
    skip = set(config.get("force_naive") or [])
    max_mean = float((config.get("passthrough") or {}).get("max_mean_inflation", 10.0))
    results = {}
    for c in countries or config["countries"]:
        col = alias.get(c, c)
        if col not in cpi.columns:
            continue
        levels = country_levels(c, glob, er)
        if c in skip:
            # force_naive holds both hyperinflation (VEN) and countries no model beats (BOL); the
            # report names the reason. Last 10 years only: BOL's 1980s hyperinflation is history.
            why = ("hyperinflation (force_naive)" if cpi[col].dropna().iloc[-120:].mean() > max_mean
                   else "forecast held at no-change (force_naive)")
            results[c] = {"country": c, "excluded": why, "has_fx": "fx" in levels}
            continue
        y = cpi[col].dropna()
        if c in trunc:
            y = y.loc[trunc[c]:]
        y = y.asfreq("MS").interpolate(limit_area="inside")
        mean_inf = float(y.loc[fit(y, levels).model.data.row_labels[0]:].mean())
        if mean_inf > max_mean:
            print(f"  {c}: average inflation {mean_inf:.1f}% > {max_mean:.0f}% -- not estimated")
            results[c] = {"country": c, "has_fx": "fx" in levels, "mean_inflation": mean_inf,
                          "excluded": f"high inflation (average {mean_inf:.0f}% over the sample)"}
            continue
        print(f"  {c} ...", flush=True)
        try:
            results[c] = run_country(c, y, levels, oil_shock, fx_shock)
            results[c]["mean_inflation"] = mean_inf
        except Exception as e:
            print(f"  [{c} failed: {type(e).__name__}: {e}]")
    return results


# ------------------------------------------------------------------- rating

SIG_P = 0.10          # joint test on all lags
MAX_SHOCK_SD = 3.0    # beyond this many SDs of the country's own history: extrapolation


def assess(r, var, config=None):
    """Rate one country's estimate for one shock: reliable when all four hold:
    clear of zero (p < SIG_P and the year-1 band excludes zero), right direction (an
    oil rise or a depreciation raises inflation), stable (same direction with the
    sample ending 2-8 years earlier), within history (shock <= MAX_SHOCK_SD of the
    variable's own 12-month changes). These ask whether the effect is real.

    The forecast check (does adding the variable improve 12-month forecasts of actual
    past inflation, its future held flat?) is reported but doesn't rate: it can fail
    for a real effect (held-flat oil adds little to a forecast while its coefficients
    add noise; 20 overlapping origins), and pass-through studies don't judge effects
    on forecast gains."""
    s = r.get(var)
    if s is None or r.get("excluded"):
        return None
    sig = s["wald_p"] < SIG_P and (s["y1_lo"] > 0 or s["y1_hi"] < 0)
    sign = s["y1"] > 0
    stab = [v[var] for v in r["stability"].values() if not np.isnan(v[var])]
    stable = len(stab) >= 3 and all(np.sign(v) == np.sign(s["y1"]) for v in stab)
    size = (r.get("shock_sd") or {}).get(var, np.nan)
    in_range = not size > MAX_SHOCK_SD
    fw, fo, wins, n = r["forecast"].get(var, (np.nan, np.nan, 0, 0))
    ratio = fw / fo if n and fo else np.nan
    rating = "reliable" if sig and sign and stable and in_range else "not reliable"
    return {"sig": sig, "sign": sign, "stable": stable, "in_range": in_range, "shock_sd": size,
            "helps": ratio <= 1.0, "fc_ratio": ratio, "rating": rating,
            "stab": stab, "fc": (fw, fo, wins, n)}


def rated(results, var, config=None):
    """Countries whose estimate for `var` is rated reliable."""
    return {c: r for c, r in results.items()
            if (a := assess(r, var, config)) is not None and a["rating"] == "reliable"}


# ------------------------------------------------- effect on the published forecast

def country_paths(results, var, config=None, draw=None):
    """Effect path per country used for the regional figures:
      - estimated, reliable or not: its own estimate. "Not reliable" means imprecise,
        not wrong, and the country's own data are still the best single guess; an
        estimate pointing the wrong way (lowering inflation) counts as zero.
      - currency shock where the currency doesn't move enough to estimate (pegs,
        dollarised, or the shock far outside its history): zero.
      - not estimated (very high inflation): the typical path of the reliable
        countries. It makes no difference: those countries sit at the top of every
        regional ranking and never decide the median.
    With `draw`, a country's own estimate is its path under that coefficient draw (the
    regional 80% range); the choice of rule stays with the point estimate.
    Returns {country: (path, source)}."""
    ok = rated(results, var, config)
    if not ok:
        return {}
    typical = np.median(np.vstack([r[var]["path"] for r in ok.values()]), axis=0)
    zero = np.zeros_like(typical)
    out = {}
    for c, r in results.items():
        if r.get("excluded"):
            out[c] = (typical, "not estimated: typical")
        elif r.get(var) is None or (var == "fx" and not assess(r, var, config)["in_range"]):
            out[c] = (zero, "currency doesn't move enough")
        elif r[var]["y1"] <= 0:
            out[c] = (zero, "wrong direction: zero")
        else:
            own = r[var]["draws"][draw] if draw is not None and "draws" in r[var] else r[var]["path"]
            out[c] = (own, "own estimate")
    out["_typical"] = (typical, "typical")
    return out


def regional_effects(fc_results, fc_config, results, var, config=None):
    """How much each published regional median would move: every country's headline
    forecast (from a forecast run's results.pkl) plus its effect path from its first
    forecast month, then the same bottom-up median the forecast publishes
    (output.aggregate_regions), minus the published median. The 80% range repeats this
    with each country's effect under REGION_DRAWS coefficient draws. Returns {region:
    {"delta" (monthly Series), "y1" (mean of the first 12 forecast months), "y1_lo",
    "y1_hi", "peak", "peak_date"}}."""
    from src.output import aggregate_regions
    if not country_paths(results, var, config):
        return {}
    headline = {}
    for c, r in fc_results.items():
        if r is None or not r.get("fcs"):
            continue
        key = "ensemble" if "ensemble" in r["fcs"] else "naive_seasonal"
        if key in r["fcs"]:
            headline[c] = (r, r["fcs"][key])
    base = {c: {**r, "fcs": {"ensemble": b}} for c, (r, b) in headline.items()}
    rb = aggregate_regions(base, fc_config)

    def deltas(paths):
        shocked = {}
        for c, (r, b) in headline.items():
            p = paths.get(c, paths["_typical"])[0]
            n = min(len(b), len(p))
            s = b.copy()
            s.iloc[:n] = s.iloc[:n].values + p[:n]
            shocked[c] = {**r, "fcs": {"ensemble": s}}
        rs = aggregate_regions(shocked, fc_config)
        return {reg: (rs[reg]["median"] - b["median"]).loc[b["fc_start_range"][0]:].dropna()
                for reg, b in rb.items() if reg in rs and b.get("fc_start_range")}

    point = deltas(country_paths(results, var, config))
    n_draws = min((len(r[var]["draws"]) for r in results.values() if r.get(var) and "draws" in r[var]), default=0)
    sims = [deltas(country_paths(results, var, config, draw=k)) for k in range(n_draws)]
    out = {}
    for reg, d in point.items():
        if not len(d):
            continue
        y1s = [float(s[reg].iloc[:12].mean()) for s in sims if reg in s and len(s[reg])]
        out[reg] = {"delta": d, "y1": float(d.iloc[:12].mean()),
                    "y1_lo": float(np.percentile(y1s, 10)) if y1s else np.nan,
                    "y1_hi": float(np.percentile(y1s, 90)) if y1s else np.nan,
                    "peak": float(d.loc[d.abs().idxmax()]), "peak_date": d.abs().idxmax()}
    return out
