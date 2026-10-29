"""HTML report (reader-first: key figures and charts, then country summaries, technical
detail in a collapsed annex) and the readable forecast_tables.xlsx workbook."""
import re

import pandas as pd
import numpy as np
from plotly.offline import get_plotlyjs

from src.metrics import bootstrap_ci


# ------------------------------------------------------------------ glossary

VARIABLE_DESCRIPTIONS = {
    "target_lags":   "Own inflation momentum (past values of inflation itself)",
    "FEDFUNDS":      "US Federal Funds Rate",
    "POILBREUSDM":   "Brent crude oil price",
    "PFOODINDEXM":   "Global food prices",
    "PALLFNFINDEXM": "Non-fuel commodity prices",
    "METALS":        "Metal prices",
    "COPPER":        "Copper price",
    "VIX":           "Global financial stress (VIX)",
    "UST10Y":        "US long-term interest rate (10Y Treasury)",
    "DXY":           "US dollar strength (DXY)",
    "YIELD_CURVE":   "US yield curve (10Y–2Y spread)",
    "GSCPI":         "Global supply chain pressure",
    "US_CPI":        "US inflation",
    "US_GDP":        "US growth",
    "c_sa":          "Domestic consumption",
    "g_sa":          "Government spending",
    "rm":            "Money supply / reserves",
    "il":            "Domestic interest rate",
    "tot":           "Terms of trade",
    "act_eco_bra":   "Brazil economic activity",
    "itcrm":         "Real effective exchange rate",
    "rstar":         "Natural rate of interest (r*)",
    "output gap":    "Output gap",
    "real rate gap": "Real rate gap",
    "cpi_exp":       "Inflation expectations",
    "er_yoy":        "Exchange rate (YoY change)",
    "er_qoq":        "Exchange rate (quarterly change)",
    "z":             "Domestic activity index",
    "g":             "GDP",
    "regime_milei":  "Milei administration (from Dec 2023)",
    "regime_covid":  "COVID disruption (from Mar 2020)",
    "regime_macri":  "Macri liberalization (from Dec 2015)",
}


def _describe(var):
    return VARIABLE_DESCRIPTIONS.get(var, "")


def _display_fcs(r):
    """
    Return the forecast dict to *show* the user (narrative, value table, CI).
    For GDP runs we want the reconstructed YoY series (in %), not the raw
    qoq log-diffs the model emits.  Falls back to r['fcs'] for CPI.
    """
    yoy = r.get("fcs_yoy")
    if yoy:  # GDP run with reconstructed YoY available
        return yoy
    return r.get("fcs", {})


def _headline_name(r):
    """The one forecast we show: the average of every model that passed the ensemble
    entry rule (ensemble.rule_members) and the degeneracy/deflation checks (ensemble.py builds this as "ensemble"
    even when only one model qualifies, in which case it IS that model — so there is
    no separate "best individual" concept left to track). Falls back to naive_seasonal
    when nothing qualified."""
    if "ensemble" in r.get("fcs", {}):
        return "ensemble"
    return r["best_model"]


# ------------------------------------------------------------------ formatters

def _fmt(x, decimals=2):
    if x is None or (isinstance(x, float) and (np.isnan(x) or np.isinf(x))):
        return "—"
    return f"{x:.{decimals}f}"


def _pval_chip(label, p, tooltip):
    """Coloured chip for a residual diagnostic.  Green = pass, red = fail."""
    if p is None or np.isnan(p):
        css = "chip chip-na"
        text = f"{label}: n/a"
    elif p > 0.05:
        css = "chip chip-pass"
        text = f"{label}: p={p:.3f}"
    else:
        css = "chip chip-fail"
        text = f"{label}: p={p:.3f}"
    return f'<span class="{css}" title="{tooltip}">{text}</span>'


def _coef_stars(p):
    if p is None or np.isnan(p): return ""
    if p < 0.01: return "***"
    if p < 0.05: return "**"
    if p < 0.10: return "*"
    return ""


# --------------------------------------------------------------------- panels

def _leaderboard_html(leaderboard, excluded=None, excl_label=None):
    """Model | RMSE | Skill | vs-naive significance — only models that beat
    naive_seasonal, plus naive_seasonal itself (baseline) and ensemble if present.
    Losing models are noise in a presentation table; the full leaderboard is
    still in the Excel dump for anyone who wants it.

    A model can post a winning rolling-origin RMSE here and still not appear
    as best/ensemble — its full-series refit collapsed (RF leaf-exhaustion) or
    extrapolated into sustained deflation. `excluded` carries that reason so
    the table doesn't silently look wrong ("why isn't the lowest-RMSE model used?")."""
    excluded = excluded or {}
    naive_rmse = leaderboard["rmse_yoy_pp"].get("naive_seasonal", np.inf)
    keep = [name for name in leaderboard.index
            if name in ("naive_seasonal", "ensemble")
            or leaderboard.loc[name, "rmse_yoy_pp"] < naive_rmse]

    rows = []
    for name in keep:
        r = leaderboard.loc[name]
        skill = r.get("skill_score")
        dm_p = r.get("dm_pvalue")

        if isinstance(skill, (int, float)) and not np.isnan(skill):
            skill_css = "good" if skill > 0 else "bad"
            skill_html = f'<span class="{skill_css}">{_fmt(skill * 100, 1)}%</span>'
        else:
            skill_html = "—"

        reason = excluded.get(name)
        if reason:
            dm_html = f'<span class="bad small" title="{reason}">excluded — {reason}</span>'
        elif isinstance(dm_p, (int, float)) and not np.isnan(dm_p):
            sig = dm_p < 0.05
            dm_html = (f'<span class="good small">significant (p={dm_p:.3f})</span>' if sig
                       else f'<span class="muted small">not significant (p={dm_p:.3f})</span>')
        else:
            dm_html = '<span class="muted small">—</span>'

        label = f"<b>{name}</b>" if name in ("ensemble",) else name
        rows.append(
            f"<tr{' class=\"muted\"' if reason else ''}><td>{label}</td>"
            f"<td>{_fmt(r.get('rmse_yoy_pp'))}</td>"
            + (f"<td class=\"muted\">{_fmt(r.get('rmse_all_pp'))}</td>" if excl_label else "") +
            f"<td>{skill_html}</td>"
            f"<td>{dm_html}</td></tr>"
        )

    return (
        '<table class="lb"><thead><tr>'
        '<th>Model</th>'
        + (f'<th title="Backtest RMSE excluding {excl_label} (COVID shock and rebound). This decides the rankings.">RMSE</th>'
           f'<th title="Backtest RMSE over every period, {excl_label} included. Reference only.">incl. COVID</th>'
           if excl_label else '<th>RMSE</th>') +
        '<th title="1 - RMSE_model/RMSE_naive, as a percent. Positive means model beats the naive (random-walk) benchmark.">Skill</th>'
        '<th title="Diebold-Mariano test vs naive_seasonal. Significant means the RMSE edge is statistically real, not noise.">vs naive</th>'
        '</tr></thead><tbody>' + "".join(rows) + '</tbody></table>'
    )


def _diagnostics_html(diag):
    if diag is None:
        return '<p class="muted">No SARIMAX diagnostics available.</p>'

    chips = [
        _pval_chip("LB", diag["lb_pvalue"],
                   "Ljung-Box test on residuals. Pass = no leftover autocorrelation, model captured the time dynamics."),
        _pval_chip("JB", diag["jb_pvalue"],
                   "Jarque-Bera normality test on residuals. Pass = residuals are approximately normal, so confidence intervals are reliable."),
        _pval_chip("ARCH-LM", diag["arch_pvalue"],
                   "ARCH-LM heteroskedasticity test. Pass = error variance is stable over time, no volatility clustering."),
    ]

    converged = diag.get("converged")
    if converged is False:
        chips.append('<span class="chip chip-fail" title="The MLE optimizer did not converge. Coefficients (and the forecast) should be treated as suspect.">Convergence: failed</span>')
    elif converged is True:
        chips.append('<span class="chip chip-pass" title="The MLE optimizer converged successfully.">Convergence: ok</span>')

    meta = (
        f'<p class="meta">Order: <b>{diag["order"]}</b> | '
        f'n={diag["n"]} | AIC={diag["aic"]:.1f} | BIC={diag["bic"]:.1f}</p>'
    )

    return f'<div class="chip-row">{"".join(chips)}</div>{meta}'


def _driver_consensus_html(r):
    """
    Combined driver view: SARIMAX coefficient + significance + RF importance share.
    Ranks variables by RF importance (captures non-linear) but shows SARIMAX
    sign/significance side-by-side so consumers see where the two models agree.
    """
    sarimax = r.get("sarimax") or {}
    exog_coefs = {n: (c, p) for n, c, p in sarimax.get("exog_coefs", [])}

    rf_imps = r.get("rf_importances") or {}
    rf_exog = {k: v for k, v in rf_imps.items() if k != "target_lags"}
    rf_total = sum(rf_exog.values()) or 1.0

    all_vars = sorted(set(exog_coefs.keys()) | set(rf_exog.keys()),
                      key=lambda v: -rf_exog.get(v, 0))

    if not all_vars:
        return '<p class="muted">No exogenous drivers in either model.</p>'

    rows = []
    for v in all_vars:
        desc = _describe(v)
        coef, pval = exog_coefs.get(v, (None, None))
        rf_pct = (rf_exog.get(v, 0) / rf_total) * 100

        # SARIMAX cell
        if coef is None:
            sx_cell = '<td class="muted">—</td>'
        else:
            stars = _coef_stars(pval)
            color = "good" if (coef > 0 and pval < 0.10) else "bad" if (coef < 0 and pval < 0.10) else ""
            sx_cell = f'<td><span class="{color}">{coef:+.3f}</span> {stars}</td>'

        # RF cell with bar
        rf_cell = f'<td>{rf_pct:.1f}%' + (f' <span class="bar" style="width:{min(rf_pct*2, 100):.0f}px"></span>' if rf_pct > 0 else '') + '</td>'

        # Agreement indicator
        if coef is not None and rf_pct > 0:
            agree = "● both" if (pval < 0.10 and rf_pct > 5) else "○ partial"
        elif coef is not None:
            agree = "SARIMAX only"
        else:
            agree = "RF only"

        rows.append(
            f'<tr title="{desc}">'
            f'<td><b>{v}</b><div class="muted small">{desc}</div></td>'
            f'{sx_cell}{rf_cell}<td class="small muted">{agree}</td></tr>'
        )

    return (
        '<table class="lb"><thead><tr>'
        '<th>Variable</th>'
        '<th title="SARIMAX coefficient (sign and significance stars: * p<0.1, ** p<0.05, *** p<0.01)">SARIMAX coef</th>'
        '<th title="RandomForest importance — share of total tree splits attributed to this variable">RF importance</th>'
        '<th>Agreement</th>'
        '</tr></thead><tbody>' + "".join(rows) + '</tbody></table>'
    )


def _coef_table_html(diag):
    if diag is None or not (diag["arma_coefs"] or diag["exog_coefs"]):
        return '<p class="muted">No coefficient table available.</p>'

    def section(title, rows):
        if not rows:
            return ""
        body = "".join(
            f"<tr><td>{n}</td><td>{c:+.4f}</td><td>{_fmt(p, 3)}</td><td>{_coef_stars(p)}</td></tr>"
            for n, c, p in rows
        )
        return (
            f'<table class="coef"><caption>{title}</caption>'
            '<thead><tr><th>Term</th><th>Coef</th><th>p-value</th><th></th></tr></thead>'
            f'<tbody>{body}</tbody></table>'
        )

    return section("AR / MA", diag["arma_coefs"]) + section("Exogenous drivers", diag["exog_coefs"])


# ------------------------------------------------------------------ names

REGION_NAMES = {
    "R01":   "Latin America & the Caribbean",
    "R02":   "Latin America",
    "SUR10": "South America",
    "CEN09": "Central America",
    "CEN10": "Central America & Mexico",
    "CAR13": "The Caribbean",
    "R07":   "The Caribbean (R07)",
}

COUNTRY_NAMES = {
    "ARG": "Argentina", "BOL": "Bolivia", "BRA": "Brazil", "CHL": "Chile",
    "COL": "Colombia", "ECU": "Ecuador", "PRY": "Paraguay", "PER": "Peru",
    "URY": "Uruguay", "VEN": "Venezuela", "CRI": "Costa Rica", "CUB": "Cuba",
    "SLV": "El Salvador", "GTM": "Guatemala", "HTI": "Haiti", "HND": "Honduras",
    "MEX": "Mexico", "NIC": "Nicaragua", "PAN": "Panama", "DOM": "Dominican Rep.",
    "ATG": "Antigua & Barbuda", "BHS": "Bahamas", "BRB": "Barbados", "BLZ": "Belize",
    "DMA": "Dominica", "GRD": "Grenada", "GUY": "Guyana", "JAM": "Jamaica",
    "KNA": "St Kitts & Nevis", "VCT": "St Vincent & Gren.", "LCA": "St Lucia",
    "SUR": "Suriname", "TTO": "Trinidad & Tobago",
}

REGION_HISTORY_MONTHS = 12     # trailing actuals on the regional chart
# One accent per regional panel (forecast line + band). Deliberately no green / amber /
# red: those mean reliability elsewhere in the report.
REGION_COLORS = ["#2563eb", "#7c3aed", "#0d9488", "#0284c7", "#4f46e5", "#db2777"]
COUNTRY_HISTORY_MONTHS = 24    # trailing actuals on each country chart


def output_names(config, run_dir):
    """User-facing file names for a run: <target>_report_<run date>.html and
    <target>_forecast_tables_<run date>.xlsx (run date = the run folder's date).
    forecasts.xlsx keeps its fixed name: scripts read it by that name."""
    from pathlib import Path
    run_dir = Path(run_dir)
    tag = "gdp" if config["target"]["label"] == "gdp_yoy" else "cpi"
    date = run_dir.name[:10]
    return {"report": run_dir / f"{tag}_report_{date}.html",
            "tables": run_dir / f"{tag}_forecast_tables_{date}.xlsx"}


def _what(config):
    """'growth' for GDP runs, 'inflation' for CPI runs (used in all report wording)."""
    return "growth" if _is_gdp(config) else "inflation"


def _hist_months(config, kind):
    """Trailing history shown: monthly 12 (regional) / 24 (country); quarterly runs
    show 3 / 4 years so a chart has enough points."""
    q = config["target"]["frequency"] == "Q"
    if kind == "region":
        return 36 if q else REGION_HISTORY_MONTHS
    return 48 if q else COUNTRY_HISTORY_MONTHS


def _hist_label(config, kind):
    m = _hist_months(config, kind)
    return f"{m // 12} years" if m % 12 == 0 and m > 12 else f"{m} months"


def _rname(code):
    return REGION_NAMES.get(code, code)


def _cname(iso):
    return COUNTRY_NAMES.get(iso, iso)


def _is_gdp(config):
    return config["target"]["label"] == "gdp_yoy"


def _metric(config):
    return "GDP growth (YoY %)" if _is_gdp(config) else "CPI inflation (YoY %)"


def _stale_note(stale, config):
    """Header line naming countries skipped because their data is too old."""
    if not stale:
        return ""
    names = ", ".join(f"{_cname(c)} (data end {_plabel(d, config)})" for c, d in stale.items())
    return (f'<div class="sub">Not forecast, data too old: {names}. '
            'They are left out of every regional median.</div>')


def _plabel(ts, config):
    """Period label: 2026-08 for monthly, 2026-Q2 for quarterly."""
    if ts is None or pd.isna(ts):
        return "—"
    ts = pd.Timestamp(ts)
    return f"{ts.year}-Q{ts.quarter}" if config["target"]["frequency"] == "Q" else f"{ts:%Y-%m}"


# --------------------------------------------------------- headline numbers

def _headline_fc(r):
    """The one published forecast for a country, in YoY % (ensemble, else naive)."""
    return _display_fcs(r).get(_headline_name(r))


def _observed(r):
    s = r.get("observed_yoy")
    if s is None:
        s = r.get("history")
    return s.dropna() if s is not None else pd.Series(dtype=float)


def _annual_value(r, year):
    """Calendar-year average YoY: actual months where reported, forecast after."""
    fc = _headline_fc(r)
    if fc is None or not len(fc):
        return np.nan
    s = pd.concat([_observed(r), fc])
    s = s[~s.index.duplicated(keep="first")]
    v = s[s.index.year == year]
    return float(v.mean()) if len(v) else np.nan


def _forecast_years(results, config):
    end = pd.Timestamp(config["parameters"].get("forecast_end", "2027-12-01")).year
    years = set()
    for r in results.values():
        fc = _headline_fc(r) if r else None
        if fc is not None:
            years |= {d.year for d in fc.index if d.year <= end}
    return sorted(years)


def _method_note(r):
    members = r.get("ensemble_members") or []
    if r.get("near_tie") and members:
        return (f"closest model to the no-change benchmark ({members[0]}): no model clearly beat it, "
                "and a flat line isn't a usable forecast")
    if _headline_name(r) == "ensemble" and members:
        base = f"average of {len(members)} model{'s' if len(members) > 1 else ''} ({', '.join(members)})"
        w = r.get("global_blend")
        return base + (f", blended {1 - w:.0%}/{w:.0%} with a model trained across all countries" if w else "")
    return "naive (no model clearly beat the benchmark: holds the latest value)"


def _imf(weo, iso, year):
    v = (weo or {}).get(iso, {}).get(year)
    return float(v) if v is not None else np.nan


def _region_imf(weo, members, year):
    vals = [weo[c][year] for c in members if c in (weo or {}) and year in weo[c]]
    return float(np.median(vals)) if vals else np.nan


def _ensure_last_observed(region_results, results):
    """Fill rr['last_observed'] where missing (runs saved before it existed): the
    last period with at least half the members observed — the rule regional.py uses."""
    for rr in region_results.values():
        if rr.get("last_observed") is not None:
            continue
        obs = {c: _observed(results[c]) for c in rr.get("countries", []) if results.get(c) is not None}
        if not obs:
            continue
        panel = pd.DataFrame(obs)
        cov = panel.notna().sum(axis=1)
        ok = cov[cov >= max(2, int(np.ceil(len(obs) / 2)))]
        if len(ok):
            rr["last_observed"] = ok.index.max()


def _distinct_regions(region_results):
    """Drop regions whose member set duplicates an earlier one (CAR13 == R07)."""
    seen, out = set(), {}
    for reg, rr in region_results.items():
        key = frozenset(rr.get("countries", []))
        if key in seen:
            continue
        seen.add(key)
        out[reg] = rr
    return out


def _region_last_observed(rr):
    lo = rr.get("last_observed")
    if lo is not None:
        return pd.Timestamp(lo)
    fs = rr.get("fc_start_range")
    return pd.Timestamp(fs[0]) - pd.DateOffset(months=1) if fs else None


# ------------------------------------------------------------- reliability

TRUST_STYLE = {"high": ("#16a34a", "High"), "medium": ("#f59e0b", "Medium"), "low": ("#dc2626", "Low")}


def _trust_cfg(config):
    t = dict((config.get("report") or {}).get("trust") or {})
    return {
        "high_skill": float(t.get("high_skill", 0.20)),
        "high_p": float(t.get("high_p", 0.10)),
        "medium_skill": float(t.get("medium_skill", 0.05)),
        "region_high_skill": float(t.get("region_high_skill", 0.20)),
        "region_medium_skill": float(t.get("region_medium_skill", 0.05)),
        "low_trust": list((config.get("report") or {}).get("low_trust_countries") or []),
    }


def _country_trust(c, r, config):
    """(tier, skill, reason). Skill = 1 - RMSE(published)/RMSE(no-change benchmark) in the backtest."""
    tc = _trust_cfg(config)
    lb = r["leaderboard"]
    head = _headline_name(r)
    skill = lb["skill_score"].get(head, np.nan) if head == "ensemble" and "skill_score" in lb else np.nan
    p = lb["dm_pvalue"].get(head, np.nan) if head == "ensemble" and "dm_pvalue" in lb else np.nan
    if c in tc["low_trust"]:
        return "low", skill, "on the low-trust list (extreme or unstable data)"
    if r.get("near_tie"):
        return "low", skill, ("no model was clearly more accurate than the 'stays at its latest value' "
                              "benchmark; the closest one is shown so the forecast isn't flat")
    if head != "ensemble":
        return "low", np.nan, ("no model was clearly more accurate than the 'stays at its latest value' "
                               "benchmark, so that is the forecast")
    if not np.isnan(skill) and skill >= tc["high_skill"] and not np.isnan(p) and p < tc["high_p"]:
        return "high", skill, f"{skill:.0%} more accurate than the no-change benchmark in the backtest (significant)"
    if np.isnan(skill) or skill < tc["medium_skill"]:
        return "low", skill, (f"beats the no-change benchmark only marginally "
                              f"({0 if np.isnan(skill) else skill:.0%} more accurate in the backtest)")
    sig = "significant" if not np.isnan(p) and p < tc["high_p"] else "not statistically significant"
    return "medium", skill, (f"{skill:.0%} more accurate than the no-change benchmark ({sig})"
                             if not np.isnan(skill) else "beats the no-change benchmark")


def _region_trust(rr, results, config):
    tc = _trust_cfg(config)
    bt = rr.get("backtest") or {}
    mix = {"high": 0, "medium": 0, "low": 0}
    for c in rr.get("countries", []):
        if results.get(c) is not None:
            mix[_country_trust(c, results[c], config)[0]] += 1
    mix_txt = f"members: {mix['high']} high, {mix['medium']} medium, {mix['low']} low"
    if "rmse_bottom_up" in bt and bt.get("rmse_naive"):
        skill = 1 - bt["rmse_bottom_up"] / bt["rmse_naive"]
        tier = ("high" if skill >= tc["region_high_skill"] else
                "medium" if skill >= tc["region_medium_skill"] else "low")
        return tier, skill, f"{skill:.0%} more accurate than the no-change benchmark in the backtest; {mix_txt}"
    n = sum(mix.values()) or 1
    tier = "high" if mix["high"] / n >= 0.5 else "low" if mix["low"] / n >= 0.5 else "medium"
    return tier, np.nan, f"based on member ratings ({mix_txt}); regional backtest not run"


def _badge(tier, reason=""):
    col, label = TRUST_STYLE[tier]
    return (f'<span class="badge" style="background:{col}1a;color:{col};border-color:{col}55" '
            f'title="{reason}">● {label}</span>')


def _trust_box_html(results, regions, config):
    counts = {"high": [], "medium": [], "low": []}
    for c, r in results.items():
        counts[_country_trust(c, r, config)[0]].append(c)
    tc = _trust_cfg(config)
    return (
        '<div class="trustbox"><b>How much to trust these forecasts.</b> Each rating says how accurate the '
        f'forecast was on past data, compared with simply assuming {_what(config)} stays where it is. '
        f'{_badge("high")} clearly more accurate (at least {tc["high_skill"]:.0%}). '
        f'{_badge("medium")} somewhat more accurate (at least {tc["medium_skill"]:.0%}). '
        f'{_badge("low")} not clearly more accurate. Regions are rated the same way, using how the published '
        'regional median did. Hover a rating for the detail.'
        f'<div class="trustcounts">Countries: {_badge("high")} {len(counts["high"])} · '
        f'{_badge("medium")} {len(counts["medium"])} · {_badge("low")} {len(counts["low"])}</div></div>')


# ---------------------------------------------------------------- summary

def _direction(a, b, what):
    if np.isnan(a) or np.isnan(b):
        return f"{what} outlook unavailable"
    d = b - a
    word = "broadly stable" if abs(d) < 0.3 else ("rising" if d > 0 else "easing")
    return word


def _trend(d, gdp, text):
    """`text` coloured by the direction of a change d: for inflation red = up, amber = about
    the same, green = down; reversed for growth, where up is good."""
    up, down = ("#16a34a", "#dc2626") if gdp else ("#dc2626", "#16a34a")
    col = "#d97706" if np.isnan(d) or abs(d) < 0.3 else up if d > 0 else down
    return f'<span style="color:{col};font-weight:600">{text}</span>'


def _month(ts, config):
    """'August 2026' for monthly data; the usual period label otherwise."""
    return f"{ts:%B %Y}" if config["target"]["frequency"] == "M" else _plabel(ts, config)


def _mid(name):
    """A region name as it reads mid-sentence: 'the Caribbean', not 'The Caribbean'."""
    return "the" + name[3:] if name.startswith("The ") else name


def _country_list(isos, n=5):
    """'Brazil, Chile and 7 other countries' from ISO codes."""
    names = [_cname(c) for c in isos]
    if len(names) > n:
        rest = len(names) - n
        return f"{', '.join(names[:n])} and {rest} other {'country' if rest == 1 else 'countries'}"
    return ", ".join(names[:-1]) + (" and " if len(names) > 1 else "") + names[-1] if names else ""


def _summary_items(results, regions, config, weo, years):
    """The summary as [(label, [short item, ...])], built from the computed results only
    (no free text). Items may carry colour (inline HTML); _summary_bullets flattens them
    for the Excel Summary sheet."""
    gdp = _is_gdp(config)
    what = "growth" if gdp else "inflation"
    exclude = set((config.get("report") or {}).get("exclude_from_charts") or [])
    key_c = [c for c in ((config.get("report") or {}).get("key_countries")
                         or ["BRA", "MEX", "COL", "CHL", "PER", "ARG"]) if c in results]
    y0, y1 = (years[0], years[-1]) if years else (None, None)
    out = []

    # 1. regional outlook: the monthly path (latest actual -> end of horizon), annual
    # averages, and the highest and lowest region.
    head_reg = next((r for r in ("R01", "R02") if r in regions), next(iter(regions), None))
    if head_reg and y0:
        rr = regions[head_reg]
        line, lo = rr.get("median"), _region_last_observed(rr)
        a, b = (rr["annual"].loc[y, "median"] if y in rr["annual"].index else np.nan for y in (y0, y1))
        imf_b = _region_imf(weo, rr["countries"], y1)
        items = []
        if line is not None and lo is not None and lo in line.index:
            now, fc = float(line[lo]), line[line.index > lo]
            if len(fc):
                end_v = float(fc.iloc[-1])
                items.append(f"{_rname(head_reg)}: {_num(now)}% now ({_month(lo, config)}), <b>{_num(end_v)}%</b> "
                             f"by {_month(fc.index[-1], config)}: "
                             + _trend(end_v - now, gdp, _direction(now, end_v, what)) + ".")
        items.append(f"Annual averages: {_num(a)}% in {y0}, {_num(b)}% in {y1}"
                     + (f" (IMF {_num(imf_b)}%)." if not np.isnan(imf_b) else "."))
        others = [(reg, r2["annual"].loc[y1, "median"]) for reg, r2 in regions.items()
                  if reg != head_reg and y1 in r2["annual"].index]
        if others:
            others.sort(key=lambda x: x[1])
            items.append(f"Highest in {_mid(_rname(others[-1][0]))} ({_num(others[-1][1])}% in {y1}), lowest in "
                         f"{_mid(_rname(others[0][0]))} ({_num(others[0][1])}%).")
        out.append(("Regional outlook", items))

    # 2. key economies: the y1 average, coloured by its change from the latest actual.
    if key_c and y1:
        parts = []
        for c in key_c:
            last = _observed(results[c])
            last_v = float(last.iloc[-1]) if len(last) else np.nan
            v = _annual_value(results[c], y1)
            arrow = "↑" if v - last_v >= 0.3 else "↓" if v - last_v <= -0.3 else "→"
            parts.append(_trend(v - last_v, gdp, f"{_cname(c)} {_num(v)}% {arrow}"))
        out.append((f"Key economies ({y1} average, vs latest)", [", ".join(parts) + "."]))

    # 3. drivers: persistence, how many countries have a significant outside factor,
    # the two most common ones (both directions), and expectations where available.
    rows, persist = _driver_rows(results, list(results))
    n_any = sum(1 for r in results.values()
                if any(pv < 0.10 for n, _, pv in (r.get("sarimax") or {}).get("exog_coefs", [])
                       if not str(n).startswith(("ar.", "ma.", "sigma", "intercept", "const"))))
    def _dname(v):
        return (_describe(v) or v).split(" (")[0]
    items = []
    if not np.isnan(persist):
        items.append(f"{what.capitalize()}'s own recent path drives {'most' if persist >= 0.5 else 'part'} "
                     f"of the forecast.")
    items.append(f"Outside factors matter in {n_any} of {len(results)} countries.")
    for d in [d for d in rows if d["n_sig"] > 0 and d["var"] != "cpi_exp"][:2]:
        dirs = ([f"raises {what} in {_country_list(d['pos'])}"] if d["pos"] else []) \
            + ([f"lowers it in {_country_list(d['neg'])}"] if d["neg"] else [])
        items.append(f"{_dname(d['var'])} " + "; ".join(dirs) + ".")
    exp = next((d for d in rows if d["var"] == "cpi_exp" and d["n_sig"] > 0), None)
    if exp:
        items.append(f"Inflation expectations matter in {exp['n_sig']} of the {exp['n_tested']} countries where "
                     f"we have them: {_country_list(exp['pos'] + exp['neg'])}.")
    out.append(("Drivers", items))

    # 4. reliability: counts by tier, and which regions are high or low.
    counts = {"high": 0, "medium": 0, "low": 0}
    for c, r in results.items():
        counts[_country_trust(c, r, config)[0]] += 1
    reg_t = {reg: _region_trust(rr, results, config)[0] for reg, rr in regions.items()}
    by_tier = {t: [_mid(_rname(r)) for r, tt in reg_t.items() if tt == t] for t in ("high", "medium", "low")}
    items = [f"Countries: {counts['high']} {_badge('high')}, {counts['medium']} {_badge('medium')}, "
             f"{counts['low']} {_badge('low')}."]
    reg_parts = [f"{TRUST_STYLE[t][1].lower()} for {', '.join(rs)}" for t, rs in by_tier.items() if rs]
    if reg_parts:
        items.append("Regions: " + "; ".join(reg_parts) + ".")
    out.append(("Reliability", items))

    # 5. agreement with the IMF
    if weo and y1:
        gaps = [g for g in (_annual_value(r, y1) - _imf(weo, c, y1)
                            for c, r in results.items() if c not in exclude) if not np.isnan(g)]
        if gaps:
            out.append((f"Versus the IMF ({y1})",
                        [f"We are within 0.5pp of the IMF for {sum(1 for g in gaps if abs(g) < 0.5)} of "
                         f"{len(gaps)} countries, and within 1pp for {sum(1 for g in gaps if abs(g) < 1.0)}."]))
    return out


def _summary_bullets(results, regions, config, weo, years):
    """One flat bullet per summary group (the Excel Summary sheet strips the HTML)."""
    return [f"<b>{label}:</b> " + " ".join(items)
            for label, items in _summary_items(results, regions, config, weo, years)]


def _summary_html(results, regions, config, weo, years):
    groups = _summary_items(results, regions, config, weo, years)
    if not groups:
        return ""
    exclude = list((config.get("report") or {}).get("exclude_from_charts") or [])
    lis = "".join(f'<li><b>{label}</b><ul class="sub">' + "".join(f"<li>{i}</li>" for i in items)
                  + "</ul></li>" for label, items in groups)
    return (f'<ul class="summary">{lis}</ul>'
            + (f'<p class="muted small">{_country_list(exclude, n=len(exclude))} (very high inflation) are left '
               'out of the IMF comparison.</p>' if exclude else ""))


# ------------------------------------------------------------- small widgets

def _copy_buttons(table_id, filename):
    return (f'<div class="tools"><button onclick="copyTable(\'{table_id}\')">Copy for Excel</button>'
            f'<button onclick="downloadCSV(\'{table_id}\', \'{filename}\')">Download CSV</button>'
            f'<span class="copied" id="{table_id}_msg"></span></div>')


def _num(v, d=1):
    return _fmt(v, d) if v is not None and not (isinstance(v, float) and np.isnan(v)) else "—"


# ------------------------------------------------------------- top sections

def _key_figures_html(region_results, config, weo, years, results=None):
    results = results or {}
    rows = []
    for reg, rr in region_results.items():
        line = rr.get("median")
        lo = _region_last_observed(rr)
        last_v = line.get(lo) if (line is not None and lo is not None and lo in line.index) else np.nan
        ann = rr.get("annual")
        tier, _, why = _region_trust(rr, results, config)
        cells = "".join(
            f'<td class="big">{_num(ann.loc[y, "median"] if ann is not None and y in ann.index else np.nan)}</td>'
            for y in years)
        imf = "".join(f'<td class="imf">{_num(_region_imf(weo, rr["countries"], y))}</td>' for y in years) if weo else ""
        rows.append(f'<tr><td><b>{_rname(reg)}</b> <span class="muted small">{reg}</span></td>'
                    f'<td>{_badge(tier, why)}</td>'
                    f'<td>{_num(last_v)} <span class="muted small">{_plabel(lo, config)}</span></td>'
                    f'{cells}{imf}</tr>')
    head_years = "".join(f"<th>{y}</th>" for y in years)
    head_imf = "".join(f'<th class="imf">IMF {y}</th>' for y in years) if weo else ""
    return (
        '<table class="fc key" id="tbl_key">'
        f'<thead><tr><th>Region</th><th>Reliability</th><th>Latest actual</th>{head_years}{head_imf}</tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table>'
        + _copy_buttons("tbl_key", "regional_annual.csv")
        + '<p class="muted small">Calendar-year average of the regional median (actual months where '
          'reported, forecast after). Regional figure = median of the member countries\' forecasts. '
          'IMF = median of the IMF WEO forecasts for the same countries.</p>'
    )


def _add_bridge(fig, hist, fc, color, legendgroup=None):
    """Dashed join from the last actual to the first forecast point, with no hover
    and no legend entry, so the last actual period isn't listed twice."""
    import plotly.graph_objects as go
    if len(hist) and len(fc):
        fig.add_trace(go.Scatter(x=[hist.index[-1], fc.index[0]], y=[hist.iloc[-1], fc.iloc[0]],
                                 mode="lines", line=dict(color=color, width=2.5, dash="dash"),
                                 hoverinfo="skip", showlegend=False, legendgroup=legendgroup))


def _member_paths(rr, results):
    """Per-member actual + headline forecast, YoY %, on one frame (period x country)."""
    cols = {}
    for c in rr.get("countries", []):
        r = results.get(c)
        if r is None:
            continue
        fc = _headline_fc(r)
        s = pd.concat([_observed(r), fc]) if fc is not None else _observed(r)
        cols[c] = s[~s.index.duplicated(keep="first")]
    return pd.DataFrame(cols).sort_index()


def _regional_chart_html(region_results, config, results=None, weo=None, years=(), weo_eop=None):
    """Small multiples: one panel per region, each on its OWN y-axis so movements are
    visible (exact levels are in the key-figures table), with actuals (solid), forecast
    (dashed), the middle half of member countries (shaded), a dotted line where the
    forecast starts, the IMF WEO (median of the members' WEO forecasts), and the
    region's reliability rating in the panel title.

    The IMF publishes annual figures only. With weo_eop (December-on-December) they are
    points at each December, directly comparable with the monthly YoY line; otherwise
    (GDP) the annual average is drawn as a flat step across its year."""
    import math
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    regs = [(reg, rr) for reg, rr in region_results.items()
            if rr.get("median") is not None and len(rr["median"]) and _region_last_observed(rr) is not None]
    if not regs:
        return ""
    ncols = 3 if len(regs) > 4 else 2
    nrows = math.ceil(len(regs) / ncols)
    def _title(reg, rr):
        if not results:
            return f"{_rname(reg)} ({reg})"
        tier = _region_trust(rr, results, config)[0]
        col, label = TRUST_STYLE[tier]
        return f"{_rname(reg)} ({reg})  <span style='color:{col}'>● {label}</span>"

    fig = make_subplots(rows=nrows, cols=ncols, shared_yaxes=False, shared_xaxes=True,
                        vertical_spacing=0.11, horizontal_spacing=0.06,
                        subplot_titles=[_title(reg, rr) for reg, rr in regs])
    act = "#374151"
    # The band leaves out report.exclude_from_charts (very high inflation): in small
    # regions they stretched it and the y-axis, flattening the lines. The regional
    # median itself (the published figure) still includes them.
    exclude = list((config.get("report") or {}).get("exclude_from_charts") or [])
    for i, (reg, rr) in enumerate(regs):
        row, col = i // ncols + 1, i % ncols + 1
        first = i == 0
        fcol = REGION_COLORS[i % len(REGION_COLORS)]
        rgb = tuple(int(fcol[k:k + 2], 16) for k in (1, 3, 5))
        lo = _region_last_observed(rr)
        s = rr["median"]
        s = s[s.index >= lo - pd.DateOffset(months=_hist_months(config, "region"))]
        hist, fc = s[s.index <= lo], s[s.index > lo]
        if results:
            band = _member_paths(rr, results).reindex(s.index)
            band = band.drop(columns=[c for c in exclude if c in band.columns])
            q1, q3 = band.quantile(0.25, axis=1), band.quantile(0.75, axis=1)
            fig.add_trace(go.Scatter(x=list(s.index) + list(s.index[::-1]),
                                     y=list(q3.values) + list(q1.values[::-1]), fill="toself",
                                     fillcolor=f"rgba({rgb[0]},{rgb[1]},{rgb[2]},0.14)", line=dict(width=0),
                                     name="Middle half of countries", legendgroup="band",
                                     showlegend=first, hoverinfo="skip"), row=row, col=col)
        fig.add_trace(go.Scatter(x=hist.index, y=hist.values, name="Actual (regional median)",
                                 legendgroup="act", showlegend=first, mode="lines",
                                 line=dict(color=act, width=2.2),
                                 hovertemplate=f"{reg} %{{x|%Y-%m}}: %{{y:.2f}}%<extra>actual</extra>"),
                      row=row, col=col)
        if len(hist) and len(fc):
            fig.add_trace(go.Scatter(x=[hist.index[-1], fc.index[0]], y=[hist.iloc[-1], fc.iloc[0]],
                                     mode="lines", line=dict(color=fcol, width=2.2, dash="dash"),
                                     hoverinfo="skip", showlegend=False), row=row, col=col)
        fig.add_trace(go.Scatter(x=fc.index, y=fc.values, name="Forecast", legendgroup="fc",
                                 showlegend=first, mode="lines", line=dict(color=fcol, width=2.2, dash="dash"),
                                 hovertemplate=f"{reg} %{{x|%Y-%m}}: %{{y:.2f}}%<extra>forecast</extra>"),
                      row=row, col=col)
        if weo_eop:
            pts = [(pd.Timestamp(y, 12, 1) if config["target"]["frequency"] == "M" else pd.Timestamp(y, 12, 31),
                    _region_imf(weo_eop, rr["countries"], y)) for y in years]
            pts = [(x, v) for x, v in pts if not np.isnan(v)]
            if pts:
                fig.add_trace(go.Scatter(x=[x for x, _ in pts], y=[v for _, v in pts], mode="lines+markers",
                                         line=dict(color="#6b7280", width=1.5, dash="dot"),
                                         marker=dict(color="#fff", size=9, line=dict(color="#6b7280", width=2)),
                                         name="IMF WEO (December, year on year)", legendgroup="imf",
                                         showlegend=first,
                                         hovertemplate=f"{reg} IMF Dec %{{x|%Y}}: %{{y:.2f}}%<extra>IMF WEO</extra>"),
                              row=row, col=col)
        for k, y in enumerate(years if weo and not weo_eop else ()):
            v = _region_imf(weo, rr["countries"], y)
            if np.isnan(v):
                continue
            fig.add_trace(go.Scatter(x=[pd.Timestamp(y, 1, 1), pd.Timestamp(y, 12, 31)], y=[v, v],
                                     mode="lines", line=dict(color="#6b7280", width=2.5),
                                     name="IMF WEO (annual average)", legendgroup="imf",
                                     showlegend=first and k == 0,
                                     hovertemplate=f"{reg} IMF {y}: {v:.2f}%<extra>IMF WEO</extra>"),
                          row=row, col=col)
        fig.add_vline(x=lo, line=dict(color="#9ca3af", width=1, dash="dot"), row=row, col=col)
        if results:
            # pale reliability tint behind the panel (lines keep the region accent)
            tcol = TRUST_STYLE[_region_trust(rr, results, config)[0]][0]
            tr = tuple(int(tcol[k:k + 2], 16) for k in (1, 3, 5))
            fig.add_shape(type="rect", xref="x domain", yref="y domain", x0=0, x1=1, y0=0, y1=1,
                          fillcolor=f"rgba({tr[0]},{tr[1]},{tr[2]},0.07)", line=dict(width=0),
                          layer="below", row=row, col=col)
    # Legend sits a fixed 45px above the plot area, clear of the first row's panel titles.
    height, top, bottom = 280 * nrows + 120 + (30 if exclude else 0), 100, 30 + (40 if exclude else 0)
    fig.update_layout(height=height, template="plotly_white",
                      hovermode="closest", margin=dict(t=top, b=bottom, l=50, r=20),
                      legend=dict(orientation="h", yanchor="bottom", y=1 + 45 / (height - top - bottom),
                                  x=0.5, xanchor="center"))
    fig.update_yaxes(ticksuffix="%")
    fig.update_annotations(font_size=13)
    if exclude and results:
        # In the figure itself, so the note survives when the chart is copied as an image.
        fig.add_annotation(text=f"Shaded band leaves out {', '.join(_cname(c) for c in exclude)} (very high "
                                "inflation). The regional median includes them.",
                           xref="paper", yref="paper", x=0, y=0, yshift=-45, xanchor="left", yanchor="top",
                           showarrow=False, font=dict(size=11, color="#6b7280"))
    return fig.to_html(include_plotlyjs=False, full_html=False, div_id="regional_chart")


def _regional_periodic_table_html(region_results, config):
    """Forecast periods only, one column per region; blank where still actual."""
    los = {reg: _region_last_observed(rr) for reg, rr in region_results.items()}
    periods = sorted({d for reg, rr in region_results.items() if rr.get("median") is not None
                      for d in rr["median"].index if los[reg] is not None and d > los[reg]})
    if not periods:
        return '<p class="muted">No forecast periods.</p>'
    regs = list(region_results)
    head = "<tr><th>Period</th>" + "".join(f'<th title="{_rname(r)}">{r}</th>' for r in regs) + "</tr>"
    body = []
    for d in periods:
        cells = ""
        for reg in regs:
            s = region_results[reg].get("median")
            v = s.get(d) if (s is not None and los[reg] is not None and d > los[reg]) else None
            cells += f"<td>{_num(v, 2)}</td>" if v is not None else "<td></td>"
        body.append(f"<tr><td>{_plabel(d, config)}</td>{cells}</tr>")
    names = " · ".join(f"<b>{r}</b> {_rname(r)}" for r in regs)
    return (f'<table class="fc" id="tbl_regional_fc"><thead>{head}</thead><tbody>{"".join(body)}</tbody></table>'
            + _copy_buttons("tbl_regional_fc", "regional_forecast.csv")
            + f'<p class="muted small">{names}</p>')


def _country_overview_chart_html(results, config, weo, years, exclude):
    """Dumbbell per year: our headline forecast vs IMF WEO, each panel ranked by
    that year's gap (closest to the IMF at the top); our dot is coloured by reliability."""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    rows = []
    for c, r in results.items():
        if r is None or c in exclude or _headline_fc(r) is None:
            continue
        tier = _country_trust(c, r, config)[0]
        rows.append((c, {y: _annual_value(r, y) for y in years}, {y: _imf(weo, c, y) for y in years}, tier))
    if not rows:
        return ""
    fig = make_subplots(rows=1, cols=len(years), shared_yaxes=False, horizontal_spacing=0.12,
                        subplot_titles=[f"{y}: ranked by gap to IMF" for y in years])
    for j, y in enumerate(years, start=1):
        gap = lambda tr: abs(tr[1][y] - tr[2][y])
        ordered = sorted(rows, key=lambda tr: np.nan_to_num(gap(tr), nan=1e9), reverse=True)
        labels = [_cname(tr[0]) for tr in ordered]
        for tr, lab in zip(ordered, labels):
            a, b = tr[1][y], tr[2][y]
            if not (np.isnan(a) or np.isnan(b)):
                fig.add_trace(go.Scatter(x=[a, b], y=[lab, lab], mode="lines", showlegend=False,
                                         line=dict(color="#cbd5e1", width=3), hoverinfo="skip"), row=1, col=j)
        for tier in ("high", "medium", "low"):
            sel = [(lab, tr[1][y]) for tr, lab in zip(ordered, labels) if tr[3] == tier]
            if not sel:
                continue
            col, name = TRUST_STYLE[tier]
            fig.add_trace(go.Scatter(x=[v for _, v in sel], y=[l for l, _ in sel], mode="markers",
                                     name=f"Ours: {name} reliability", legendgroup=tier, showlegend=(j == 1),
                                     marker=dict(color=col, size=10),
                                     hovertemplate="%{y}: %{x:.1f}% (ours)<extra></extra>"), row=1, col=j)
        if weo:
            fig.add_trace(go.Scatter(x=[tr[2][y] for tr in ordered], y=labels, mode="markers", name="IMF WEO",
                                     marker=dict(color="#fff", size=9, line=dict(color="#6b7280", width=2)),
                                     legendgroup="imf", showlegend=(j == 1),
                                     hovertemplate="%{y}: %{x:.1f}% (IMF)<extra></extra>"), row=1, col=j)
        fig.update_yaxes(categoryorder="array", categoryarray=labels, row=1, col=j)
    height, top, bottom = 26 * len(rows) + 160 + (30 if exclude else 0), 95, 30 + (35 if exclude else 0)
    fig.update_layout(height=height, template="plotly_white",
                      margin=dict(t=top, b=bottom, l=10, r=20),
                      legend=dict(orientation="h", yanchor="bottom", y=1 + 40 / (height - top - bottom),
                                  x=1, xanchor="right"))
    fig.update_xaxes(ticksuffix="%")
    if exclude:
        # In the figure itself, so the note survives when the chart is copied as an image.
        fig.add_annotation(text=f"Not shown: {', '.join(_cname(c) for c in exclude)} (very high inflation; "
                                "included in regional medians and tables).",
                           xref="paper", yref="paper", x=0, y=0, yshift=-40, xanchor="left", yanchor="top",
                           showarrow=False, font=dict(size=11, color="#6b7280"))
    excl = (f' Excluded from this chart: {", ".join(_cname(c) for c in exclude)} (still included in '
            'regional medians and tables).') if exclude else ""
    note = ('<p class="muted small">Each year is ranked separately, from closest to the IMF (top) to furthest '
            '(bottom). A small gap means we agree with the IMF, not that either is right. Dot colour = '
            f'reliability of our forecast.{excl}</p>')
    return fig.to_html(include_plotlyjs=False, full_html=False, div_id="country_overview") + note


# ----------------------------------------------------------- country details

def _reference(config, c):
    """(value, label) for a country's reference line: official target, else implied anchor."""
    tv = (config.get("country_target") or config.get("inflation_target") or {}).get(c)
    if tv is not None:
        return tv, ("target" if not _is_gdp(config) else "potential")
    av = (config.get("implied_anchor") or {}).get(c)
    return (av, "implied anchor") if av is not None else (None, None)


def _country_chart_html(r, config, target_value=None, ref_label=None):
    import plotly.graph_objects as go
    obs, fc = _observed(r), _headline_fc(r)
    if fc is None or not len(fc):
        return '<p class="muted">No forecast available.</p>'
    cutoff = fc.index[0] - pd.DateOffset(months=_hist_months(config, "country"))
    hist = obs[obs.index >= cutoff]
    fig = go.Figure()
    headline = _headline_name(r)
    if not _is_gdp(config) and r.get("errors_by_h"):
        pt, E = r["fcs"].get(headline), r["errors_by_h"].get(headline)
        if pt is not None and E is not None and len(hist):
            lo, hi = bootstrap_ci(pt, E)
            if lo is not None:
                x = [hist.index[-1]] + list(pt.index)
                a = float(hist.iloc[-1])
                fig.add_trace(go.Scatter(x=x + x[::-1], y=[a] + list(hi) + ([a] + list(lo))[::-1],
                                         fill="toself", fillcolor="rgba(31,119,180,0.12)",
                                         line=dict(width=0), name="95% range", hoverinfo="skip"))
    fig.add_trace(go.Scatter(x=hist.index, y=hist.values, name="Actual", mode="lines",
                             line=dict(color="#111827", width=2)))
    _add_bridge(fig, hist, fc, "#1f77b4")
    fig.add_trace(go.Scatter(x=fc.index, y=fc.values, name="Forecast", mode="lines",
                             line=dict(color="#1f77b4", width=2.5, dash="dash")))
    if target_value is not None:
        fig.add_hline(y=target_value, line=dict(color="#1e8a4c", width=1.2, dash="dot"),
                      annotation_text=f"{ref_label or ('target' if not _is_gdp(config) else 'potential')} {target_value:.1f}%",
                      annotation_position="bottom right", annotation_font=dict(color="#1e8a4c", size=10))
    fig.update_layout(height=340, template="plotly_white", hovermode="x unified",
                      margin=dict(t=20, b=30, l=50, r=20), yaxis_title=_metric(config),
                      legend=dict(orientation="h", y=1.08, x=1, xanchor="right"))
    return fig.to_html(include_plotlyjs=False, full_html=False, div_id=f"chart_{r['country']}")


def _country_details_html(results, config, weo, years, targets):
    blocks = []
    for c, r in results.items():
        if r is None:
            continue
        obs = _observed(r)
        last_d = obs.index[-1] if len(obs) else None
        last_v = float(obs.iloc[-1]) if len(obs) else np.nan
        vals = {y: _annual_value(r, y) for y in years}
        tier, _, why = _country_trust(c, r, config)
        summ = " · ".join(f"{y}: <b>{_num(vals[y])}%</b>" for y in years)
        kpis = (f'<div class="kpi"><div class="kpi-year">Latest actual ({_plabel(last_d, config)})</div>'
                f'<div class="kpi-val">{_num(last_v)}%</div></div>')
        for y in years:
            imf = _imf(weo, c, y)
            kpis += (f'<div class="kpi"><div class="kpi-year">{y}</div><div class="kpi-val">{_num(vals[y])}%</div>'
                     + (f'<div class="kpi-imf">IMF {_num(imf)}%</div>' if not np.isnan(imf) else "") + '</div>')
        blocks.append(
            f'<details class="country" id="{c}"><summary>{_badge(tier, why)} <b>{_cname(c)}</b> '
            f'<span class="muted small">{c}</span> <span class="sumvals">{summ}</span></summary>'
            f'<div class="kpi-row">{kpis}</div>'
            f'{_country_chart_html(r, config, *_reference(config, c))}'
            f'<p class="muted small">Reliability: {why}. Forecast: {_method_note(r)}. '
            f'Annual = calendar-year average YoY. Technical detail in the annex.</p></details>')
    return "".join(blocks)


# ------------------------------------------------------------------- annex

def _ref_cell(config, c):
    v, lab = _reference(config, c)
    if v is None:
        return "—"
    return f"{_num(v)}" + (' <span class="muted small">anchor</span>' if lab == "implied anchor" else "")


def _country_figures_table_html(results, config, weo, years, targets):
    head = ("<tr><th>Country</th><th>ISO</th><th>Reliability</th><th>Backtest gain vs no-change</th>"
            "<th>Latest actual</th><th>Period</th>"
            + "".join(f"<th>{y}</th>" for y in years)
            + "".join(f'<th class="imf">IMF {y}</th>' for y in years)
            + f"<th>{'Target / anchor' if not _is_gdp(config) else 'Potential'}</th><th>Forecast method</th></tr>")
    body = []
    for c, r in results.items():
        if r is None:
            continue
        obs = _observed(r)
        tier, skill, why = _country_trust(c, r, config)
        cells = "".join(f"<td>{_num(_annual_value(r, y), 2)}</td>" for y in years)
        imf = "".join(f'<td class="imf">{_num(_imf(weo, c, y))}</td>' for y in years)
        n = len(r.get("ensemble_members") or [])
        method = f"ensemble ({n})" if _headline_name(r) == "ensemble" else "no change (random walk)"
        body.append(f"<tr><td>{_cname(c)}</td><td>{c}</td><td>{_badge(tier, why)}</td>"
                    f"<td>{'—' if np.isnan(skill) else f'{skill:.0%}'}</td>"
                    f"<td>{_num(float(obs.iloc[-1]) if len(obs) else np.nan, 2)}</td>"
                    f"<td>{_plabel(obs.index[-1] if len(obs) else None, config)}</td>{cells}{imf}"
                    f"<td>{_ref_cell(config, c)}</td><td>{method}</td></tr>")
    return (f'<table class="fc" id="tbl_countries"><thead>{head}</thead><tbody>{"".join(body)}</tbody></table>'
            + _copy_buttons("tbl_countries", "country_forecasts.csv"))


def _driver_rows(results, members):
    """Per external driver: countries where SARIMAX finds it significant (p<0.10)
    with sign, countries tested, and mean RF importance share among external drivers."""
    sig, tested, rf = {}, {}, {}
    persist = []
    for c in members:
        r = results.get(c)
        if r is None:
            continue
        for name, coef, p in (r.get("sarimax") or {}).get("exog_coefs", []):
            if str(name).startswith(("ar.", "ma.", "sigma", "intercept", "const")):
                continue
            tested.setdefault(name, []).append(c)
            if p < 0.10:
                sig.setdefault(name, []).append((c, coef))
        imps = r.get("rf_importances") or {}
        if "target_lags" in imps:
            persist.append(float(imps["target_lags"]))
        ext = {k: v for k, v in imps.items() if k != "target_lags"}
        tot = sum(ext.values()) or 1.0
        for k, v in ext.items():
            rf.setdefault(k, []).append(v / tot)
    names = sorted(set(tested) | set(rf), key=lambda v: (-len(sig.get(v, [])), -np.mean(rf.get(v, [0]))))
    rows = []
    for v in names:
        s = sig.get(v, [])
        pos = [c for c, b in s if b > 0]
        neg = [c for c, b in s if b < 0]
        rows.append({"var": v, "pos": pos, "neg": neg, "n_sig": len(s), "n_tested": len(tested.get(v, [])),
                     "rf": float(np.mean(rf[v])) if v in rf else np.nan})
    return rows, (float(np.mean(persist)) if persist else np.nan)


def _drivers_section_html(results, region_results, config):
    what = "inflation" if not _is_gdp(config) else "growth"
    intro = (
        '<p class="small"><b>What these tables show.</b> Two of the forecasting models are used to read '
        f'which external factors move {what}. Neither is a causal estimate, and each answers a '
        'different question:</p><ul class="small">'
        '<li><b>Raises it in / Lowers it in</b> and <b>Signif.</b> come from the <b>ARIMA model with '
        f'external variables</b> (SARIMAX), a linear model of the country\'s {what}. A country is listed '
        'when the driver\'s coefficient is statistically significant (p &lt; 0.10), under the sign of its '
        'effect. <b>Signif.</b> counts those countries out of all members whose model included the driver. '
        'Coefficients are per one standard deviation of the driver, so directions are comparable across '
        'countries but sizes are not.</li>'
        '<li><b>RF share</b> comes from the <b>random forest</b>, a non-linear model. It is the share of the '
        'forest\'s split decisions that use the driver, among the external drivers only, averaged over '
        'member countries. It says <i>whether</i> the forest leans on a driver, which can catch non-linear '
        'effects the ARIMA model misses, but not the direction or the size of the effect. It also tends '
        'to favour smooth, continuous series. Read it as supporting evidence: a driver that is both '
        'significant in many countries and has a high RF share is the most credible.</li>'
        f'<li><b>Persistence</b> is the share of the random forest\'s splits that use past {what} itself. '
        f'At around 90%, recent {what} explains most of the forecast and external drivers move it at the '
        + ('margin, as is typical for monthly year-on-year inflation.</li></ul>' if what == "inflation"
           else 'margin.</li></ul>')
        + '<p class="muted small">Caveat: these models are not necessarily part of a country\'s published '
        'ensemble (the grid marks those countries "not in headline"). Treat this as evidence about '
        'drivers, not as a breakdown of the published forecast.</p>')
    panels = []
    for reg, rr in region_results.items():
        rows, persist = _driver_rows(results, rr.get("countries", []))
        if not rows:
            continue
        trs = "".join(
            f'<tr><td>{_describe(d["var"]) or d["var"]}<div class="muted small">{d["var"]}</div></td>'
            f'<td class="pos">{", ".join(d["pos"]) or "—"}</td><td class="neg">{", ".join(d["neg"]) or "—"}</td>'
            f'<td>{d["n_sig"]}/{d["n_tested"]}</td><td>{_num(d["rf"] * 100 if not np.isnan(d["rf"]) else np.nan, 0)}%</td></tr>'
            for d in rows[:10])
        panels.append(
            f'<div class="panel"><h3>{_rname(reg)} ({reg})</h3>'
            f'<p class="small">Persistence: <b>{_num(persist * 100 if not np.isnan(persist) else np.nan, 0)}%</b> '
            f'of random-forest reliance is on past {what}.</p>'
            '<table class="lb"><thead><tr><th>Driver</th><th>Raises it in</th><th>Lowers it in</th>'
            '<th title="significant / tested">Signif.</th><th title="Random-forest reliance among external drivers">RF share</th>'
            f'</tr></thead><tbody>{trs}</tbody></table></div>')
    return intro + f'<div class="grid">{"".join(panels)}</div>'


def _drivers_by_country_html(results, config):
    """One row per country: the external drivers its ARIMA model finds significant
    (p < 0.10), split by direction, and whether that model is in the published forecast."""
    rows = []
    for c, r in results.items():
        if r is None:
            continue
        coefs = [(n, b, pv) for n, b, pv in (r.get("sarimax") or {}).get("exog_coefs", [])
                 if not str(n).startswith(("ar.", "ma.", "sigma", "intercept", "const")) and pv < 0.10]
        coefs.sort(key=lambda x: x[2])
        fmt = lambda xs: ", ".join(f"{(_describe(n) or n).split(' (')[0]}<sup>{_coef_stars(pv)}</sup>"
                                   for n, b, pv in xs) or '<span class="muted">—</span>'
        up = [x for x in coefs if x[1] > 0]
        down = [x for x in coefs if x[1] < 0]
        in_head = "auto_arima" in (r.get("ensemble_members") or [])
        tier, _, why = _country_trust(c, r, config)
        used = ('<span class="good small">yes</span>' if in_head
                else '<span class="muted small">no: evidence only</span>')
        rows.append((not coefs, _cname(c),
                     f"<tr><td><b>{_cname(c)}</b></td><td>{_badge(tier, why)}</td>"
                     f'<td class="pos">{fmt(up)}</td><td class="neg">{fmt(down)}</td><td>{used}</td></tr>'))
    rows.sort(key=lambda x: (x[0], x[1]))      # countries with significant drivers first
    return ('<p class="small">For each country, the external drivers its ARIMA model finds statistically '
            'significant (p &lt; 0.10), strongest first; stars: * p&lt;0.10, ** p&lt;0.05, *** p&lt;0.01. '
            '<b>In published forecast</b> says whether that ARIMA model is one of the models averaged into the '
            'country\'s headline forecast; if not, the drivers are evidence about the country, not part of its '
            'published number. Countries with no significant external driver are listed last.</p>'
            '<table class="lb" id="tbl_drivers_country"><thead><tr><th>Country</th><th>Reliability</th>'
            f'<th>Raises {_what(config)}</th><th>Lowers {_what(config)}</th><th>In published forecast</th></tr></thead>'
            f'<tbody>{"".join(r for _, _, r in rows)}</tbody></table>'
            + _copy_buttons("tbl_drivers_country", "drivers_by_country.csv"))


def _driver_grid_html(results, config=None):
    """Country x driver grid of ARIMA coefficient sign and significance."""
    coefs, used = {}, {}
    for c, r in results.items():
        if r is None:
            continue
        used[c] = "auto_arima" in (r.get("ensemble_members") or [])
        for name, coef, p in (r.get("sarimax") or {}).get("exog_coefs", []):
            if str(name).startswith(("ar.", "ma.", "sigma", "intercept", "const")):
                continue
            coefs.setdefault(c, {})[name] = (coef, p)
    vars_ = sorted({v for d in coefs.values() for v in d},
                   key=lambda v: -sum(1 for d in coefs.values() if v in d and d[v][1] < 0.10))
    if not vars_:
        return '<p class="muted">No ARIMA driver coefficients.</p>'
    head = "<tr><th>Country</th>" + "".join(f'<th title="{_describe(v)}">{v}</th>' for v in vars_) + "</tr>"
    body = []
    for c in results:
        if c not in coefs:
            continue
        cells = ""
        for v in vars_:
            if v not in coefs[c]:
                cells += '<td class="muted">·</td>'
                continue
            b, p = coefs[c][v]
            stars = _coef_stars(p)
            cls = ("pos" if b > 0 else "neg") if stars else "muted"
            cells += f'<td class="{cls}">{"+" if b > 0 else "−"}{stars}</td>'
        flag = "" if used.get(c) else ' <span class="muted small" title="ARIMA is not in this country\'s published ensemble">(not in headline)</span>'
        body.append(f"<tr><td>{_cname(c)}{flag}</td>{cells}</tr>")
    return ('<p class="small">Each cell is the ARIMA (SARIMAX) coefficient for that driver in that country. '
            f'<span class="pos"><b>Red +</b></span> = the driver <b>raises</b> {_what(config) if config else "the target"}, '
            '<span class="neg"><b>green −</b></span> = it <b>lowers</b> it. Stars give significance: '
            '* p&lt;0.10, ** p&lt;0.05, *** p&lt;0.01. Grey = in the model but not significant; '
            '· = not in that country\'s model. Columns are sorted by how many countries find the driver '
            'significant.</p>'
            f'<div class="scroll"><table class="fc grid-t"><thead>{head}</thead><tbody>{"".join(body)}</tbody></table></div>')


def _benchmark_html(region_results, config):
    excl = _excluded_label(config)
    rows = []
    for reg, rr in region_results.items():
        bt = rr.get("backtest") or {}
        md = rr.get("md_check") or {}
        md_cell = (f'{_fmt(md["max_abs_diff_24m"], 2)} <span class="muted small">(to {md["last_published"]})</span>'
                   if md else '<span class="muted">—</span>')
        if "rmse_bottom_up" in bt:
            incl = (f'<td class="muted">{_fmt(bt["rmse_bottom_up_all"], 2)} / '
                    f'{_fmt(bt["rmse_naive_all"], 2)}</td>' if excl else "")
            rows.append(f'<tr><td>{_rname(reg)} ({reg})</td><td><b>{_fmt(bt["rmse_bottom_up"], 2)}</b></td>'
                        f'<td>{_fmt(bt["rmse_direct"], 2)}</td><td>{_fmt(bt["rmse_naive"], 2)}</td>'
                        f'{incl}'
                        f'<td>{_fmt(bt["dm_pvalue"], 2)}</td><td>{bt["n_origins"]} × {bt["horizon"]}</td>'
                        f'<td>{md_cell}</td></tr>')
        else:
            rows.append(f'<tr><td>{_rname(reg)} ({reg})</td><td colspan="{6 if excl else 5}" class="muted">'
                        f'{bt.get("error", "benchmark not run")}</td><td>{md_cell}</td></tr>')
    return ('<p class="small">Published regional figures are the median of the country forecasts '
            '(bottom-up). For reference, the same regional series forecast directly, and a naive benchmark, '
            'scored on the same rolling-origin backtest (RMSE, percentage points; lower is better). '
            + (f'Scores exclude {excl} (the COVID shock and rebound); the <b>incl. COVID</b> column '
               'shows bottom-up / naive over every period. ' if excl else '') +
            '<b>md_ check</b>: largest gap between our observed regional median and CEPAL\'s last published '
            'median over its final 24 months (differences come from data revisions and coverage).</p>'
            '<table class="lb"><thead><tr><th>Region</th><th>Bottom-up (published)</th><th>Direct</th>'
            '<th>Naive</th>'
            + ('<th title="Bottom-up / naive RMSE over every period, COVID included">incl. COVID</th>'
               if excl else '') +
            '<th title="Diebold-Mariano p-value, direct vs bottom-up">DM p</th>'
            '<th>Windows</th><th>md_ check</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table>')


def _scenarios_html(results, regions, config, years):
    """Annex F: change in each published regional median (pp) when one covariate
    is moved over the whole horizon (config `scenarios`), plus a per-country table."""
    specs = config.get("scenarios") or {}
    if not specs or not any(rr.get("scenarios") for rr in regions.values()):
        return '<p class="muted small">No scenarios configured for this run.</p>'
    fc_years = years
    head = "".join(f'<th colspan="{len(fc_years) + 1}">{s.get("label", k)}</th>' for k, s in specs.items())
    sub = "".join("".join(f"<th>{y}</th>" for y in fc_years) + '<th title="Largest monthly change">peak</th>'
                  for _ in specs)
    rows = []
    for reg, rr in regions.items():
        cells = ""
        for k in specs:
            sc = (rr.get("scenarios") or {}).get(k)
            if sc is None:
                cells += f'<td colspan="{len(fc_years) + 1}" class="muted">—</td>'
                continue
            ann = sc["annual"]["delta"]
            cells += "".join(f"<td>{_fmt(ann.get(y, np.nan), 2)}</td>" for y in fc_years)
            d = sc["delta"].dropna().loc[(rr.get("fc_start_range") or (None,))[0]:]
            if len(d) and d.abs().max() >= 0.005:
                at = d.abs().idxmax()
                cells += f'<td>{_fmt(d.loc[at], 2)} <span class="muted small">{_plabel(at, config)}</span></td>'
            else:
                cells += '<td class="muted">0</td>'
        rows.append(f"<tr><td>{_rname(reg)} ({reg})</td>{cells}</tr>")

    crow = []
    for c, r in results.items():
        base = (r.get("fcs") or {}).get("ensemble")
        scen = r.get("scenarios") or {}
        cells = ""
        for k in specs:
            shock = (r.get("scenario_shocks") or {}).get(k) or {}
            if base is None:
                cells += '<td class="muted" title="Headline is no-change: no covariates">—</td>'
            elif not shock:
                cells += '<td class="muted" title="Shocked covariate not among this country&#39;s drivers">0</td>'
            else:
                d = scen[k] - base
                size = ", ".join(f"{v:+.0f}%" for v in shock.values())
                cells += (f'<td>{_fmt(d.loc[d.index.year == fc_years[-1]].mean(), 2)} '
                          f'<span class="muted small">({size})</span></td>')
        crow.append(f"<tr><td>{_cname(c)}</td>{cells}</tr>")

    return ('<p class="small">What the published regional figures would be if one price moved, shown as the '
            'change from the baseline in percentage points. The shock is a permanent step in the <b>level</b> '
            'from the first forecast month: the inflation models see the 12-month change jump for a year and '
            'then fall back once the step drops out of the window, so the effect peaks within the first year. '
            'Same fitted models and ensemble members as the baseline; only the covariate path changes. '
            'Countries whose headline is the no-change forecast, or whose models did not select the shocked '
            'variable, keep their baseline path, so the regional change is what the <i>published median</i> '
            'would move by. The currency shock is one standard deviation of each country&#39;s own 12-month '
            'exchange-rate change (pegged currencies barely move). These are model sensitivities, not '
            'structural pass-through estimates: they only capture what past co-movement in each country implies.</p>'
            '<table class="lb"><thead><tr><th rowspan="2">Region</th>' + head + '</tr><tr>' + sub +
            '</tr></thead><tbody>' + "".join(rows) + '</tbody></table>'
            f'<details class="tech"><summary>By country: change in the {fc_years[-1]} average (pp), '
            'with the size of the shock applied</summary>'
            '<table class="lb"><thead><tr><th>Country</th>'
            + "".join(f'<th>{s.get("label", k)}</th>' for k, s in specs.items()) +
            '</tr></thead><tbody>' + "".join(crow) + '</tbody></table></details>')


def _excluded_label(config):
    """Short label of evaluation.exclude_periods ("2020Q1–2021Q4", "Mar 2020–Jun 2021"),
    or None when nothing is excluded from backtest scoring."""
    spans = (config.get("evaluation") or {}).get("exclude_periods") or []
    if not spans:
        return None
    q = config["target"]["frequency"] == "Q"
    fmt = (lambda t: f"{t.year}Q{t.quarter}") if q else (lambda t: f"{t:%b %Y}")
    return ", ".join(f"{fmt(pd.Timestamp(a))}–{fmt(pd.Timestamp(b))}" for a, b in spans)


def _entry_text(config, what):
    """Method-note wording of the ensemble entry rule (ensemble.rule_members)."""
    e = config.get("ensemble") or {}
    skill, gap = float(e.get("min_skill", 0) or 0), e.get("max_gap_to_best")
    txt = (f"at least {skill:.0%} more accurate than" if skill > 0 else "more accurate than")
    txt += f" a naive benchmark ({what} stays at its latest value)"
    if gap is not None:
        txt += f", within {float(gap):.0%} of the best model,"
    return txt


def _method_html(config, results):
    models = ", ".join(m for m in config["models"] if m not in ("naive_seasonal", "ao_benchmark"))
    freq = "monthly" if config["target"]["frequency"] == "M" else "quarterly"
    what = _what(config)
    if _is_gdp(config):
        models_note = f"({models})"
        target_note = ("<li><b>Target.</b> Quarterly real GDP, seasonally adjusted, modelled as quarter-on-quarter "
                       "growth and reported as year-on-year growth.</li>")
        data_note = ("<li><b>Data.</b> IMF quarterly national accounts (QNEA) and CEPALSTAT, seasonally adjusted; "
                     "IMF comparison: IMF WEO real GDP growth (DataMapper).</li>")
        ranges_note = ""
    else:
        models_note = (f"({models}; target_ar = inflation gliding back to the central-bank target, or for "
                       "dollarised and dollar-pegged economies and Nicaragua to an implied anchor of US / "
                       "international inflation)")
        target_note = ""
        data_note = ("<li><b>Data.</b> CEPALSTAT history plus DDE-Data-Hub (Alphacast) for the latest months; "
                     "IMF comparison: IMF WEO inflation (DataMapper).</li>")
        ranges_note = ("<li><b>Ranges.</b> The shaded band on country charts is a 95% range from the historical "
                       "forecast errors at each horizon.</li>")
    return (
        '<ul class="small">'
        f'<li><b>Country forecasts.</b> Each country is forecast separately ({freq}). Candidate models '
        f'{models_note} are tested on 5 historical forecasting windows, each using only the data '
        'available at the time (covariates included). Only models '
        f'{_entry_text(config, what)} and passing sanity checks (no flat-lining, no '
        'jump away from the latest actual) are averaged into the published forecast. If none qualifies, '
        'the naive forecast is used.'
        + (f' Accuracy scores leave out {_excluded_label(config)} (the COVID shock and rebound).'
           if _excluded_label(config) else '') + '</li>'
        + target_note +
        f'<li><b>Regional figures.</b> Median of the member countries\' forecasts.</li>'
        '<li><b>Drivers.</b> Global covariates (US rates and dollar, oil and food prices, financial stress) '
        'and, where available, the exchange rate and 12-month inflation expectations. Covariates are '
        'projected forward mechanically over the forecast horizon.</li>'
        + ranges_note + data_note +
        '</ul>')


def _country_technical_html(results, config):
    excl_label = _excluded_label(config)
    blocks = []
    for c, r in results.items():
        if r is None:
            continue
        best = r.get("best_model")
        blocks.append(
            f'<details class="tech"><summary>{_cname(c)} <span class="muted small">{c} — best single model: '
            f'{best}</span></summary><div class="grid">'
            f'<div class="panel"><h3>Model leaderboard</h3>{_leaderboard_html(r["leaderboard"], r.get("excluded"), excl_label)}</div>'
            f'<div class="panel"><h3>Drivers (ARIMA coefficient vs random-forest importance)</h3>{_driver_consensus_html(r)}</div>'
            f'<div class="panel"><h3>ARIMA residual diagnostics</h3>{_diagnostics_html(r.get("sarimax"))}'
            f'{_coef_table_html(r.get("sarimax"))}</div></div></details>')
    return "".join(blocks)


# --------------------------------------------------------------------- shell

_CSS = """
:root { --pass:#1e8a4c; --fail:#c0392b; --muted:#6b7280; --bd:#e5e7eb; --bg:#f9fafb; --acc:#1f77b4; }
* { box-sizing: border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
       margin: 0; color: #1f2937; background: #fff; }
#top { padding: 14px 24px; border-bottom: 1px solid var(--bd); position: sticky; top: 0;
       background: #fff; z-index: 10; }
#top h1 { margin: 0; font-size: 18px; }
#top .sub { color: var(--muted); font-size: 13px; }
.layout { display: flex; }
nav.side { width: 190px; padding: 16px; border-right: 1px solid var(--bd); position: sticky;
           top: 56px; height: calc(100vh - 56px); overflow-y: auto; background: var(--bg); flex-shrink: 0; }
nav.side a { display: block; padding: 6px 8px; color: #1f2937; text-decoration: none;
             border-radius: 4px; font-size: 14px; }
nav.side a:hover { background: #eef2ff; }
main { flex: 1; padding: 20px 32px; min-width: 0; max-width: 1200px; }
section { margin-bottom: 36px; }
section > h2 { font-size: 18px; margin: 0 0 4px 0; }
section > p.lead { color: var(--muted); margin: 0 0 12px 0; font-size: 14px; }
.grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; align-items: start; }
.panel { border: 1px solid var(--bd); border-radius: 8px; padding: 14px; background: #fff; min-width: 0; }
.panel h3 { margin: 0 0 8px 0; font-size: 13px; color: var(--muted); text-transform: uppercase; letter-spacing: .4px; }
table.fc { width: 100%; border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums; }
table.fc th, table.fc td { padding: 5px 8px; text-align: right; border-bottom: 1px solid var(--bd); white-space: nowrap; }
table.fc th:first-child, table.fc td:first-child { text-align: left; }
table.fc th { background: #fafbfc; font-weight: 600; }
table.key td.big { font-size: 17px; font-weight: 600; }
th.imf, td.imf { color: #6b7280; }
table.lb, table.coef { width: 100%; border-collapse: collapse; font-size: 13px; }
table.lb th, table.lb td, table.coef th, table.coef td { padding: 6px 8px; text-align: left; border-bottom: 1px solid var(--bd); }
table.lb th, table.coef th { background: #fafbfc; font-weight: 600; }
table.coef caption { text-align: left; padding: 8px 0 4px 0; font-size: 12px; color: var(--muted); text-transform: uppercase; font-weight: 600; }
td.pos, span.pos { color: #b91c1c; } td.neg, span.neg { color: #047857; }
.tools { margin: 8px 0; display: flex; gap: 8px; align-items: center; }
.tools button { font-size: 12px; padding: 4px 10px; border: 1px solid var(--bd); border-radius: 6px;
                background: #fff; cursor: pointer; }
.tools button:hover { background: #eef2ff; }
.copied { font-size: 12px; color: var(--pass); }
details.country, details.tech, details.annex { border: 1px solid var(--bd); border-radius: 8px;
       padding: 10px 14px; margin-bottom: 8px; background: #fff; }
details > summary { cursor: pointer; font-size: 15px; }
details.annex > summary { font-size: 16px; font-weight: 600; }
.sumvals { float: right; color: #374151; font-size: 14px; }
.kpi-row { display: flex; gap: 12px; margin: 12px 0; }
.kpi { flex: 1; padding: 10px 14px; border: 1px solid var(--bd); border-radius: 8px; background: #fafbfc; }
.kpi-year { font-size: 12px; color: var(--muted); text-transform: uppercase; }
.kpi-val  { font-size: 24px; font-weight: 600; line-height: 1.25; }
.kpi-imf  { font-size: 12px; color: #6b7280; }
.chip-row { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
.chip { padding: 4px 10px; border-radius: 12px; font-size: 12px; border: 1px solid transparent; cursor: help; }
.chip-pass { background: #d1fae5; color: var(--pass); } .chip-fail { background: #fee2e2; color: var(--fail); }
.chip-na { background: #f3f4f6; color: var(--muted); }
.good { color: var(--pass); font-weight: 600; } .bad { color: var(--fail); font-weight: 600; }
.meta { font-size: 12px; color: var(--muted); }
.muted { color: var(--muted); } .small, .muted.small { font-size: 12px; }
.bar { display: inline-block; height: 8px; background: #93c5fd; border-radius: 2px; vertical-align: middle; margin-left: 4px; }
.scroll { overflow-x: auto; }
table.grid-t td, table.grid-t th { text-align: center; }
.annex-body > h3 { font-size: 15px; margin: 22px 0 8px 0; }
.badge { display: inline-block; padding: 1px 8px; border-radius: 10px; font-size: 12px; font-weight: 600; border: 1px solid; white-space: nowrap; cursor: help; }
.trustbox { margin-top: 12px; padding: 10px 14px; background: #f8fafc; border: 1px solid var(--bd); border-radius: 8px; font-size: 13px; line-height: 1.6; }
.trustcounts { margin-top: 6px; }
ul.summary { margin: 4px 0 6px 0; padding-left: 20px; font-size: 15px; line-height: 1.6; }
ul.summary li { margin-bottom: 6px; }
ul.summary ul.sub { margin: 2px 0 2px 0; padding-left: 18px; font-size: 14px; list-style: circle; }
ul.summary ul.sub li { margin-bottom: 2px; }
"""

_JS = """
function tableRows(id) {
  return Array.from(document.getElementById(id).rows).map(function (tr) {
    return Array.from(tr.cells).map(function (td) { return td.innerText.replace(/\\s+/g, ' ').trim(); });
  });
}
function flash(id, msg) { var el = document.getElementById(id + '_msg'); if (el) { el.textContent = msg; setTimeout(function () { el.textContent = ''; }, 2000); } }
function copyTable(id) {
  var tsv = tableRows(id).map(function (r) { return r.join('\\t'); }).join('\\n');
  var done = function () { flash(id, 'Copied, paste into Excel'); };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(tsv).then(done, function () { legacyCopy(tsv); done(); });
  } else { legacyCopy(tsv); done(); }
}
function legacyCopy(text) {
  var ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta);
  ta.select(); document.execCommand('copy'); document.body.removeChild(ta);
}
function downloadCSV(id, name) {
  var csv = tableRows(id).map(function (r) {
    return r.map(function (v) { return /[",\\n]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; }).join(',');
  }).join('\\r\\n');
  var blob = new Blob(['\\ufeff' + csv], {type: 'text/csv;charset=utf-8'});
  var a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name;
  document.body.appendChild(a); a.click(); document.body.removeChild(a);
}
document.addEventListener('DOMContentLoaded', function () {
  document.querySelectorAll('details').forEach(function (d) {
    d.addEventListener('toggle', function () {
      if (d.open && window.Plotly) d.querySelectorAll('.js-plotly-plot').forEach(function (p) { Plotly.Plots.resize(p); });
    });
  });
});
"""


def build_html_report(results, config, output_path, region_results=None, weo=None, stale=None,
                      weo_eop=None):
    """One HTML file, ordered for a reader: key regional figures and charts first,
    country summaries next, everything technical in a collapsed annex."""
    results = {c: r for c, r in results.items() if r is not None}
    region_results = region_results or {}
    _ensure_last_observed(region_results, results)
    regions = _distinct_regions(region_results)
    years = _forecast_years(results, config)
    targets = (config.get("country_target") or config.get("inflation_target") or {})
    exclude = list((config.get("report") or {}).get("exclude_from_charts") or [])
    metric = _metric(config)
    gdp = _is_gdp(config)

    latest = [(_observed(r).index[-1]) for r in results.values() if len(_observed(r))]
    data_through = _plabel(pd.Series(latest).mode().iloc[0], config) if latest else "—"
    drivers_title = "Growth drivers" if gdp else "Inflation drivers"
    scenarios_annex = "" if gdp else (
        '<details class="annex"><summary>F. Scenarios: oil and exchange-rate shocks</summary>'
        f'<div class="annex-body">{_scenarios_html(results, regions, config, years)}</div></details>')

    nav = "".join(f'<a href="#{a}">{t}</a>' for a, t in [
        ("summary", "Summary"), ("key", "Key figures"), ("regional", "Regional outlook"), ("regional-table", "Regional forecast table"),
        ("countries", "Countries vs IMF"), ("details", "Country details"), ("annex", "Annex")])

    html = f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{metric} — forecast report</title>
<script>{get_plotlyjs()}</script>
<script>{_JS}</script>
<style>{_CSS}</style>
</head>
<body>
<header id="top">
  <h1>{metric} — forecast report</h1>
  <div class="sub">{len(results)} countries · data through {data_through} (most countries) ·
    forecast to {_plabel(pd.Timestamp(config["parameters"].get("forecast_end", "2027-12-01")), config)} ·
    generated {pd.Timestamp.now():%Y-%m-%d %H:%M}</div>
  {_stale_note(stale, config)}
</header>
<div class="layout">
<nav class="side">{nav}</nav>
<main>
  <section id="summary">
    <h2>Summary</h2>
    {_summary_html(results, regions, config, weo, years)}
  </section>
  <section id="key">
    <h2>Key figures</h2>
    <p class="lead">Regional {"growth" if gdp else "inflation"} forecasts, calendar-year averages.</p>
    {_key_figures_html(regions, config, weo, years, results)}
    {_trust_box_html(results, regions, config)}
  </section>
  <section id="regional">
    <h2>Regional outlook</h2>
    <p class="lead">Each region is on its own scale; exact figures are in the table above.</p>
    {_regional_chart_html(regions, config, results, weo, years, weo_eop)}
  </section>
  <section id="regional-table">
    <details class="annex"><summary>Regional forecast by {"quarter" if gdp else "month"} (table: forecast periods only, with Copy for Excel / Download CSV)</summary><div class="annex-body">
    {_regional_periodic_table_html(regions, config)}
    </div></details>
  </section>
  <section id="countries">
    <h2>Countries: our forecast vs the IMF</h2>
    <p class="lead">Each row is a country, ranked from closest to the IMF to furthest; the line shows the gap.</p>
    {_country_overview_chart_html(results, config, weo, years, exclude)}
  </section>
  <section id="details">
    <h2>Country details</h2>
    <p class="lead">Click a country for its chart and headline figures.</p>
    {_country_details_html(results, config, weo, years, targets)}
  </section>
  <section id="annex">
    <h2>Annex</h2>
    <details class="annex"><summary>A. Country figures (table)</summary><div class="annex-body">
      {_country_figures_table_html(results, config, weo, years, targets)}</div></details>
    <details class="annex"><summary>B. {drivers_title}</summary><div class="annex-body">
      <h3>Drivers by country</h3>{_drivers_by_country_html(results, config)}
      <h3>By region</h3>{_drivers_section_html(results, regions, config)}
      <details class="tech"><summary>Full detail: every driver × every country (signs and significance)</summary>
        {_driver_grid_html(results, config)}</details></div></details>
    <details class="annex"><summary>C. Regional benchmark and comparison with CEPAL's published medians</summary>
      <div class="annex-body">{_benchmark_html(region_results, config)}</div></details>
    <details class="annex"><summary>D. Method and data</summary><div class="annex-body">
      {_method_html(config, results)}</div></details>
    <details class="annex"><summary>E. Country technical detail (models, drivers, diagnostics)</summary>
      <div class="annex-body">{_country_technical_html(results, config)}</div></details>
    {scenarios_annex}
  </section>
</main>
</div>
</body>
</html>'''

    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html)
    return output_path



# ---------------------------------------------------------------------- Excel

def build_excel_dump(results, config, output_path, region_results=None):
    """
    Consolidated cross-country data dump.

    Three sheets:
      - leaderboard:  every model x country with all metrics
      - forecasts:    long-format monthly forecasts for every model
      - diagnostics:  one row per country with SARIMAX diagnostics
    """
    lb_rows, fc_rows, diag_rows = [], [], []

    for c, r in results.items():
        if r is None:
            continue

        lb = r["leaderboard"]
        for name, row in lb.iterrows():
            lb_rows.append({
                "country": c,
                "model":   name,
                "rmse":    row.get("rmse_yoy_pp"),
                "mae":     row.get("mae_yoy_pp"),
                "rmse_incl_2020_21": row.get("rmse_all_pp"),
                "theil_u2":    row.get("theil_u2"),
                "skill_score": row.get("skill_score"),
                "dm_pvalue":   row.get("dm_pvalue"),
            })

        for name, fc in r["fcs"].items():
            for date, value in fc.items():
                fc_rows.append({
                    "country": c,
                    "model":   name,
                    "date":    date,
                    "value":   value,
                })

        diag = r.get("sarimax") or {}
        diag_rows.append({
            "country":      c,
            "best_model":   r["best_model"],
            "sarimax_order": diag.get("order"),
            "n":            diag.get("n"),
            "aic":          diag.get("aic"),
            "bic":          diag.get("bic"),
            "converged":    diag.get("converged"),
            "lb_pvalue":    diag.get("lb_pvalue"),
            "jb_pvalue":    diag.get("jb_pvalue"),
            "arch_pvalue":  diag.get("arch_pvalue"),
        })

    # Regional lines (published bottom-up + direct benchmark) and the benchmark backtest.
    reg_rows, sel_rows = [], []
    for reg, rr in (region_results or {}).items():
        for kind, key in (("bottom_up", "median"), ("direct", "median_direct")):
            s = rr.get(key)
            if s is None:
                continue
            reg_rows += [{"region": reg, "line": kind, "date": d, "value": v}
                         for d, v in s.items()]
        bt = rr.get("backtest") or {}
        md = rr.get("md_check") or {}
        sel_rows.append({
            "region": reg,
            "rmse_bottom_up": bt.get("rmse_bottom_up"), "rmse_direct": bt.get("rmse_direct"),
            "rmse_naive": bt.get("rmse_naive"), "dm_pvalue": bt.get("dm_pvalue"),
            "rmse_bottom_up_incl_2020_21": bt.get("rmse_bottom_up_all"),
            "rmse_direct_incl_2020_21": bt.get("rmse_direct_all"),
            "rmse_naive_incl_2020_21": bt.get("rmse_naive_all"),
            "n_origins": bt.get("n_origins"), "horizon": bt.get("horizon"),
            "direct_models": ", ".join(rr.get("direct_models") or []),
            "md_max_abs_diff_24m": md.get("max_abs_diff_24m"),
            "md_last_published": md.get("last_published"),
            "note": bt.get("error"),
        })

    # Scenarios (CPI): monthly paths and their change from the baseline, regional
    # (published-median basis) and by country.
    scen_rows = []
    for reg, rr in (region_results or {}).items():
        start = (rr.get("fc_start_range") or (None,))[0]
        for k, sc in (rr.get("scenarios") or {}).items():
            d_fc = sc["delta"].dropna().loc[start:]
            scen_rows += [{"level": "region", "name": reg, "scenario": k, "date": d,
                           "value": sc["median"].get(d), "delta_pp": v} for d, v in d_fc.items()]
    for c, r in results.items():
        base = ((r or {}).get("fcs") or {}).get("ensemble")
        for k, s in ((r or {}).get("scenarios") or {}).items():
            scen_rows += [{"level": "country", "name": c, "scenario": k, "date": d,
                           "value": v, "delta_pp": v - base.get(d)} for d, v in s.items()]

    with pd.ExcelWriter(output_path, engine="openpyxl") as xl:
        pd.DataFrame(lb_rows).to_excel(xl, sheet_name="leaderboard", index=False)
        pd.DataFrame(fc_rows).to_excel(xl, sheet_name="forecasts", index=False)
        pd.DataFrame(diag_rows).to_excel(xl, sheet_name="diagnostics", index=False)
        if sel_rows:
            pd.DataFrame(sel_rows).to_excel(xl, sheet_name="regional_benchmark", index=False)
            pd.DataFrame(reg_rows).to_excel(xl, sheet_name="regional_lines", index=False)
        if scen_rows:
            pd.DataFrame(scen_rows).to_excel(xl, sheet_name="scenarios", index=False)

    return output_path


# ------------------------------------------------- readable Excel workbook

def build_forecast_tables(results, config, output_path, region_results=None, weo=None):
    """forecast_tables.xlsx: the report's numbers as clean tables for analysis.
    (forecasts.xlsx remains the raw technical dump.)"""
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    results = {c: r for c, r in results.items() if r is not None}
    _ensure_last_observed(region_results or {}, results)
    regions = _distinct_regions(region_results or {})
    years = _forecast_years(results, config)
    targets = (config.get("country_target") or config.get("inflation_target") or {})
    per = "Quarter" if config["target"]["frequency"] == "Q" else "Month"

    # Regional annual
    ra = []
    for reg, rr in regions.items():
        lo = _region_last_observed(rr)
        line = rr.get("median")
        tier, skill, why = _region_trust(rr, results, config)
        row = {"Region code": reg, "Region": _rname(reg), "Countries": len(rr.get("countries", [])),
               "Reliability": TRUST_STYLE[tier][1], "Backtest gain vs no-change": skill,
               "Reliability detail": why,
               "Latest actual period": _plabel(lo, config),
               "Latest actual": line.get(lo) if line is not None and lo in line.index else np.nan}
        ann = rr.get("annual")
        for y in years:
            row[str(y)] = ann.loc[y, "median"] if ann is not None and y in ann.index else np.nan
        for y in years:
            row[f"IMF {y}"] = _region_imf(weo, rr.get("countries", []), y)
        ra.append(row)
    # Regional periodic (forecast only)
    rp = {}
    for reg, rr in regions.items():
        s, lo = rr.get("median"), _region_last_observed(rr)
        if s is not None and lo is not None:
            rp[reg] = s[s.index > lo]
    rp = pd.DataFrame(rp).sort_index()
    rp.insert(0, per, [_plabel(d, config) for d in rp.index])
    # Country annual
    ca = []
    for c, r in results.items():
        obs = _observed(r)
        tier, skill, why = _country_trust(c, r, config)
        row = {"ISO": c, "Country": _cname(c), "Reliability": TRUST_STYLE[tier][1],
               "Backtest gain vs no-change": skill, "Reliability detail": why,
               "Latest actual period": _plabel(obs.index[-1] if len(obs) else None, config),
               "Latest actual": float(obs.iloc[-1]) if len(obs) else np.nan}
        for y in years:
            row[str(y)] = _annual_value(r, y)
        for y in years:
            row[f"IMF {y}"] = _imf(weo, c, y)
        for y in years:
            row[f"Gap vs IMF {y}"] = row[str(y)] - row[f"IMF {y}"]
        rv, rl = _reference(config, c)
        row["Target / anchor" if not _is_gdp(config) else "Potential"] = rv if rv is not None else np.nan
        row["Reference type"] = rl or ""
        row["Forecast method"] = _method_note(r)
        ca.append(row)
    # Country periodic (headline only)
    cp = pd.DataFrame({c: _headline_fc(r) for c, r in results.items() if _headline_fc(r) is not None}).sort_index()
    cp.insert(0, per, [_plabel(d, config) for d in cp.index])

    latest = [(_observed(r).index[-1]) for r in results.values() if len(_observed(r))]
    notes = pd.DataFrame({"Item": [
        "Variable", "Generated", "Data through (most countries)", "Forecast to",
        "Regional figure", "Annual figures", "Country forecast", "IMF", "Source workbook"], "Value": [
        _metric(config), f"{pd.Timestamp.now():%Y-%m-%d %H:%M}",
        _plabel(pd.Series(latest).mode().iloc[0], config) if latest else "—",
        _plabel(pd.Timestamp(config["parameters"].get("forecast_end", "2027-12-01")), config),
        "Median of the member countries' headline forecasts (bottom-up)",
        "Calendar-year average YoY: actual periods where reported, forecast after",
        "Average of the models that beat a naive benchmark; naive if none did",
        "IMF World Economic Outlook (DataMapper); regional = median of member countries",
        "forecasts.xlsx in the same folder holds every model's forecasts and metrics"]})

    import html as _html
    bullets = [_html.unescape(re.sub(r"<[^>]+>", "", b)) for b in _summary_bullets(results, regions, config, weo, years)]
    summary = pd.DataFrame({"Summary": bullets})
    sheets = [("Summary", summary), ("Regional annual", pd.DataFrame(ra)), (f"Regional {per.lower()}ly", rp),
              ("Country annual", pd.DataFrame(ca)), (f"Country {per.lower()}ly", cp), ("Notes", notes)]
    with pd.ExcelWriter(output_path, engine="openpyxl") as xl:
        for name, df in sheets:
            df.to_excel(xl, sheet_name=name, index=False)
            ws = xl.sheets[name]
            for cell in ws[1]:
                cell.font = Font(bold=True)
                cell.fill = PatternFill("solid", fgColor="E5E7EB")
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.freeze_panes = "C2" if name in ("Regional annual", "Country annual") else "B2"
            for j, col in enumerate(df.columns, start=1):
                width = max([len(str(col))] + [len(str(v)) for v in df[col].head(50)]) + 2
                ws.column_dimensions[get_column_letter(j)].width = min(max(width, 8), 60)
                if pd.api.types.is_float_dtype(df[col]):
                    for row in ws.iter_rows(min_row=2, min_col=j, max_col=j):
                        for cell in row:
                            cell.number_format = "0.00"
    return output_path
