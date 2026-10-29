"""
Experiment (not part of the production pipeline): does ONE global forecasting model,
trained across all CPI countries, beat the current per-country ensemble?

    python scripts/experiment_global_model.py
    python scripts/experiment_global_model.py --run outputs/diagnostics/cpi/2026-10-27_1557

What it does
------------
The current models' backtest errors are read from the forecast run's results.pkl
(`backtest_errors`), so they are not refitted. The global model is backtested on
exactly the same windows: for every country the run scored 5 non-overlapping
windows of H months (H = months from its last observation to forecast_end, 16-19),
so the windows fall on 4 distinct origin calendars. For each distinct
(origin T, horizon H) the global model is fitted once, on every training country's
CPI YoY up to T, and forecasts every country whose window starts after T. Errors
are taken on the stored test dates, so all methods are scored on identical points.

Global model (fixed beforehand, not tuned on this backtest):
  - darts LightGBMModel, direct multi-horizon (output_chunk_length = H, one model per
    step: no recursive feeding of its own forecasts), 12 target lags, covariate lags
    -11..0 (this month and the previous 11, as the production regressions).
  - Target scaled per series (mean/SD of each country's own data up to T, so the
    scaling is ex-ante too): a 3% and
    a 12% inflation country share dynamics, not levels.
  - Training panel: all countries except report.exclude_from_charts (VEN, ARG, CUB,
    HTI, SUR): their high/hyperinflation episodes would dominate the pooled fit even
    after scaling. They are still forecast (in their own scale) so the table shows
    what the global model would give them, but the regional medians keep their
    current headline for them.
  - Covariates, ex-ante as in ensemble.origin_covariates: built with
    data.build_future_covariates on data up to T only (z-scored on that window,
    market prices / exchange rates held at their level, rates and VIX ARIMA-projected).
    A pooled model needs the same covariates for every country, so the set is fixed:
    oil, food, dollar index, Fed funds, VIX (global) and the country's er_yoy
    (zero = its own mean where a country has none: dollarised economies, some pegs).
  Sensitivity variants (reported, not used for the decision): the same model with a
  country-identity static covariate, and a pooled linear regression.

Compared, per country and for regional bottom-up medians:
  naive      no-change (naive_seasonal K=1)
  headline   current published method: backtest ensemble, or naive where none exists
  global     the global LightGBM
  combo      equal-weight average of global and headline
Plus an honest real-time check: headline_rt picks ensemble members at each origin
from the earlier origins only (the published headline picks them on the same
windows it is scored on), scored on origins 2-5.
"""
import argparse
import pickle
import sys
import warnings
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
warnings.filterwarnings("ignore")

import logging
logging.getLogger("darts").setLevel(logging.ERROR)

from darts import TimeSeries
from darts.models import LightGBMModel, LinearRegressionModel

from src.data import (load_country, apply_transform, build_future_covariates,
                      load_global_exog, load_country_exog)
from src.ensemble import rule_members
from src.metrics import diebold_mariano

GLOBAL_COLS = ["POILBREUSDM", "PFOODINDEXM", "DXY", "FEDFUNDS", "VIX"]
COUNTRY_COLS = ["er_yoy"]
COV_COLS = GLOBAL_COLS + COUNTRY_COLS
LAGS = 12
FC_LAGS = list(range(-(LAGS - 1), 1))
MIN_COV_OBS = 24          # a covariate with fewer observations in the window is zero-filled
SIX_ON_NAIVE = ["ARG", "BOL", "VEN", "HTI", "ATG", "BLZ"]


# --------------------------------------------------------------------------- data

def load_series(c, config):
    """CPI YoY as pipeline.run_country builds it: truncate_from, gaps interpolated."""
    s = apply_transform(load_country(c, config), config["target"]["transform"], "M")
    return s.interpolate(method="time", limit_area="inside").dropna().asfreq("MS")


def covariates_at(c, train, H, config, cache):
    """Fixed covariate set for country c, built on data up to the end of `train`
    and projected H months ahead (ex-ante). Missing columns -> 0 (z-score mean)."""
    key = (c, train.index[-1], H)
    if key in cache:
        return cache[key]
    cfg = {**config, "parameters": {**config["parameters"], "horizon": H}}
    exog = pd.concat([load_global_exog(config), load_country_exog(c, config)], axis=1)
    win = exog.loc[train.index[0]:train.index[-1]]
    have = [col for col in COV_COLS
            if col in win.columns and win[col].notna().sum() >= MIN_COV_OBS]
    cov = build_future_covariates(c, train, cfg, kept_cols=have, verbose=False).to_dataframe()
    for col in COV_COLS:
        if col not in cov.columns:
            cov[col] = 0.0
    cov = cov[COV_COLS]
    cache[key] = TimeSeries.from_dataframe(cov, freq="MS")
    return cache[key]


# ------------------------------------------------------------------------ models

def make_model(kind, H, seed):
    common = dict(lags=LAGS, lags_future_covariates=FC_LAGS,
                  output_chunk_length=H, multi_models=True)
    if kind == "global":
        return LightGBMModel(**common, n_estimators=300, learning_rate=0.03, num_leaves=15,
                             min_child_samples=20, subsample=0.8, subsample_freq=1,
                             colsample_bytree=0.8, random_state=seed, verbose=-1,
                             use_static_covariates=False)
    if kind == "global_id":
        return LightGBMModel(**common, n_estimators=300, learning_rate=0.03, num_leaves=15,
                             min_child_samples=20, subsample=0.8, subsample_freq=1,
                             colsample_bytree=0.8, random_state=seed, verbose=-1,
                             use_static_covariates=True,
                             categorical_static_covariates=["iso"])
    if kind == "global_lin":
        return LinearRegressionModel(**common, use_static_covariates=False)
    raise ValueError(kind)


VARIANTS = ["global", "global_id", "global_lin"]


def fit_predict_origin(T, H, targets, series, train_set, config, cov_cache, iso_code):
    """Fit each variant on train_set countries up to T; forecast `targets` H months.
    Returns {variant: {country: pd.Series forecast in YoY %}}."""
    def prep(c):
        """(scaled series, covariates, mean, sd) of country c on data up to T.
        Per-series scaling with the country's own pre-T mean/SD."""
        tr = series[c].loc[:T]
        cov = covariates_at(c, tr, H, config, cov_cache)
        tr = tr.loc[cov.start_time():]
        mu, sd = float(tr.mean()), float(tr.std()) or 1.0
        ts = TimeSeries.from_series((tr - mu) / sd, freq="MS").with_static_covariates(
            pd.DataFrame({"iso": [float(iso_code[c])]}))
        return ts, cov, mu, sd

    fit_s, fit_c = [], []
    for c in train_set:
        if series[c].index[0] > T:
            continue
        ts, cov, _, _ = prep(c)
        if len(ts) >= LAGS + H + 24:
            fit_s.append(ts)
            fit_c.append(cov)
    pred = {c: prep(c) for c in targets}

    out = {}
    for kind in VARIANTS:
        m = make_model(kind, H, config["parameters"]["seed"])
        m.fit(fit_s, future_covariates=fit_c)
        fcs = m.predict(H, series=[pred[c][0] for c in targets],
                        future_covariates=[pred[c][1] for c in targets])
        out[kind] = {c: pd.Series(f.values().ravel() * pred[c][3] + pred[c][2],
                                  index=f.time_index)
                     for c, f in zip(targets, fcs)}
    print(f"  origin {T:%Y-%m} H={H}: trained on {len(fit_s)} countries, forecast {len(targets)}")
    return out


# ---------------------------------------------------------------------- scoring

def rmse(e):
    e = np.asarray(e, dtype=float)
    return float(np.sqrt(np.mean(e ** 2))) if len(e) else np.nan


def headline_name(bo):
    return "ensemble" if "ensemble" in bo else "naive_seasonal"


def realtime_headline(bo, origins, config, force_naive):
    """{origin: errors} of the headline as it would have been picked in real time:
    ensemble members chosen (production rule) on the EARLIER origins only, else naive."""
    out = {}
    models = [m for m in bo if m not in ("ensemble",)]
    for k, o in enumerate(origins):
        members = []
        if k > 0 and not force_naive:
            prior = origins[:k]
            r = {m: rmse(np.concatenate([bo[m][p][1] for p in prior]))
                 for m in models if all(p in bo[m] for p in prior)}
            members, _ = rule_members(r, config)
            members = [m for m in members if o in bo.get(m, {})]
        out[o] = (np.mean([bo[m][o][1] for m in members], axis=0) if members
                  else bo["naive_seasonal"][o][1])
    return out


def main(run_dir, out_dir):
    d = pickle.load(open(run_dir / "results.pkl", "rb"))
    results, config = d["results"], d["config"]
    countries = [c for c in config["countries"] if results.get(c)]
    excluded = set((config.get("report") or {}).get("exclude_from_charts") or [])
    force_naive = set(config.get("force_naive") or [])
    train_set = [c for c in countries if c not in excluded]
    iso_code = {c: i for i, c in enumerate(config["countries"])}

    series = {c: load_series(c, config) for c in countries}

    # Stored windows: {country: [(origin T, dates)]}; T = month before the first test date
    windows = {}
    for c in countries:
        bo = results[c]["backtest_errors"]["naive_seasonal"]
        windows[c] = [(bo[o][0][0] - pd.offsets.MonthBegin(1), bo[o][0], o) for o in sorted(bo)]
        # sanity: reloaded data reproduce the stored naive errors
        for T, dates, o in windows[c]:
            err = series[c].loc[T] - series[c].reindex(dates).values
            if np.nanmax(np.abs(err - bo[o][1])) > 1e-6:
                print(f"  [warn] {c} {T:%Y-%m}: reloaded data differ from the run's")

    groups = {}
    for c, ws in windows.items():
        for T, dates, o in ws:
            groups.setdefault((T, len(dates)), []).append(c)
    print(f"{len(groups)} (origin, horizon) fits; training panel {len(train_set)} countries")

    cov_cache, fcs = {}, {}
    for (T, H), targets in sorted(groups.items()):
        fcs[(T, H)] = fit_predict_origin(T, H, targets, series, train_set, config,
                                         cov_cache, iso_code)

    # Per-country, per-origin errors for every method on the stored dates
    errs = {}   # errs[c][method] = {origin_pos: (dates, err)}
    for c in countries:
        bo = results[c]["backtest_errors"]
        hl = headline_name(bo)
        origins = sorted(bo["naive_seasonal"])
        rt = realtime_headline(bo, origins, config, c in force_naive)
        errs[c] = {m: {} for m in ["naive", "headline", "headline_rt", *VARIANTS,
                                   "combo", "combo_rt"]}
        for T, dates, o in windows[c]:
            actual = series[c].reindex(dates).values
            k = origins.index(o)
            errs[c]["naive"][k] = (dates, bo["naive_seasonal"][o][1])
            errs[c]["headline"][k] = (dates, bo[hl][o][1] if o in bo[hl]
                                      else bo["naive_seasonal"][o][1])
            errs[c]["headline_rt"][k] = (dates, rt[o])
            for v in VARIANTS:
                f = fcs[(T, len(dates))][v][c].reindex(dates).values
                errs[c][v][k] = (dates, f - actual)
            g = errs[c]["global"][k][1]
            errs[c]["combo"][k] = (dates, (g + errs[c]["headline"][k][1]) / 2)
            errs[c]["combo_rt"][k] = (dates, (g + rt[o]) / 2)

    with open(out_dir / "errors.pkl", "wb") as f:
        pickle.dump({"errs": errs, "series": series, "windows": windows}, f)

    # ------------------------------------------------------------ country tables
    def pooled(c, m, ks):
        return np.concatenate([errs[c][m][k][1] for k in ks])

    rows, rows_rt = [], []
    for c in countries:
        H = len(windows[c][0][1])
        ks = sorted(errs[c]["naive"])
        n = pooled(c, "naive", ks)
        row = {"country": c, "H": H, "in_training": c in train_set,
               "headline_is": "ensemble" if headline_name(results[c]["backtest_errors"]) == "ensemble" else "naive",
               "rmse_naive": rmse(n)}
        for m in ["headline", *VARIANTS, "combo"]:
            e = pooled(c, m, ks)
            row[f"rmse_{m}"] = rmse(e)
            row[f"skill_{m}"] = 1 - rmse(e) / rmse(n)
        for m in ["global", "combo"]:
            row[f"dm_p_{m}"] = diebold_mariano(pooled(c, m, ks), n, h=H)[1]
        rows.append(row)

        ks_rt = ks[1:]
        n = pooled(c, "naive", ks_rt)
        r2 = {"country": c, "rmse_naive": rmse(n)}
        for m in ["headline", "headline_rt", "global", "combo_rt"]:
            r2[f"skill_{m}"] = 1 - rmse(pooled(c, m, ks_rt)) / rmse(n)
        rows_rt.append(r2)
    tab = pd.DataFrame(rows).set_index("country")
    tab_rt = pd.DataFrame(rows_rt).set_index("country")
    tab.to_csv(out_dir / "country_backtest.csv")
    tab_rt.to_csv(out_dir / "country_backtest_realtime.csv")

    # --------------------------------------------------------- regional medians
    # Each method's country forecasts (actual + error) on the stored dates, then the
    # cross-country median per month over the same members for every method. For
    # the global model and combo, the 5 excluded countries keep their current
    # headline (they are not modelled by the global model in this proposal).
    def panel(method, ks_filter=None):
        cols = {}
        for c in countries:
            m = method
            if c in excluded and method in VARIANTS + ["combo", "combo_rt"]:
                m = "headline_rt" if method == "combo_rt" else "headline"
            parts = []
            for k, (dates, e) in errs[c][m].items():
                if ks_filter is not None and k not in ks_filter(c):
                    continue
                parts.append(pd.Series(series[c].reindex(dates).values + e, index=dates))
            if parts:
                cols[c] = pd.concat(parts)
        return pd.DataFrame(cols)

    def actual_panel():
        return pd.DataFrame({c: series[c] for c in countries})

    reg_rows = []
    act = actual_panel()
    for label, methods, kf in [("all origins", ["naive", "headline", "global", "combo"], None),
                               ("real time (origins 2-5)", ["naive", "headline_rt", "global", "combo_rt"],
                                lambda c: sorted(errs[c]["naive"])[1:])]:
        P = {m: panel(m, kf) for m in methods}
        for reg, members in config["regions"].items():
            mem = [c for c in members if c in P["naive"].columns]
            need = max(2, int(np.ceil(len(mem) / 2)))
            base = P["naive"][mem]
            ok = base.notna()
            for m in methods:
                ok &= P[m].reindex(columns=mem).notna()
            enough = ok.sum(axis=1) >= need
            idx = enough[enough].index
            a = act.reindex(index=idx, columns=mem).where(ok.loc[idx]).median(axis=1)
            r = {"region": reg, "sample": label, "months": len(idx)}
            med = {m: P[m].reindex(index=idx, columns=mem).where(ok.loc[idx]).median(axis=1)
                   for m in methods}
            rn = rmse(med["naive"] - a)
            r["rmse_naive"] = rn
            for m in methods[1:]:
                key = m.replace("_rt", "")
                r[f"rmse_{key}"] = rmse(med[m] - a)
                r[f"skill_{key}"] = 1 - r[f"rmse_{key}"] / rn
            reg_rows.append(r)
    reg = pd.DataFrame(reg_rows)
    reg.to_csv(out_dir / "regional_backtest.csv", index=False)

    write_summary(out_dir, tab, tab_rt, reg, results, run_dir, train_set, excluded)
    print(f"\nSummary written to {out_dir / 'summary.md'}")


# ----------------------------------------------------------------------- report

def pct(x):
    return "" if pd.isna(x) else f"{x:+.0%}"


def write_summary(out_dir, tab, tab_rt, reg, results, run_dir, train_set, excluded):
    t = tab
    core = t[t.in_training]
    L = []
    L.append(f"# Global (pooled) model vs per-country ensemble — CPI\n")
    L.append(f"Run compared: `{run_dir.as_posix()}`. Generated {date.today()} by "
             "`scripts/experiment_global_model.py`. Experiment only: nothing in the "
             "pipeline, config or report changed.\n")
    L.append("Skill = 1 − RMSE / RMSE(no-change), backtest on the run's own windows "
             "(5 per country, H = 16-19 months, covariates ex-ante). Positive = better "
             "than no-change.\n")

    def med(col, df=t):
        return df[col].median()

    L.append("## Headline numbers\n")
    L.append("| | median skill, 28 trained countries | median skill, all 33 | countries beating no-change (of 33) |")
    L.append("|---|---|---|---|")
    for m, lbl in [("headline", "Current headline (ensemble or no-change)"),
                   ("global", "Global LightGBM"),
                   ("combo", "½ global + ½ current headline"),
                   ("global_id", "  sensitivity: global + country id"),
                   ("global_lin", "  sensitivity: pooled linear")]:
        L.append(f"| {lbl} | {pct(med(f'skill_{m}', core))} | {pct(med(f'skill_{m}'))} | "
                 f"{int((t[f'skill_{m}'] > 0).sum())} |")
    better_g = int((core.rmse_global < core.rmse_headline).sum())
    better_c = int((core.rmse_combo < core.rmse_headline).sum())
    L.append(f"\nOf the {len(core)} trained countries, the global model has a lower RMSE than "
             f"the current headline in **{better_g}**, the combination in **{better_c}**.\n")

    rt = tab_rt
    rt_core = rt.loc[core.index]
    L.append("### Honest real-time check (origins 2-5)\n")
    L.append("The published headline picks ensemble members on the same windows it is "
             "scored on, which flatters it. Here the headline's members at each origin are "
             "picked from the earlier origins only; the global model involves no such "
             "selection (its settings were fixed before running).\n")
    L.append("| | median skill, 28 trained | median skill, all 33 | beats no-change (of 33) |")
    L.append("|---|---|---|---|")
    for m, lbl in [("headline", "Current headline, in-sample selection"),
                   ("headline_rt", "Current headline, real-time selection"),
                   ("global", "Global LightGBM"),
                   ("combo_rt", "½ global + ½ real-time headline")]:
        L.append(f"| {lbl} | {pct(rt_core[f'skill_{m}'].median())} | "
                 f"{pct(rt[f'skill_{m}'].median())} | {int((rt[f'skill_{m}'] > 0).sum())} |")
    L.append("")

    # Hybrid policy: combo only where the global model is trained AND an ensemble
    # exists today; countries now on no-change and the excluded five keep the current rule.
    use = t.in_training & (t.headline_is == "ensemble")
    hyb = t.skill_combo.where(use, t.skill_headline)
    hyb_rt = rt.skill_combo_rt.where(use, rt.skill_headline_rt)
    L.append("### Hybrid policy\n")
    L.append(f"½ global + ½ ensemble only in the {int(use.sum())} trained countries that have an "
             "ensemble today; the countries on no-change and the five excluded keep the current "
             "rule. (Regional medians not recomputed for this policy; they differ from the "
             "combo column only through BOL, ATG and BLZ.)\n")
    L.append("| | median skill, 28 trained | median skill, all 33 | beats no-change (of 33) |")
    L.append("|---|---|---|---|")
    L.append(f"| Hybrid, all origins | {pct(hyb[t.in_training].median())} | {pct(hyb.median())} | "
             f"{int((hyb > 0).sum())} |")
    L.append(f"| Hybrid, real time (origins 2-5) | {pct(hyb_rt[t.in_training].median())} | "
             f"{pct(hyb_rt.median())} | {int((hyb_rt > 0).sum())} |")
    L.append(f"\nIn those {int(use.sum())} countries the combination beats the current ensemble in "
             f"{int((t.rmse_combo < t.rmse_headline)[use].sum())}; it beats no-change with "
             f"DM p < 0.10 in {int((t.dm_p_combo < 0.10)[use].sum())} (5 windows per country "
             "give the test little power).\n")

    L.append("## Regional bottom-up medians\n")
    L.append("Median across member countries of each method's forecasts, month by month, "
             "on the countries' own backtest windows (not the common-origin benchmark in "
             "the report; same countries and months for every method). The five excluded "
             "countries keep their current headline in the global and combo columns.\n")
    for sample in reg["sample"].unique():
        r = reg[reg["sample"] == sample]
        L.append(f"**{sample}**\n")
        L.append("| region | months | RMSE no-change | headline | global | combo |")
        L.append("|---|---|---|---|---|---|")
        for _, x in r.iterrows():
            L.append(f"| {x.region} | {x.months} | {x.rmse_naive:.2f} | "
                     f"{x.rmse_headline:.2f} ({pct(x.skill_headline)}) | "
                     f"{x.rmse_global:.2f} ({pct(x.skill_global)}) | "
                     f"{x.rmse_combo:.2f} ({pct(x.skill_combo)}) |")
        L.append("")

    L.append("## The six countries now on no-change\n")
    L.append("| country | trained on | RMSE no-change | global | skill | DM p | combo skill |")
    L.append("|---|---|---|---|---|---|---|")
    for c in SIX_ON_NAIVE:
        if c not in t.index:
            continue
        x = t.loc[c]
        L.append(f"| {c} | {'yes' if x.in_training else 'no (excluded)'} | {x.rmse_naive:.2f} | "
                 f"{x.rmse_global:.2f} | {pct(x.skill_global)} | {x.dm_p_global:.2f} | "
                 f"{pct(x.skill_combo)} |")
    L.append("")

    L.append("## By country (all 5 origins)\n")
    L.append("| country | H | headline is | RMSE no-change | headline | global | combo | DM p global | real-time headline | real-time global |")
    L.append("|---|---|---|---|---|---|---|---|---|---|")
    for c, x in t.iterrows():
        flag = "" if x.in_training else " *"
        L.append(f"| {c}{flag} | {x.H} | {x.headline_is} | {x.rmse_naive:.2f} | "
                 f"{pct(x.skill_headline)} | {pct(x.skill_global)} | {pct(x.skill_combo)} | "
                 f"{x.dm_p_global:.2f} | {pct(rt.loc[c, 'skill_headline_rt'])} | "
                 f"{pct(rt.loc[c, 'skill_global'])} |")
    L.append("\n\\* not in the training panel (high inflation); forecast in its own scale.\n")
    L.append("Files: `country_backtest.csv`, `country_backtest_realtime.csv`, "
             "`regional_backtest.csv`, `errors.pkl` (per-origin errors of every method).\n")
    (out_dir / "summary.md").write_text("\n".join(L), encoding="utf-8")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    p.add_argument("--run", default="outputs/diagnostics/cpi/2026-10-27_1557",
                   help="forecast run folder holding results.pkl")
    p.add_argument("--out", default=None, help="output folder")
    p.add_argument("--summary-only", action="store_true",
                   help="rebuild summary.md from the CSVs already in --out (no refitting)")
    a = p.parse_args()
    run_dir = ROOT / a.run
    out_dir = Path(a.out) if a.out else ROOT / f"outputs/diagnostics/cpi/experiment_global_{date.today()}"
    out_dir.mkdir(parents=True, exist_ok=True)
    if a.summary_only:
        write_summary(out_dir, pd.read_csv(out_dir / "country_backtest.csv", index_col=0),
                      pd.read_csv(out_dir / "country_backtest_realtime.csv", index_col=0),
                      pd.read_csv(out_dir / "regional_backtest.csv"), None, run_dir, None, None)
    else:
        main(run_dir, out_dir)
