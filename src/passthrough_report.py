"""Standalone HTML report and Excel tables for the pass-through study
(src/passthrough.py), kept apart from the forecast report. Oil first, short
bullets, two charts up front; country detail, reliability checks and method in a
collapsed annex. The Excel file keeps every number."""
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.offline import get_plotlyjs

from src.passthrough import MAX_SHOCK_SD, SIG_P, assess, rated
from src.report import _CSS, _JS, COUNTRY_NAMES, REGION_NAMES, _copy_buttons

BLUE, ORANGE, GREY = "#1f77b4", "#d97706", "#b8bec7"   # oil, currency, not reliable
_COLOR_CSS = """
.oil { color: #1f77b4; font-weight: 600; } .fx { color: #d97706; font-weight: 600; }
h2.oil, h2.fx { border-left: 5px solid; padding-left: 8px; }
td.ok { color: #1e8a4c; } td.no { color: #c0392b; font-weight: 600; }
col.oilc { background: #eef5fc; } col.fxc { background: #fdf3e6; }
th.oilh { color: #1f77b4; } th.fxh { color: #d97706; }
table.lb .fx0 { border-left: 3px solid #d1d5db; }
"""

# Only results from this study's own data go in the report: no outside context or literature.


def _cn(c):
    return COUNTRY_NAMES.get(c, c)


def _rn(r):
    return REGION_NAMES.get(r, r)


def _pp(x, d=1):
    return "—" if x is None or np.isnan(x) else f"{x:+.{d}f}"


def _estimated(results):
    return {c: r for c, r in results.items() if not r.get("excluded")}


def _excluded(results):
    return [c for c, r in results.items() if r.get("excluded")]


def _share(level, shock_pct):
    """Price-level effect as a share of the shock (both in log points)."""
    return level / (100 * np.log(1 + shock_pct / 100))


def _distinct_regions(config):
    seen, out = set(), {}
    for reg, members in (config.get("regions") or {}).items():
        key = frozenset(members)
        if key not in seen:
            seen.add(key)
            out[reg] = members
    return out


def _html(fig):
    return fig.to_html(full_html=False, include_plotlyjs=False, config={"displayModeBar": False})


def _ul(items):
    return '<ul class="summary">' + "".join(f"<li>{i}</li>" for i in items) + "</ul>"


def _evaluated(results, var, config):
    """Estimated countries whose estimate for `var` is evaluated: for the currency, only
    where it moves enough to measure (the shock is within its history)."""
    return {c: r for c, r in _estimated(results).items()
            if r.get(var) and (var != "fx" or assess(r, var, config)["in_range"])}


def _regime(c, config):
    """Exchange-rate regime label for a currency left out of the currency shock
    (config passthrough.fx_regime), else "no exchange-rate data"."""
    return ((config.get("passthrough") or {}).get("fx_regime") or {}).get(c, "no exchange-rate data")


def _fails(results, var, config):
    """Not-reliable countries grouped by the check they fail, in plain words. A wrong
    direction is only called out when it is clear of zero (Bolivia's oil); a negative
    estimate that could be zero (Mexico's currency) is listed as "could be no effect"."""
    ev = _evaluated(results, var, config)
    small = "Effect too small to tell apart from zero"
    flips = "Sometimes has the wrong sign: estimated on some earlier years, the shock <i>lowers</i> inflation"
    wrong = "Says the shock <i>lowers</i> inflation, which makes no sense"
    groups = {small: [], flips: [], wrong: []}
    for c, r in ev.items():
        a = assess(r, var, config)
        if a["rating"] == "reliable":
            continue
        if not a["sig"]:
            groups[small].append(c)
        if not a["stable"]:
            groups[flips].append(c)
        if a["sig"] and not a["sign"]:
            groups[wrong].append(c)
    return [f"{why}: {_names(cs)}" for why, cs in groups.items() if cs]


def _names(cs):
    return ", ".join(_cn(c) for c in sorted(cs, key=_cn))


def _median(results, var, key, config):
    ok = rated(_estimated(results), var, config)
    return float(np.median([r[var][key] for r in ok.values()])) if ok else np.nan


# ------------------------------------------------------------------ charts

def _region_chart(regional, config, oil_shock, fx_shock):
    """Effect of each shock on the published regional inflation figures, average of the first 12 months."""
    regs = [r for r in _distinct_regions(config) if r in (regional.get("oil") or {})][::-1]
    if not regs:
        return ""
    # Bars at explicit offsets (oil above, currency below) so each value label can sit just
    # past its whisker, the 80% range from the coefficient draws. Legend above the plot,
    # clear of the axis title.
    fig = go.Figure()
    hi_all = [0.0]
    for var, label, color, off in (("oil", f"Oil price shock {oil_shock:+.0f}%", BLUE, 0.2),
                                   ("fx", f"Exchange rate shock: {fx_shock:.0f}% depreciation", ORANGE, -0.2)):
        g = regional.get(var) or {}
        vals = np.array([g.get(r, {}).get("y1", np.nan) for r in regs])
        lo = np.array([g.get(r, {}).get("y1_lo", v) for r, v in zip(regs, vals)])
        hi = np.array([g.get(r, {}).get("y1_hi", v) for r, v in zip(regs, vals)])
        ys = np.arange(len(regs)) + off
        fig.add_trace(go.Bar(y=ys, x=vals, orientation="h", width=0.36, name=label, marker_color=color,
                             error_x=dict(type="data", symmetric=False, array=hi - vals, arrayminus=vals - lo,
                                          color="#4b5563", thickness=1.2, width=3),
                             customdata=np.c_[lo, hi, [_rn(r) for r in regs]],
                             hovertemplate="%{customdata[2]}: %{x:+.2f}pp (80% range %{customdata[0]:+.2f} to "
                                           "%{customdata[1]:+.2f})<extra>" + label + "</extra>"))
        for y, v, h in zip(ys, vals, hi):
            fig.add_annotation(x=max(h, v, 0) + 0.015, y=y, text=f"{v:+.1f}", showarrow=False, xanchor="left",
                               font=dict(size=12))
        hi_all.append(np.nanmax(hi))
    fig.update_yaxes(tickvals=list(range(len(regs))), ticktext=[_rn(r) for r in regs], showgrid=False,
                     automargin=True, ticksuffix="  ")
    fig.update_xaxes(range=[-0.02, max(hi_all) + 0.15])
    fig.update_layout(height=140 + 56 * len(regs), template="plotly_white", bargap=0,
                      margin=dict(l=10, r=30, t=40, b=50),
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
                      xaxis_title="Extra inflation over the first 12 months (pp)")
    return _html(fig)


def _country_chart(results, var, config, title=""):
    """First-year effect in each country where it was measured; grey = not reliable."""
    ev = _evaluated(results, var, config)
    if not ev:
        return ""
    color = ORANGE if var == "fx" else BLUE
    pts = sorted((r[var]["y1"], _cn(c), assess(r, var, config)["rating"] == "reliable") for c, r in ev.items())
    # "Not reliable" goes in the country label, not next to the bar: beside a negative bar
    # (Mexico's currency, Bolivia's oil) it ran into the axis labels. The axis is padded
    # so the value printed outside each bar stays inside the plot.
    xs = [p[0] for p in pts]
    pad = 0.25 * (max(max(xs), 0) - min(min(xs), 0) or 1)
    fig = go.Figure(go.Bar(y=[p[1] + ("" if p[2] else " · not reliable") for p in pts], x=xs, orientation="h",
                           marker_color=[color if p[2] else GREY for p in pts],
                           text=[f"{x:+.1f}" for x in xs], textposition="outside", cliponaxis=False,
                           hovertemplate="%{y}: %{x:+.2f}pp<extra></extra>"))
    fig.add_vline(x=0, line=dict(color="#9ca3af", width=1))
    fig.update_xaxes(range=[min(min(xs), 0) - pad, max(max(xs), 0) + pad])
    fig.update_layout(height=90 + 30 * len(pts), template="plotly_white", margin=dict(l=10, r=30, t=36, b=40),
                      title=dict(text=title, font=dict(size=13)),
                      xaxis_title="Extra inflation over the first 12 months (pp)")
    return _html(fig)


def _monthly_chart(results, var, config, title):
    """Median (across reliable countries) of the effect on YoY inflation in each month after the shock."""
    ok = rated(_estimated(results), var, config)
    if not ok:
        return ""
    med = np.median(np.vstack([r[var]["path"] for r in ok.values()]), axis=0)
    h = np.arange(1, len(med) + 1)
    colors = [BLUE if m <= 12 else "#7fb2dc" if m <= 24 else "#c9dcee" for m in h]
    fig = go.Figure(go.Bar(x=h, y=med, marker_color=colors,
                           hovertemplate="Month %{x}: %{y:+.2f}pp<extra></extra>"))
    for x, txt in ((6.5, "Year 1"), (18.5, "Year 2"), (30.5, "Year 3")):
        fig.add_annotation(x=x, y=1.02, yref="paper", text=txt, showarrow=False, font=dict(size=11, color="#6b7280"))
    fig.update_layout(height=320, template="plotly_white", margin=dict(l=40, r=10, t=50, b=40),
                      title=dict(text=title, font=dict(size=13)), bargap=0.15,
                      xaxis=dict(title="Months after the shock", dtick=6),
                      yaxis_title="Extra inflation (pp)")
    return _html(fig)


def _dot_chart(results, var, config, title):
    """Each country's first-year effect with its 80% range; grey = not reliable."""
    pts = []
    for c, r in _evaluated(results, var, config).items():
        a = assess(r, var, config)
        if a is not None:
            s = r[var]
            pts.append((s["y1"], s["y1_lo"], s["y1_hi"], _cn(c), a["rating"] == "reliable"))
    if not pts:
        return ""
    pts.sort()
    fig = go.Figure()
    for ok, name, color in ((True, "Reliable", BLUE), (False, "Not reliable", GREY)):
        sel = [p for p in pts if p[4] == ok]
        if sel:
            fig.add_trace(go.Scatter(
                x=[p[0] for p in sel], y=[p[3] for p in sel], mode="markers", name=name,
                marker=dict(color=color, size=9),
                error_x=dict(type="data", symmetric=False, array=[p[2] - p[0] for p in sel],
                             arrayminus=[p[0] - p[1] for p in sel], color=color, thickness=1.5),
                customdata=[[p[1], p[2]] for p in sel],
                hovertemplate="%{y}: %{x:+.2f} (80% range %{customdata[0]:+.2f} to %{customdata[1]:+.2f})"
                              "<extra></extra>"))
    fig.add_vline(x=0, line=dict(color="#9ca3af", width=1))
    fig.update_layout(height=110 + 19 * len(pts), margin=dict(l=10, r=10, t=36, b=40), template="plotly_white",
                      title=dict(text=title, font=dict(size=13)), legend=dict(orientation="h", y=1.02, x=0),
                      xaxis_title="Extra inflation over the first 12 months (pp)",
                      yaxis=dict(categoryorder="array", categoryarray=[p[3] for p in pts]))
    return _html(fig)


# ------------------------------------------------------------------ bullets

def _summary(results, config, regional, oil_shock, fx_shock, max_mean):
    oil, fx = regional.get("oil") or {}, regional.get("fx") or {}
    y = lambda g, r: _pp(g.get(r, {}).get("y1", np.nan))
    ev_o, ev_f = _evaluated(results, "oil", config), _evaluated(results, "fx", config)
    ok_o, ok_f = rated(ev_o, "oil", config), rated(ev_f, "fx", config)
    level = _median(results, "oil", "level_24m", config)
    sub = lambda items: '<ul class="small">' + "".join(f"<li>{i}</li>" for i in items) + "</ul>"
    held = [c for c in _excluded(results) if "no-change" in results[c]["excluded"]]
    high = [c for c in _excluded(results) if c not in held]
    why = [f"{_names(high)} (average inflation above {max_mean:.0f}%)"] if high else []
    why += [f"{_names(held)} (forecast held at no-change)"] if held else []
    return _ul([
        f'<span class="oil">Oil price shock {oil_shock:+.0f}%</span>: inflation in Latin America and the Caribbean '
        f'would be <b>{y(oil, "R01")}pp</b> higher over the next year, and prices about {level:.1f}% higher after '
        f'two years. Reliable for {len(ok_o)} of {len(ev_o)} countries. Not reliable:'
        + sub(_fails(results, "oil", config)),
        f'<span class="fx">Exchange rate shock, {fx_shock:.0f}% depreciation</span>: inflation in South America would '
        f'be <b>{y(fx, "SUR10")}pp</b> higher; in Central America and the Caribbean it barely changes, because most '
        f'currencies there are pegged to the dollar or dollarized. Reliable for {len(ok_f)} of {len(ev_f)} '
        f'floating currencies. Not reliable:'
        + sub(_fails(results, "fx", config)),
        f'Not estimated: {" and ".join(why)}. This doesn\'t change any regional figure.',
    ])


# ------------------------------------------------------------------- annex

def _country_table(results, config, oil_shock, fx_shock):
    rows = []
    for c, r in sorted(results.items(), key=lambda kv: _cn(kv[0])):
        if r.get("excluded"):
            why = "forecast held at no-change" if "no-change" in r["excluded"] else "very high inflation"
            rows.append(f'<tr><td>{_cn(c)}</td><td colspan="3" class="muted">not estimated: {why}</td>'
                        f'<td colspan="3" class="muted fx0"></td></tr>')
            continue
        cells = ""
        for var in ("oil", "fx"):
            s, a = r.get(var), assess(r, var, config)
            first = " fx0" if var == "fx" else ""
            if s is None or c not in _evaluated(results, var, config):
                cells += f'<td colspan="3" class="muted{first}">{_regime(c, config)}</td>'
                continue
            ok = a["rating"] == "reliable"
            mc = "muted" if not ok else ""
            cells += (f'<td class="{mc}{first}">{_pp(s["y1"], 2)}</td><td class="{mc}">{s["level_24m"]:+.1f}%</td>'
                      + ('<td class="ok">&#10003;</td>' if ok else '<td class="no">&#10007;</td>'))
        rows.append(f"<tr><td>{_cn(c)}</td>{cells}</tr>")
    return (_copy_buttons("pt_countries", "passthrough_countries.csv") +
            '<div class="scroll"><table class="lb" id="pt_countries">'
            '<colgroup><col><col span="3" class="oilc"><col span="3" class="fxc"></colgroup>'
            '<thead><tr><th rowspan="2">Country</th>'
            f'<th colspan="3" class="oilh">Oil price shock {oil_shock:+.0f}%</th>'
            f'<th colspan="3" class="fxh fx0">Exchange rate shock: {fx_shock:.0f}% depreciation</th></tr><tr>'
            '<th class="oilh">Year 1</th><th class="oilh">Prices after 2y</th><th class="oilh">Reliable</th>'
            '<th class="fxh fx0">Year 1</th><th class="fxh">Prices after 2y</th><th class="fxh">Reliable</th>'
            '</tr></thead><tbody>'
            + "".join(rows) + '</tbody></table></div>')


_CHECKS = [("sign", "Right sign"), ("sig", "Not zero"), ("stable", "Same sign over time"),
           ("in_range", "Realistic shock")]


def _forecast_note(results, config):
    out = []
    for var, label in (("oil", "oil price shock"), ("fx", "exchange rate shock")):
        cs = [c for c in rated(_evaluated(results, var, config), var, config) if assess(results[c], var, config)["helps"]]
        if cs:
            out.append(f"{label}: {_names(cs)}")
    return ("Adding the shock's variable also made past one-year inflation forecasts more accurate for: "
            + "; ".join(out) + "." if out else "")


def _check_grid(results, config):
    head_o = "".join(f'<th class="oilh">{n}</th>' for _, n in _CHECKS)
    head_f = "".join(f'<th class="fxh{" fx0" if i == 0 else ""}">{n}</th>' for i, (_, n) in enumerate(_CHECKS))
    rows = []
    for c, r in sorted(_estimated(results).items(), key=lambda kv: _cn(kv[0])):
        cells = ""
        for var in ("oil", "fx"):
            first = " fx0" if var == "fx" else ""
            if c not in _evaluated(results, var, config):
                cells += f'<td colspan="{len(_CHECKS)}" class="muted{first}">{_regime(c, config) if var == "fx" else "—"}</td>'
                continue
            a = assess(r, var, config)
            cells += "".join(f'<td class="{"ok" if a[k] else "no"}{first if i == 0 else ""}">'
                             f'{"&#10003;" if a[k] else "&#10007;"}</td>' for i, (k, _) in enumerate(_CHECKS))
        rows.append(f"<tr><td>{_cn(c)}</td>{cells}</tr>")
    n = len(_CHECKS)
    return ('<div class="scroll"><table class="lb grid-t">'
            f'<colgroup><col><col span="{n}" class="oilc"><col span="{n}" class="fxc"></colgroup>'
            '<thead><tr><th rowspan="2">Country</th>'
            f'<th colspan="{n}" class="oilh">Oil price shock</th><th colspan="{n}" class="fxh fx0">Exchange rate shock</th></tr>'
            f'<tr>{head_o}{head_f}</tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>')


# ------------------------------------------------------------------- build

def build_passthrough_report(results, config, path, oil_shock=20.0, fx_shock=10.0,
                             regional=None, fc_label="the latest forecast"):
    regional = regional or {}
    max_mean = float((config.get("passthrough") or {}).get("max_mean_inflation", 10.0))
    excluded = ", ".join(_cn(c) for c in _excluded(results))
    html = f'''<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Inflation scenarios</title>
<script>{get_plotlyjs()}</script><script>{_JS}</script><style>{_CSS}{_COLOR_CSS}</style></head>
<body>
<header id="top"><h1>Inflation scenarios: oil price shock and exchange rate shock</h1>
  <div class="sub">Oil price shock: oil {oil_shock:.0f}% more expensive than today, and staying there. Exchange rate
  shock: every currency {fx_shock:.0f}% weaker against the dollar, and staying there. Applied to {fc_label},
  {pd.Timestamp.now():%Y-%m-%d}.</div></header>
<main style="max-width:1000px;margin:0 auto">
<section><h2>Summary</h2>
  {_summary(results, config, regional, oil_shock, fx_shock, max_mean)}</section>
<section><h2>By region</h2>
  <p class="lead">How much each shock would add to each region's inflation over the next year. The thin lines show
  the range the effect falls in with 80% probability.</p>
  {_region_chart(regional, config, oil_shock, fx_shock)}</section>
<section><h2 class="oil">Oil price shock {oil_shock:+.0f}%: month by month</h2>
  <p class="lead">Extra inflation in each month after the shock, for the typical country (the median of the
  reliable ones). It peaks after a year and is mostly gone after two.</p>
  {_monthly_chart(results, "oil", config, "")}
  <details class="tech"><summary>By country</summary>
  <p class="small muted">Extra inflation over the first year after the shock. Grey = not reliable.</p>
  {_country_chart(results, "oil", config)}</details></section>
<section><h2 class="fx">Exchange rate shock, {fx_shock:.0f}% depreciation: by country</h2>
  <p class="lead">Only countries whose currency floats. Where the currency is pegged to the dollar or the economy
  is dollarized, it doesn't move, so the shock has no effect. Grey = not reliable.</p>
  {_country_chart(results, "fx", config)}</section>
<section><h2>Annex</h2>
<details class="annex"><summary>A. Countries</summary><div class="annex-body">
  {_ul(["Year 1: extra inflation, averaged over the first 12 months after the shock (pp).",
        "Prices after 2y: how much higher prices are two years later. This doesn't go away.",
        "Grey or &#10007; = not reliable (see B)."])}
  {_country_table(results, config, oil_shock, fx_shock)}
  <div class="grid" style="margin-top:16px"><div class="panel">{_dot_chart(results, "oil", config, f"Oil price shock {oil_shock:+.0f}%")}</div>
  <div class="panel">{_dot_chart(results, "fx", config, f"Exchange rate shock: {fx_shock:.0f}% depreciation")}</div></div>
  {_ul(["Dot: our estimate. Line: the range the true effect falls in with 80% probability.",
        "If the line crosses zero, the effect could be zero."])}
</div></details>
<details class="annex"><summary>B. Which estimates are reliable</summary><div class="annex-body">
  {_ul(["An estimate is reliable when it passes all four checks:",
        "<b>Right sign</b>: higher oil prices or a weaker currency raise inflation, not lower it.",
        f"<b>Not zero</b>: the data rule out \"no effect\" (a statistical test, p &lt; {SIG_P:.2f}).",
        "<b>Same sign over time</b>: estimated again on data ending 2, 4, 6 and 8 years earlier, it still says the "
        "shock raises inflation.",
        f"<b>Realistic shock</b>: the shock is no bigger than {MAX_SHOCK_SD:.0f} times the usual yearly move. A 10% "
        "fall is unheard of for a pegged currency, so this check leaves pegged currencies out.",
        "Countries that fail still count in the regional figures with their own estimate (our best guess), or "
        "with zero if it has the wrong sign.",
        _forecast_note(results, config)])}
  {_check_grid(results, config)}</div></details>
<details class="annex"><summary>C. Method</summary><div class="annex-body">
  {_ul(["One equation per country, on monthly data.",
        "It explains inflation (year on year) with its own recent values and with how much oil prices and the "
        "exchange rate changed over the past year, this month and in each of the previous 12.",
        "It also includes the dollar's strength and a measure of global market stress (VIX). These move oil, "
        "currencies and inflation at the same time; without them, part of their effect would be counted as oil's.",
        "Food prices and inflation expectations are left out on purpose: oil pushes them up too, so including "
        "them would hide part of oil's effect.",
        "To run a shock, we raise oil prices (or weaken the currency) in the equation and follow the effect month "
        "by month.",
        "Regional figures: add each country's extra inflation to its published forecast, take the regional "
        "median as usual, and compare it with the median without the shock.",
        f"Not estimated: countries with average inflation above {max_mean:.0f}%, and countries whose forecast is "
        "held at no-change.",
        "Effects work the same way in reverse: a 20% fall in oil prices lowers inflation by the same amount.",
        "All numbers: passthrough.xlsx."])}</div></details>
</section>
</main></body></html>'''
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    return path


def build_passthrough_excel(results, path, config, oil_shock=20.0, fx_shock=10.0, regional=None):
    rows, paths, regs = [], [], []
    for c, r in results.items():
        if r.get("excluded"):
            rows.append({"country": c, "rating": "not estimated", "note": r["excluded"]})
            continue
        for var, shock in (("oil", oil_shock), ("fx", fx_shock)):
            s = r.get(var)
            if s is None:
                continue
            a = assess(r, var, config)
            fw, fo, wins, n = a["fc"]
            rows.append({"country": c, "shock": var, "shock_pct": shock, "rating": a["rating"],
                         "year1_pp": s["y1"], "year1_p10": s["y1_lo"], "year1_p90": s["y1_hi"],
                         "peak_pp": s["peak"], "peak_month": s["peak_month"], "year2_pp": s["y2"],
                         "year3_pp": s["y3"], "half_life_months": s["half_life"],
                         "price_level_12m_pct": s["level_12m"], "price_level_24m_pct": s["level_24m"],
                         "passthrough_24m": _share(s["level_24m"], shock), "wald_p": s["wald_p"],
                         "right_direction": a["sign"], "clear_of_zero": a["sig"], "stable": a["stable"],
                         "shock_sd": a["shock_sd"], "within_history": a["in_range"],
                         "rmse_with": fw, "rmse_without": fo, "forecast_ratio": a["fc_ratio"],
                         "helps_forecast": a["helps"], "mean_inflation": r.get("mean_inflation"),
                         "n_obs": r["n"], "sample_start": r["start"]})
            paths += [{"country": c, "shock": var, "month": h + 1, "effect_pp": v, "p10": lo, "p90": hi}
                      for h, (v, lo, hi) in enumerate(zip(s["path"], s["lo"], s["hi"]))]
    for var, by_reg in (regional or {}).items():
        for reg, g in by_reg.items():
            regs += [{"region": reg, "shock": var, "date": d, "change_pp": v} for d, v in g["delta"].items()]
    with pd.ExcelWriter(path, engine="openpyxl") as xl:
        pd.DataFrame(rows).to_excel(xl, sheet_name="passthrough", index=False)
        pd.DataFrame(paths).to_excel(xl, sheet_name="paths", index=False)
        if regs:
            pd.DataFrame(regs).to_excel(xl, sheet_name="regional", index=False)
    return path
