"""Single-page HTML report builder with sidebar nav and per-country sections."""
import pandas as pd
import numpy as np
from plotly.offline import get_plotlyjs

from src.metrics import bootstrap_ci
from src.output import plot_country_diagnostic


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
    """The one forecast we show: the average of every model that beat naive_seasonal
    and passed the degeneracy/deflation checks (ensemble.py builds this as "ensemble"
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

def _leaderboard_html(leaderboard, excluded=None):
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
            f"<td>{skill_html}</td>"
            f"<td>{dm_html}</td></tr>"
        )

    return (
        '<table class="lb"><thead><tr>'
        '<th>Model</th><th>RMSE</th>'
        '<th title="1 - RMSE_model/RMSE_naive, as a percent. Positive means model beats naive seasonal.">Skill</th>'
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


def _annual_cards_html(r, weo_country=None):
    annual = r.get("annual")
    if annual is None:
        return ""
    headline = _headline_name(r)
    cards = []
    for yr in (2025, 2026, 2027):
        hd_row = annual.loc[headline] if headline in annual.index else None
        v = hd_row.get(yr) if hd_row is not None else None
        imf_v = (weo_country or {}).get(yr)
        imf_line = (
            f'<div class="kpi-imf">IMF WEO: {_fmt(imf_v, 1)}%</div>'
            if imf_v is not None else ""
        )
        cards.append(
            f'<div class="kpi"><div class="kpi-year">{yr}</div>'
            f'<div class="kpi-val">{_fmt(v, 2)}%</div>'
            f'<div class="kpi-sub">avg YoY ({headline})</div>'
            f'{imf_line}</div>'
        )
    return f'<div class="kpi-row">{"".join(cards)}</div>'


def _forecast_values_html(r):
    """Best-model and ensemble monthly forecasts."""
    best = r["best_model"]
    display = _display_fcs(r)
    best_fc = display.get(best)
    ens_fc  = display.get("ensemble")

    if best_fc is None:
        return '<p class="muted">No forecast available.</p>'

    rows = []
    for i, d in enumerate(best_fc.index):
        b = best_fc.iloc[i]
        if ens_fc is not None:
            e = ens_fc.iloc[i] if i < len(ens_fc) else np.nan
            ens_cell = f"<td>{_fmt(e)}</td>"
        else:
            ens_cell = '<td class="muted">—</td>'
        rows.append(f"<tr><td>{d:%Y-%m}</td><td>{_fmt(b)}</td>{ens_cell}</tr>")

    header = (
        f'<tr><th>Month</th><th>Best ({best})</th><th>Ensemble</th></tr>'
    )
    return f'<table class="fc"><thead>{header}</thead><tbody>{"".join(rows)}</tbody></table>'


def _chart_html(r, target_lbl, target_value=None):
    """Render the forecast chart with 95% CI bands and optional inflation target."""
    import plotly.graph_objects as go

    fig = plot_country_diagnostic(
        target_lbl,
        r["country"],
        r["history"],
        r["fcs"],
        r["best_model"],
        log_gdp=r.get("log_gdp"),
        ensemble_key="ensemble",
        history_months=36,
        errors_by_h=r.get("errors_by_h"),
    )

    if target_value is not None:
        label = "target" if target_lbl == "cpi_yoy" else "potential"
        fig.add_hline(y=target_value, line=dict(color="#1e8a4c", width=1.2, dash="dot"),
                      annotation_text=f"{label} {target_value:.1f}%",
                      annotation_position="bottom right",
                      annotation_font=dict(color="#1e8a4c", size=10))

    fig.update_layout(height=400, width=None, autosize=True,
                      margin=dict(t=50, b=30, l=50, r=20))
    return fig.to_html(include_plotlyjs=False, full_html=False, div_id=f"chart_{r['country']}")


def _country_section_html(r, target_lbl, target_value=None, weo=None):
    c = r["country"]
    headline = _headline_name(r)
    members = r.get("ensemble_members", [])
    if headline == "ensemble" and len(members) > 1:
        subtitle = f"Forecast: <b>ensemble</b> of {', '.join(members)}"
    elif headline == "ensemble" and members:
        subtitle = f"Forecast: <b>{members[0]}</b>"
    else:
        subtitle = f"Forecast: <b>naive_seasonal</b> (no model beat naive)"

    return f'''
<section id="{c}" class="country">
  <h2>{c} <span class="subtitle">{subtitle}</span></h2>
  {_annual_cards_html(r, weo_country=(weo or {}).get(c))}
  <div class="grid">
    <div class="col">
      <div class="panel"><h3>Forecast</h3>{_chart_html(r, target_lbl, target_value)}</div>
      <div class="panel"><h3>Forecast values</h3>{_forecast_values_html(r)}</div>
    </div>
    <div class="col">
      <div class="panel"><h3>Model leaderboard</h3>{_leaderboard_html(r["leaderboard"], r.get("excluded"))}</div>
      <div class="panel"><h3>Drivers — SARIMAX coef vs RandomForest importance</h3>{_driver_consensus_html(r)}</div>
      <div class="panel"><h3>Residual diagnostics (SARIMAX only)</h3>{_diagnostics_html(r.get("sarimax"))}</div>
    </div>
  </div>
  <p class="totop"><a href="#top">↑ back to top</a></p>
</section>
'''


# --------------------------------------------------------------------- shell

_CSS = """
:root { --pass:#1e8a4c; --fail:#c0392b; --muted:#6b7280; --bd:#e5e7eb; --bg:#f9fafb; }
* { box-sizing: border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
       margin: 0; color: #1f2937; background: #fff; }
#top { padding: 16px 24px; border-bottom: 1px solid var(--bd);
       position: sticky; top: 0; background: #fff; z-index: 10; }
#top h1 { margin: 0; font-size: 18px; }
#top .sub { color: var(--muted); font-size: 13px; }
.layout { display: flex; }
nav.side { width: 200px; padding: 16px; border-right: 1px solid var(--bd);
           position: sticky; top: 56px; height: calc(100vh - 56px); overflow-y: auto;
           background: var(--bg); }
nav.side h4 { margin: 0 0 8px 0; font-size: 12px; text-transform: uppercase;
              color: var(--muted); letter-spacing: 0.5px; }
nav.side a { display: block; padding: 6px 8px; color: #1f2937; text-decoration: none;
             border-radius: 4px; font-size: 14px; }
nav.side a:hover { background: #eef2ff; }
main { flex: 1; padding: 24px 32px; min-width: 0; }
section.country { padding-bottom: 32px; border-bottom: 1px solid var(--bd); margin-bottom: 32px; }
section.country h2 { margin: 0 0 12px 0; font-size: 22px; }
.subtitle { color: var(--muted); font-size: 14px; font-weight: 400; }
.grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; align-items: start; }
.col  { display: flex; flex-direction: column; gap: 16px; min-width: 0; }
.panel { border: 1px solid var(--bd); border-radius: 8px; padding: 14px; background: #fff; min-width: 0; }
.panel h3 { margin: 0 0 10px 0; font-size: 14px; color: var(--muted);
            text-transform: uppercase; letter-spacing: 0.4px; }
table.fc { width: 100%; border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums; }
table.fc th, table.fc td { padding: 4px 8px; text-align: right; border-bottom: 1px solid var(--bd); }
table.fc th:first-child, table.fc td:first-child { text-align: left; }
table.fc th { background: #fafbfc; font-weight: 600; }
.kpi-row { display: flex; gap: 12px; margin-bottom: 16px; }
.kpi { flex: 1; padding: 12px 16px; border: 1px solid var(--bd); border-radius: 8px;
       background: #fafbfc; }
.kpi-year { font-size: 12px; color: var(--muted); text-transform: uppercase; }
.kpi-val  { font-size: 28px; font-weight: 600; line-height: 1.2; }
.kpi-sub  { font-size: 11px; color: var(--muted); }
.kpi-imf  { font-size: 11px; color: #888; margin-top: 3px; border-top: 1px solid #e8e8e8; padding-top: 3px; }
table.lb, table.coef { width: 100%; border-collapse: collapse; font-size: 13px; }
table.lb th, table.lb td, table.coef th, table.coef td {
    padding: 6px 8px; text-align: left; border-bottom: 1px solid var(--bd); }
table.lb th, table.coef th { background: #fafbfc; font-weight: 600; }
table.coef caption { text-align: left; padding: 8px 0 4px 0; font-size: 12px;
                     color: var(--muted); text-transform: uppercase; font-weight: 600; }
.good { color: var(--pass); font-weight: 600; }
.bad  { color: var(--fail); font-weight: 600; }
.chip-row { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
.chip { padding: 4px 10px; border-radius: 12px; font-size: 12px; font-weight: 500;
        border: 1px solid transparent; cursor: help; }
.chip-pass { background: #d1fae5; color: var(--pass); border-color: #a7f3d0; }
.chip-fail { background: #fee2e2; color: var(--fail); border-color: #fecaca; }
.chip-na   { background: #f3f4f6; color: var(--muted); border-color: var(--bd); }
.meta { font-size: 12px; color: var(--muted); margin: 4px 0 0 0; }
.muted { color: var(--muted); }
.muted.small, .small { font-size: 11px; }
.narrative { font-size: 14px; line-height: 1.55; padding: 12px 14px; margin: 0 0 16px 0;
             background: #f0f9ff; border-left: 3px solid #1f77b4; border-radius: 4px; }
section.exec { padding-bottom: 32px; margin-bottom: 32px; border-bottom: 2px solid var(--bd); }
section.exec h2 { margin: 0 0 12px 0; font-size: 18px; }
table.exec-table td a { color: #1f77b4; text-decoration: none; }
table.exec-table td a:hover { text-decoration: underline; }
.bar { display: inline-block; height: 8px; background: #93c5fd; border-radius: 2px;
       vertical-align: middle; margin-left: 4px; }
.totop { margin-top: 16px; font-size: 12px; }
.totop a { color: var(--muted); text-decoration: none; }
.totop a:hover { color: #1f2937; }
"""


def _weo_comparison_chart_html(results, weo, target_lbl):
    """Grouped bar chart: our annual forecast vs IMF WEO, for 2026 and 2027.
    Replaces a wall-of-numbers table with something scannable at a glance."""
    if not weo:
        return ""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    rows = []
    for c in sorted(results.keys()):
        r = results.get(c)
        if r is None:
            continue
        headline = _headline_name(r)
        hd_fc = _display_fcs(r).get(headline)
        if hd_fc is None:
            continue
        weo_c = weo.get(c, {})
        ours_26 = _annual_avg(r.get("history"), hd_fc, 2026)
        ours_27 = _annual_avg(r.get("history"), hd_fc, 2027)
        weo_26, weo_27 = weo_c.get(2026), weo_c.get(2027)
        if ours_26 is None and ours_27 is None:
            continue
        rows.append((c, ours_26, weo_26, ours_27, weo_27))

    if not rows:
        return ""

    codes   = [x[0] for x in rows]
    ours_26 = [x[1] for x in rows]
    weo_26  = [x[2] for x in rows]
    ours_27 = [x[3] for x in rows]
    weo_27  = [x[4] for x in rows]

    fig = make_subplots(rows=2, cols=1, subplot_titles=("2026", "2027"), vertical_spacing=0.15)
    fig.add_trace(go.Bar(x=codes, y=ours_26, name="Our forecast", marker_color="#2c3e50",
                          legendgroup="ours", showlegend=True), row=1, col=1)
    fig.add_trace(go.Bar(x=codes, y=weo_26, name="IMF WEO", marker_color="#95a5a6",
                          legendgroup="weo", showlegend=True), row=1, col=1)
    fig.add_trace(go.Bar(x=codes, y=ours_27, name="Our forecast", marker_color="#2c3e50",
                          legendgroup="ours", showlegend=False), row=2, col=1)
    fig.add_trace(go.Bar(x=codes, y=weo_27, name="IMF WEO", marker_color="#95a5a6",
                          legendgroup="weo", showlegend=False), row=2, col=1)
    fig.update_layout(height=620, barmode="group", template="plotly_white",
                       margin=dict(l=40, r=20, t=40, b=40),
                       legend=dict(orientation="h", y=1.06))
    fig.update_yaxes(title_text="CPI YoY %", row=1, col=1)
    fig.update_yaxes(title_text="CPI YoY %", row=2, col=1)

    chart = fig.to_html(include_plotlyjs=False, full_html=False, div_id="weo_comparison_chart")
    return f'<div class="panel" style="grid-column:1/-1"><h3>Our forecast vs IMF WEO</h3>{chart}</div>'


def _annual_avg(history, fc, year):
    """Mean of actual+forecast values falling in `year` (actual takes precedence)."""
    parts = [s for s in (history, fc) if s is not None and len(s) > 0]
    if not parts:
        return None
    combined = pd.concat(parts)
    combined = combined[~combined.index.duplicated(keep="first")]
    vals = combined[combined.index.year == year]
    return float(vals.mean()) if len(vals) > 0 else None


def _executive_summary_html(results, targets, target_lbl, weo=None):
    """One-row-per-country table: headline forecast + annual values vs IMF WEO + flags."""
    metric = "CPI YoY" if target_lbl == "cpi_yoy" else "GDP YoY"
    rows = []
    for c, r in results.items():
        if r is None:
            continue
        headline = _headline_name(r)
        hd_fc = _display_fcs(r).get(headline)
        if hd_fc is None:
            continue

        lb = r["leaderboard"]
        skill = lb["skill_score"].get(headline, np.nan) if "skill_score" in lb.columns else np.nan
        skill_html = (f'<span class="{"good" if skill > 0 else "bad"}">{skill*100:+.0f}%</span>'
                      if isinstance(skill, (int, float)) and not np.isnan(skill) else "—")

        # Compact diagnostic flags
        diag = r.get("sarimax") or {}
        bad_flags = []
        if diag.get("converged") is False: bad_flags.append("conv")
        if diag.get("jb_pvalue") is not None and diag["jb_pvalue"] < 0.05: bad_flags.append("JB")
        if diag.get("arch_pvalue") is not None and diag["arch_pvalue"] < 0.05: bad_flags.append("ARCH")
        flag_html = (f'<span class="bad small">{", ".join(bad_flags)}</span>'
                     if bad_flags else '<span class="good small">clean</span>')

        # Our annual averages (actual+forecast blend) next to IMF WEO, same years
        weo_c = (weo or {}).get(c, {})
        history = r.get("history")
        annual_cells = ""
        for yr in (2025, 2026, 2027):
            ours = _annual_avg(history, hd_fc, yr)
            imf  = weo_c.get(yr)
            ours_html = f'{ours:.1f}%' if ours is not None else '—'
            imf_html  = f'<span class="muted small">WEO {imf:.1f}%</span>' if imf is not None else ''
            annual_cells += f'<td>{ours_html} {imf_html}</td>'

        rows.append(
            f'<tr><td><a href="#{c}"><b>{c}</b></a></td>'
            f'<td>{headline}</td>'
            f'{annual_cells}'
            f'<td>{skill_html}</td>'
            f'<td>{flag_html}</td></tr>'
        )

    return f'''
<section class="exec" id="exec">
  <h2>Country summary — {metric} forecasts</h2>
  <table class="lb exec-table">
    <thead><tr>
      <th>Country</th><th>Headline</th>
      <th title="Our annual average forecast, with IMF WEO underneath for comparison">2025</th>
      <th title="Our annual average forecast, with IMF WEO underneath for comparison">2026</th>
      <th title="Our annual average forecast, with IMF WEO underneath for comparison">2027</th>
      <th title="1 - RMSE_model/RMSE_naive. >0 means model beats naive seasonal.">Skill</th>
      <th title="Compact red-flag indicator: conv = convergence failure, JB = non-normal residuals, ARCH = volatility clustering">Diagnostics</th>
    </tr></thead>
    <tbody>{"".join(rows)}</tbody>
  </table>
</section>
'''


def _regional_section_html(region_results, target_lbl, weo=None):
    """Top-of-report summary: cross-country MEDIAN forecast per region.

    Returns (section_html, nav_link_html).  Empty strings if no regions.
    """
    if not region_results:
        return "", ""
    import plotly.graph_objects as go

    metric = "GDP YoY (%)" if target_lbl == "gdp_yoy" else "CPI YoY (%)"

    series_by_region = {reg: rr["median"] for reg, rr in region_results.items()
                        if rr.get("median") is not None and len(rr["median"])}
    if not series_by_region:
        return "", ""

    # Forecast years are derived from the data, never hardcoded.
    years = sorted({int(y) for rr in region_results.values()
                    for y in rr["annual"].index})
    head_years = "".join(f"<th>{y}</th>" for y in years)

    rows = []
    for reg, rr in region_results.items():
        ann = rr["annual"]
        cells = ""
        for y in years:
            if y in ann.index:
                med, n_y = ann.loc[y, "median"], int(ann.loc[y, "n"])
                cells += f'<td title="{n_y} countries">{_fmt(med, 2)}</td>'
            else:
                cells += '<td class="muted">—</td>'
        n = len(rr["countries"])
        n_naive = sum(1 for mk in rr.get("model_used", {}).values()
                      if mk == "naive_seasonal")
        note = f' <span class="muted small">{n_naive} naive</span>' if n_naive else ""
        rows.append(f'<tr><td><b>{reg}</b>{note}</td><td>{n}</td>{cells}</tr>')

        # IMF WEO regional median row
        if weo:
            imf_cells = ""
            for y in years:
                country_vals = [
                    weo[c][y] for c in rr["countries"]
                    if c in weo and y in weo[c]
                ]
                if country_vals:
                    imf_med = float(np.median(country_vals))
                    imf_n   = len(country_vals)
                    imf_cells += f'<td title="IMF WEO median of {imf_n} countries" style="color:#777;font-size:12px">{_fmt(imf_med, 1)}</td>'
                else:
                    imf_cells += '<td class="muted">—</td>'
            rows.append(
                f'<tr style="background:#f9f9f9">'
                f'<td style="color:#777;padding-left:16px;font-size:12px">└ IMF WEO</td>'
                f'<td class="muted" style="font-size:12px">{len(country_vals) if country_vals else "—"}</td>'
                f'{imf_cells}</tr>'
            )
    table = (
        '<table class="lb"><thead><tr><th>Region</th>'
        '<th title="countries contributing a forecast">n</th>'
        f'{head_years}</tr></thead><tbody>{"".join(rows)}</tbody></table>'
    )

    fig = go.Figure()
    for reg, s in series_by_region.items():
        fig.add_trace(go.Scatter(x=s.index, y=s.values, name=reg,
                                 mode="lines+markers", marker=dict(size=5)))
    fig.add_hline(y=0, line=dict(color="gray", width=0.5))

    # Shade the ragged transition zone where the regional panel mixes actual
    # data (countries still reporting) and forecast (countries whose data has
    # ended) — countries' last-actual dates span ~Dec-Mar, not a single cutover.
    starts = [rr["fc_start_range"] for rr in region_results.values() if rr.get("fc_start_range")]
    if starts:
        zone_lo = min(s for s, _ in starts)
        zone_hi = max(e for _, e in starts)
        fig.add_vrect(x0=zone_lo, x1=zone_hi, fillcolor="gray", opacity=0.08, line_width=0,
                      annotation_text="actual → forecast transition", annotation_position="top left",
                      annotation_font=dict(size=10, color="#888"))

    fig.update_layout(height=380, autosize=True, template="plotly_white",
                      hovermode="x unified", margin=dict(t=40, b=30, l=50, r=20),
                      legend=dict(orientation="h", y=1.14, x=0.5, xanchor="center"),
                      yaxis_title=metric)
    chart = fig.to_html(include_plotlyjs=False, full_html=False, div_id="regional_chart")

    # Regional driver consensus panels
    def _signal_cell(d):
        """Raw-stat direction + significance cells (coef avg, sig fraction)."""
        coef  = d["sx_avg_coef"]
        n_sig = d["sx_sig_n"]
        n_tot = d["sx_n"]
        var   = d["variable"]
        if var == "target_lags":
            return '<td class="muted">—</td><td class="muted">—</td>'
        if n_tot == 0 or np.isnan(coef):
            return '<td class="muted">RF only</td><td class="muted">—</td>'
        color = "#c0392b" if coef > 0 else "#27ae60"
        sig_color = color if n_sig / n_tot >= 0.5 else "#e67e22" if n_sig > 0 else "#999"
        return (f'<td><span style="color:{color};font-weight:600">{coef:+.3f}</span></td>'
                f'<td style="color:{sig_color};font-size:12px">{n_sig}/{n_tot}</td>')

    driver_panels = ""
    for reg, rr in region_results.items():
        drv = [d for d in rr.get("drivers", []) if d["rf_avg"] > 0 or d["sx_sig_n"] > 0]
        if not drv:
            continue

        # persistence share — target_lags row
        persist = next((d for d in drv if d["variable"] == "target_lags"), None)
        persist_pct = persist["rf_avg"] * 100 if persist else 0

        # external drivers only (exclude target_lags from the ranked table below)
        external = [d for d in drv if d["variable"] != "target_lags"]
        top_ext  = external[:6]

        # persistence bar row
        persist_bar_w = min(int(persist_pct * 1.2), 120)
        persist_row = (
            f'<tr style="background:#f8f8f8">'
            f'<td><b>AR lags</b></td>'
            f'<td><b>{persist_pct:.0f}%</b>'
            f'<span class="bar" style="width:{persist_bar_w}px;background:#555"></span></td>'
            f'<td class="muted">—</td>'
            f'<td class="muted">—</td></tr>'
        ) if persist else ""

        # external driver rows
        ext_rows = []
        for d in top_ext:
            var    = d["variable"]
            desc   = _describe(var) or var
            rf_pct = d["rf_avg"] * 100
            bar_w  = min(int(rf_pct * 30), 90)
            sig_cell = _signal_cell(d)
            ext_rows.append(
                f'<tr>'
                f'<td>{desc}</td>'
                f'<td>{rf_pct:.1f}%<span class="bar" style="width:{bar_w}px"></span></td>'
                f'{sig_cell}</tr>'
            )

        table = (
            '<table class="lb" style="font-size:13px"><thead><tr>'
            '<th>Driver</th>'
            '<th title="Random forest feature importance share">RF impt.</th>'
            '<th title="Average SARIMAX coefficient across countries">Coef. (avg)</th>'
            '<th title="Countries where coefficient is significant / countries tested">sig. (n/N)</th>'
            f'</tr></thead><tbody>{persist_row}{"".join(ext_rows)}</tbody></table>'
        )
        driver_panels += (
            f'<div class="panel">'
            f'<h3>{reg} — Inflation drivers</h3>'
            f'{table}</div>'
        )

    driver_section = f'<div class="grid">{driver_panels}</div>' if driver_panels else ""

    # Monthly forecast table — all regions side by side
    all_dates = sorted({d for rr in region_results.values()
                        if rr.get("median") is not None
                        for d in rr["median"].index})
    if all_dates:
        reg_names = list(region_results.keys())
        monthly_header = "<tr><th>Month</th>" + "".join(f"<th>{r}</th>" for r in reg_names) + "</tr>"
        monthly_rows = []
        for d in all_dates:
            cells = ""
            for reg in reg_names:
                s = region_results[reg].get("median")
                v = s.get(d) if s is not None and d in s.index else None
                cells += f"<td>{_fmt(v)}</td>" if v is not None and not (isinstance(v, float) and np.isnan(v)) else '<td class="muted">—</td>'
            monthly_rows.append(f"<tr><td>{d:%Y-%m}</td>{cells}</tr>")
        monthly_table = (
            f'<table class="fc"><thead>{monthly_header}</thead>'
            f'<tbody>{"".join(monthly_rows)}</tbody></table>'
        )
        monthly_panel = f'<div class="panel" style="grid-column:1/-1"><h3>Monthly median by region — history + forecast (CPI YoY %)</h3>{monthly_table}</div>'
    else:
        monthly_panel = ""

    section = f'''
<section class="exec" id="regions">
  <h2>Regional median — history + forecast — {metric}</h2>
  <div class="grid">
    <div class="panel"><h3>Annual median by region</h3>{table}</div>
    <div class="panel"><h3>Median: history + forecast</h3>{chart}</div>
    {monthly_panel}
  </div>
  {driver_section}
</section>'''
    return section, '<a href="#regions">Regional medians</a>'


def build_html_report(results, config, output_path, region_results=None, weo=None):
    """Render one HTML file: regional medians at the top, then per-country."""
    target_lbl = config["target"]["label"]
    metric_name = "GDP YoY growth" if target_lbl == "gdp_yoy" else "CPI YoY inflation"

    countries = [c for c, r in results.items() if r is not None]

    region_section, region_nav = _regional_section_html(region_results or {}, target_lbl, weo=weo)

    nav_links = (
        '<h4>Summary</h4>' + region_nav + '<a href="#exec">Country summary</a>'
        + '<h4>Countries</h4>'
        + "".join(f'<a href="#{c}">{c}</a>' for c in countries)
    )

    # `country_target` works for both: CPI = central-bank inflation target,
    # GDP = potential / trend growth benchmark.  Falls back to legacy
    # `inflation_target` key for back-compat.
    targets = (config.get("country_target") or config.get("inflation_target") or {})
    sections = "".join(
        _country_section_html(results[c], target_lbl,
                              target_value=targets.get(c),
                              weo=weo)
        for c in countries
    )

    html = f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Forecast report — {metric_name}</title>
<script>{get_plotlyjs()}</script>
<style>{_CSS}</style>
</head>
<body>
<header id="top">
  <h1>{metric_name} — forecast report</h1>
  <div class="sub">{len(countries)} countries · generated {pd.Timestamp.now():%Y-%m-%d %H:%M}</div>
</header>
<div class="layout">
  <nav class="side">
    {nav_links}
  </nav>
  <main>
    {region_section}
    {_weo_comparison_chart_html(results, weo, target_lbl)}
    {_executive_summary_html(results, targets, target_lbl, weo=weo)}
    {sections}
  </main>
</div>
</body>
</html>'''

    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html)
    return output_path


# ---------------------------------------------------------------------- Excel

def build_excel_dump(results, config, output_path):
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

    with pd.ExcelWriter(output_path, engine="openpyxl") as xl:
        pd.DataFrame(lb_rows).to_excel(xl, sheet_name="leaderboard", index=False)
        pd.DataFrame(fc_rows).to_excel(xl, sheet_name="forecasts", index=False)
        pd.DataFrame(diag_rows).to_excel(xl, sheet_name="diagnostics", index=False)

    return output_path
