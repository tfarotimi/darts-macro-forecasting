"""Single-page HTML report builder with sidebar nav and per-country sections."""
import pandas as pd
import numpy as np
from plotly.offline import get_plotlyjs

from src.metrics import bootstrap_ci
from src.output import plot_country_diagnostic


# ------------------------------------------------------------------ glossary

VARIABLE_DESCRIPTIONS = {
    "FEDFUNDS":      "US Federal Funds Rate — global policy-rate benchmark",
    "POILBREUSDM":   "Brent crude oil price (% change)",
    "PFOODINDEXM":   "IMF food commodity price index (% change)",
    "PALLFNFINDEXM": "IMF non-fuel commodity index (% change)",
    "METALS":        "IMF non-fuel commodity index (% change)",
    "COPPER":        "LME copper price (% change) — industrial activity proxy",
    "VIX":           "CBOE volatility index — market fear / risk-off gauge",
    "UST10Y":        "US 10-year Treasury yield (change in pp)",
    "DXY":           "Trade-weighted USD index (% change) — dollar strength",
    "YIELD_CURVE":   "US 10Y–2Y Treasury spread — recession leading indicator",
    "GSCPI":         "NY Fed Global Supply Chain Pressure Index",
    "US_CPI":        "US headline CPI (% change) — external inflation pressure",
    "US_GDP":        "US real GDP (% change) — global demand proxy",
    "c_sa":          "Country-specific: consumption (seasonally adjusted)",
    "g_sa":          "Country-specific: government spending (seasonally adjusted)",
    "rm":            "Country-specific: monetary aggregate / reserves",
    "il":            "Country-specific: short-term interest rate",
    "tot":           "Country-specific: terms of trade",
    "act_eco_bra":   "Brazil economic activity index (regional spillover)",
    "itcrm":         "Multilateral real exchange rate",
    # Regime dummies — step functions added via configs/*.yaml regimes block
    "regime_milei":  "Regime dummy: 1 from Dec 2023 onwards (Milei administration)",
    "regime_covid":  "Regime dummy: 1 from Mar 2020 onwards (COVID disruption)",
    "regime_macri":  "Regime dummy: 1 from Dec 2015 onwards (Macri liberalization)",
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


def _headline_name(r, headline_pref):
    """Forecast to feature as the headline ("best" individual or "ensemble")."""
    if headline_pref == "ensemble" and "ensemble" in r.get("fcs", {}):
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

def _leaderboard_html(leaderboard):
    rows = []
    for name, r in leaderboard.iterrows():
        u2 = r.get("theil_u2")
        skill = r.get("skill_score")
        dm_p = r.get("dm_pvalue")

        # Colour the skill score cell
        if isinstance(skill, (int, float)) and not np.isnan(skill):
            skill_css = "good" if skill > 0 else "bad"
            skill_html = f'<span class="{skill_css}">{_fmt(skill * 100, 1)}%</span>'
        else:
            skill_html = "—"

        # DM significance flag
        if isinstance(dm_p, (int, float)) and not np.isnan(dm_p):
            dm_html = f'{_fmt(dm_p, 3)} {"<b>*</b>" if dm_p < 0.05 else ""}'
        else:
            dm_html = "—"

        rows.append(
            f"<tr><td>{name}</td>"
            f"<td>{_fmt(r.get('rmse_yoy_pp'))}</td>"
            f"<td>{_fmt(r.get('mae_yoy_pp'))}</td>"
            f"<td>{_fmt(u2, 3)}</td>"
            f"<td>{skill_html}</td>"
            f"<td>{dm_html}</td></tr>"
        )

    return (
        '<table class="lb"><thead><tr>'
        '<th>Model</th><th>RMSE</th><th>MAE</th>'
        '<th title="RMSE_model / RMSE_naive. <1 means better than naive seasonal.">Theil U2</th>'
        '<th title="1 - Theil U2. Positive means model beats naive.">Skill</th>'
        '<th title="Diebold-Mariano test vs naive. p<0.05 = significantly different accuracy.">DM p-val</th>'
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


def _narrative_html(r, target_lbl, headline_pref="best"):
    """One-paragraph auto-generated summary of the forecast and its drivers."""
    headline = _headline_name(r, headline_pref)
    hd_fc = _display_fcs(r).get(headline)
    if hd_fc is None:
        return ""

    fc_start = float(hd_fc.iloc[0])
    fc_end   = float(hd_fc.iloc[-1])
    delta = fc_end - fc_start
    if delta > 0.5:
        direction = f"<b>rise from {fc_start:.1f}% to {fc_end:.1f}%</b>"
    elif delta < -0.5:
        direction = f"<b>fall from {fc_start:.1f}% to {fc_end:.1f}%</b>"
    else:
        direction = f"<b>remain near {fc_start:.1f}%</b>"

    if target_lbl == "cpi_yoy":
        metric, period_unit = "inflation", "months"
    else:
        metric, period_unit = "GDP growth", "quarters"

    if headline == "ensemble":
        members = r.get("ensemble_members", [])
        headline_label = f"ensemble of {', '.join(members)}" if members else "ensemble"
    else:
        headline_label = f"best model: {headline}"
    parts = [f"<b>{r['country']}</b>'s {metric} is forecast to {direction} over the next "
             f"{len(hd_fc)} {period_unit} ({headline_label})."]

    sarimax = r.get("sarimax") or {}
    sig_drivers = [(n, c, p) for n, c, p in sarimax.get("exog_coefs", []) if p < 0.10]
    sig_drivers.sort(key=lambda x: x[2])

    rf_exog = sorted([(k, v) for k, v in (r.get("rf_importances") or {}).items()
                      if k != "target_lags"], key=lambda x: -x[1])

    if sig_drivers:
        n, c, p = sig_drivers[0]
        sign_word = "raises" if c > 0 else "lowers"
        parts.append(f"SARIMAX identifies <b>{n}</b> as the strongest linear driver "
                     f"(coef {c:+.2f}, p={p:.3f}); each unit increase {sign_word} {metric}.")

    if rf_exog:
        top_var, top_imp = rf_exog[0]
        share = (top_imp / sum(v for _, v in rf_exog)) * 100
        parts.append(f"RandomForest's top exogenous variable is <b>{top_var}</b> "
                     f"({share:.0f}% of exogenous importance).")

    # Diagnostic caveats
    diag = r.get("sarimax") or {}
    flags = []
    if diag.get("converged") is False:
        flags.append("SARIMAX did not converge")
    if diag.get("jb_pvalue") is not None and diag["jb_pvalue"] < 0.05:
        flags.append("non-normal residuals")
    if diag.get("arch_pvalue") is not None and diag["arch_pvalue"] < 0.05:
        flags.append("volatility clustering")
    if flags:
        parts.append(f'<span class="muted">Caveats: {", ".join(flags)} — '
                     f'see diagnostics panel.</span>')

    return f'<p class="narrative">{" ".join(parts)}</p>'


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


def _annual_cards_html(r, headline_pref="best"):
    annual = r.get("annual")
    if annual is None:
        return ""
    headline = _headline_name(r, headline_pref)
    cards = []
    for yr in (2025, 2026, 2027):
        hd_row = annual.loc[headline] if headline in annual.index else None
        v = hd_row.get(yr) if hd_row is not None else None
        cards.append(
            f'<div class="kpi"><div class="kpi-year">{yr}</div>'
            f'<div class="kpi-val">{_fmt(v, 2)}%</div>'
            f'<div class="kpi-sub">avg YoY ({headline})</div></div>'
        )
    return f'<div class="kpi-row">{"".join(cards)}</div>'


def _forecast_values_html(r):
    """Best-model and ensemble monthly forecasts with bootstrap 95% CIs."""
    best = r["best_model"]
    display = _display_fcs(r)
    best_fc = display.get(best)
    ens_fc  = display.get("ensemble")
    residuals = r.get("test_residuals", {})

    if best_fc is None:
        return '<p class="muted">No forecast available.</p>'

    best_lo, best_hi = bootstrap_ci(best_fc, residuals.get(best))
    if ens_fc is not None:
        ens_lo, ens_hi = bootstrap_ci(ens_fc, residuals.get("ensemble"))
    else:
        ens_lo, ens_hi = None, None

    rows = []
    for i, d in enumerate(best_fc.index):
        b  = best_fc.iloc[i]
        bl = best_lo[i] if best_lo is not None else np.nan
        bh = best_hi[i] if best_hi is not None else np.nan
        if ens_fc is not None:
            e  = ens_fc.iloc[i] if i < len(ens_fc) else np.nan
            el = ens_lo[i]      if ens_lo is not None and i < len(ens_lo) else np.nan
            eh = ens_hi[i]      if ens_hi is not None and i < len(ens_hi) else np.nan
            ens_cells = f"<td>{_fmt(e)}</td><td>{_fmt(el)}</td><td>{_fmt(eh)}</td>"
        else:
            ens_cells = '<td colspan="3" class="muted">—</td>'
        rows.append(
            f"<tr><td>{d:%Y-%m}</td>"
            f"<td>{_fmt(b)}</td><td>{_fmt(bl)}</td><td>{_fmt(bh)}</td>"
            f"{ens_cells}</tr>"
        )

    header = (
        '<tr>'
        '<th rowspan="2">Month</th>'
        f'<th colspan="3">Best ({best})</th>'
        '<th colspan="3">Ensemble</th>'
        '</tr>'
        '<tr>'
        '<th>Forecast</th><th>Lower 95% CI</th><th>Upper 95% CI</th>'
        '<th>Forecast</th><th>Lower 95% CI</th><th>Upper 95% CI</th>'
        '</tr>'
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
    )

    best = r["best_model"]
    display = _display_fcs(r)  # YoY for GDP, qoq pct or YoY for CPI
    best_fc = display.get(best)
    ens_fc  = display.get("ensemble")
    residuals = r.get("test_residuals", {})

    def add_band(point_fc, model_name, color):
        if point_fc is None:
            return
        lo, hi = bootstrap_ci(point_fc, residuals.get(model_name))
        if lo is None:
            return
        fig.add_trace(go.Scatter(x=point_fc.index, y=hi, line=dict(width=0),
                                 showlegend=False, hoverinfo="skip"))
        fig.add_trace(go.Scatter(x=point_fc.index, y=lo, line=dict(width=0),
                                 fill="tonexty", fillcolor=color,
                                 showlegend=False, hoverinfo="skip"))

    add_band(best_fc, best, "rgba(214, 39, 40, 0.15)")
    if ens_fc is not None:
        add_band(ens_fc, "ensemble", "rgba(31, 119, 180, 0.15)")

    if target_value is not None:
        label = "target" if target_lbl == "cpi_yoy" else "potential"
        fig.add_hline(y=target_value, line=dict(color="#1e8a4c", width=1.2, dash="dot"),
                      annotation_text=f"{label} {target_value:.1f}%",
                      annotation_position="bottom right",
                      annotation_font=dict(color="#1e8a4c", size=10))

    fig.update_layout(height=400, width=None, autosize=True,
                      margin=dict(t=50, b=30, l=50, r=20))
    return fig.to_html(include_plotlyjs=False, full_html=False, div_id=f"chart_{r['country']}")


def _country_section_html(r, target_lbl, target_value=None, headline_pref="best"):
    c = r["country"]
    best = r["best_model"]
    headline = _headline_name(r, headline_pref)
    members = r.get("ensemble_members", [])
    if "ensemble" in r["fcs"] and members:
        ens_label = "ensemble of " + ", ".join(members)
    elif "ensemble" in r["fcs"]:
        ens_label = "ensemble"
    else:
        ens_label = "no ensemble (no model beat naive_seasonal)"

    if headline == "ensemble":
        subtitle = f"Headline: <b>ensemble</b> · best individual: {best}"
    else:
        subtitle = f"Best: <b>{best}</b> · {ens_label}"

    return f'''
<section id="{c}" class="country">
  <h2>{c} <span class="subtitle">{subtitle}</span></h2>
  {_narrative_html(r, target_lbl, headline_pref)}
  {_annual_cards_html(r, headline_pref)}
  <div class="grid">
    <div class="col">
      <div class="panel"><h3>Forecast</h3>{_chart_html(r, target_lbl, target_value)}</div>
      <div class="panel"><h3>Forecast values</h3>{_forecast_values_html(r)}</div>
    </div>
    <div class="col">
      <div class="panel"><h3>Model leaderboard</h3>{_leaderboard_html(r["leaderboard"])}</div>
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


def _executive_summary_html(results, targets, target_lbl, headline_pref="best"):
    """One-row-per-country table: headline forecast direction + skill + flags."""
    metric = "CPI YoY" if target_lbl == "cpi_yoy" else "GDP YoY"
    rows = []
    for c, r in results.items():
        if r is None:
            continue
        headline = _headline_name(r, headline_pref)
        hd_fc = _display_fcs(r).get(headline)
        if hd_fc is None:
            continue
        best = r["best_model"]

        fc_start, fc_end = float(hd_fc.iloc[0]), float(hd_fc.iloc[-1])
        delta = fc_end - fc_start
        arrow = "↑" if delta > 0.3 else "↓" if delta < -0.3 else "→"
        arrow_color = "bad" if delta > 0.3 else "good" if delta < -0.3 else ""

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

        target = targets.get(c)
        vs_target = ""
        if target is not None and target_lbl == "cpi_yoy":
            if fc_end > target + 1: vs_target = '<span class="bad">above target</span>'
            elif fc_end < target - 1: vs_target = '<span class="bad">below target</span>'
            else: vs_target = '<span class="good">near target</span>'

        rows.append(
            f'<tr><td><a href="#{c}"><b>{c}</b></a></td>'
            f'<td>{headline}</td>'
            f'<td>{fc_start:.1f}% <span class="{arrow_color}">{arrow}</span> {fc_end:.1f}%</td>'
            f'<td>{skill_html}</td>'
            f'<td>{vs_target}</td>'
            f'<td>{flag_html}</td></tr>'
        )

    target_col = '<th>vs target</th>' if target_lbl == "cpi_yoy" else '<th>vs potential</th>'
    return f'''
<section class="exec">
  <h2>Executive summary — {metric} forecasts</h2>
  <table class="lb exec-table">
    <thead><tr>
      <th>Country</th><th>Headline</th><th>12-period forecast</th>
      <th title="1 - RMSE_model/RMSE_naive. >0 means model beats naive seasonal.">Skill</th>
      {target_col}
      <th title="Compact red-flag indicator: conv = convergence failure, JB = non-normal residuals, ARCH = volatility clustering">Diagnostics</th>
    </tr></thead>
    <tbody>{"".join(rows)}</tbody>
  </table>
</section>
'''


def build_html_report(results, config, output_path):
    """Render one HTML file containing one section per country."""
    target_lbl = config["target"]["label"]
    metric_name = "GDP YoY growth" if target_lbl == "gdp_yoy" else "CPI YoY inflation"

    countries = [c for c, r in results.items() if r is not None]
    nav_links = "".join(
        f'<a href="#{c}">{c}</a>' for c in countries
    )

    # `country_target` works for both: CPI = central-bank inflation target,
    # GDP = potential / trend growth benchmark.  Falls back to legacy
    # `inflation_target` key for back-compat.
    targets = (config.get("country_target") or config.get("inflation_target") or {})
    headline_pref = config.get("headline_model", "best")
    sections = "".join(
        _country_section_html(results[c], target_lbl,
                              target_value=targets.get(c),
                              headline_pref=headline_pref)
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
    <h4>Countries</h4>
    {nav_links}
  </nav>
  <main>
    {_executive_summary_html(results, targets, target_lbl, headline_pref)}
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
