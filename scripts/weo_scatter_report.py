"""
Standalone "ours vs IMF WEO" comparison report.

Reads an already-generated forecasts.xlsx (no pipeline rerun needed) and a fresh
WEO fetch, and renders a single scatter chart: x = IMF WEO, y = our headline
forecast, one point per country per year (2026, 2027), with a 45-degree
reference line. Distance from the line IS the disagreement — points above the
line mean our forecast is higher than the IMF's, below means lower.

Axes use a symmetric-log transform (linear within +/-LINTHRESH, log-compressed
beyond) so high-inflation outliers (Argentina, Haiti, Bolivia) don't squeeze the
1-6% cluster where most countries actually sit into a corner — and unlike a
plain log scale, it handles the negative forecasts (Costa Rica, Panama) fine.

Usage:
    python scripts/weo_scatter_report.py [path/to/forecasts.xlsx]
    (defaults to the most recently modified forecasts.xlsx under outputs/diagnostics/cpi)
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.offline import get_plotlyjs

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.data import load_config, fetch_weo_forecasts

YEARS = (2026, 2027)
YEAR_STYLE = {
    2026: dict(color="#2c3e50", symbol="circle"),
    2027: dict(color="#c0392b", symbol="diamond"),
}
LINTHRESH = 8.0   # +/- 8pp plotted linearly; beyond that, log-compressed
FLAG_PP = 2.0     # |gap| beyond this many points is flagged in the table
AXIS_TICKS = (-2, 0, 2, 4, 6, 8, 12, 20, 30, 40)


def _symlog(values, linthresh=LINTHRESH):
    x = np.asarray(values, dtype=float)
    ax = np.abs(x)
    safe = np.where(ax > 0, ax, 1.0)  # avoid log10(0); np.where evaluates both branches eagerly
    out = np.where(ax <= linthresh, ax, linthresh * (1 + np.log10(safe / linthresh)))
    return np.sign(x) * out


def _latest_forecasts_xlsx():
    root = Path("outputs/diagnostics/cpi")
    candidates = sorted(root.glob("*/forecasts.xlsx"), key=lambda p: p.stat().st_mtime)
    if not candidates:
        raise FileNotFoundError(f"No forecasts.xlsx found under {root}")
    return candidates[-1]


def _headline_annual(xlsx_path):
    """Our headline (ensemble, or best_model fallback) annual average per
    country/year — same "one forecast" rule used in the main report."""
    xl = pd.ExcelFile(xlsx_path)
    fc = xl.parse("forecasts")
    fc["date"] = pd.to_datetime(fc["date"])
    diag = xl.parse("diagnostics").set_index("country")

    rows = []
    for c in fc["country"].unique():
        sub = fc[fc["country"] == c]
        model = "ensemble" if "ensemble" in sub["model"].values else diag.loc[c, "best_model"]
        s = sub[sub["model"] == model].set_index("date")["value"]
        for yr in YEARS:
            v = s[s.index.year == yr]
            if len(v):
                rows.append({"country": c, "model": model, "year": yr, "ours": float(v.mean())})
    return pd.DataFrame(rows)


def build_report(xlsx_path, output_path):
    config = load_config("configs/cpi.yaml")
    weo = fetch_weo_forecasts(config["countries"])

    ours = _headline_annual(xlsx_path)
    ours["weo"] = ours.apply(lambda r: weo.get(r["country"], {}).get(r["year"]), axis=1)
    ours = ours.dropna(subset=["weo"])
    ours["gap"] = ours["ours"] - ours["weo"]

    lo = min(ours["ours"].min(), ours["weo"].min()) - 1
    hi = max(ours["ours"].max(), ours["weo"].max()) + 1
    lo_t, hi_t = _symlog([lo, hi])

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=[lo_t, hi_t], y=[lo_t, hi_t], mode="lines", name="Agreement (y=x)",
        line=dict(color="#bbbbbb", dash="dash"), hoverinfo="skip",
    ))
    for yr in YEARS:
        d = ours[ours["year"] == yr]
        style = YEAR_STYLE[yr]
        fig.add_trace(go.Scatter(
            x=_symlog(d["weo"]), y=_symlog(d["ours"]), mode="markers+text", name=str(yr),
            text=d["country"], textposition="top center",
            textfont=dict(size=9, color=style["color"]),
            marker=dict(size=9, color=style["color"], symbol=style["symbol"],
                        line=dict(width=1, color="white")),
            customdata=list(zip(d["country"], d["gap"], d["ours"], d["weo"])),
            hovertemplate="<b>%{customdata[0]}</b> " + str(yr) +
                          "<br>Ours: %{customdata[2]:.1f}%<br>IMF WEO: %{customdata[3]:.1f}%"
                          "<br>Gap: %{customdata[1]:+.1f}pp<extra></extra>",
        ))

    fig.update_layout(
        height=720, template="plotly_white",
        xaxis_title="IMF WEO forecast (CPI YoY %)",
        yaxis_title="Our forecast (CPI YoY %)",
        legend=dict(orientation="h", y=1.05),
        margin=dict(l=60, r=20, t=40, b=60),
    )
    ticks = [t for t in AXIS_TICKS if lo - 1 <= t <= hi + 1]
    tickvals, ticktext = _symlog(ticks), [f"{t}%" for t in ticks]
    fig.update_xaxes(range=[lo_t, hi_t], tickvals=tickvals, ticktext=ticktext)
    fig.update_yaxes(range=[lo_t, hi_t], tickvals=tickvals, ticktext=ticktext,
                      scaleanchor="x", scaleratio=1)

    chart_html = fig.to_html(include_plotlyjs=False, full_html=False, div_id="weo_scatter")

    # Compact backup table, sorted by |gap| so the biggest disagreements surface first
    def _row(r):
        color = "#c0392b" if r.gap > 0 else "#2980b9"
        flag = (f'<span style="color:#c0392b;font-weight:600">&gt;{FLAG_PP:.0f}pp</span>'
                if abs(r.gap) > FLAG_PP else '<span style="color:#9ca3af">&mdash;</span>')
        return (f'<tr><td>{r.country}</td><td>{r.year}</td><td>{r.ours:.1f}%</td>'
                f'<td>{r.weo:.1f}%</td><td style="color:{color}">{r.gap:+.1f}pp</td>'
                f'<td>{flag}</td></tr>')

    table_rows = "".join(
        _row(r) for r in
        ours.reindex(ours["gap"].abs().sort_values(ascending=False).index).itertuples()
    )

    html = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Our forecast vs IMF WEO</title>
<script>{get_plotlyjs()}</script>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        max-width: 1000px; margin: 30px auto; color: #1f2937; }}
h1 {{ font-size: 20px; margin-bottom: 4px; }}
.sub {{ color: #6b7280; font-size: 13px; margin-bottom: 20px; }}
table {{ width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 20px; }}
th, td {{ text-align: left; padding: 6px 10px; border-bottom: 1px solid #e5e7eb; }}
th {{ color: #6b7280; font-weight: 600; text-transform: uppercase; font-size: 11px; }}
</style></head>
<body>
<h1>Our forecast vs IMF WEO — CPI inflation</h1>
<div class="sub">Each point is one country/year, on a symmetric-log scale (linear within
&plusmn;{LINTHRESH:.0f}pp, log-compressed beyond) so high-inflation outliers don't crowd out
the rest. Points on the dashed line mean we agree with the IMF; above the line means our
forecast is higher than the IMF's, below means lower. Table rows flagged where the gap
exceeds {FLAG_PP:.0f} percentage points.
Generated {pd.Timestamp.now():%Y-%m-%d %H:%M} from {xlsx_path}.</div>
{chart_html}
<table>
<thead><tr><th>Country</th><th>Year</th><th>Ours</th><th>IMF WEO</th><th>Gap</th><th>Flag</th></tr></thead>
<tbody>{table_rows}</tbody>
</table>
</body></html>"""

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html, encoding="utf-8")
    return output_path


if __name__ == "__main__":
    xlsx_path = Path(sys.argv[1]) if len(sys.argv) > 1 else _latest_forecasts_xlsx()
    out = xlsx_path.parent / "weo_comparison.html"
    build_report(xlsx_path, out)
    print(f"Written to {out}")
