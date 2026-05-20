import pandas as pd
import numpy as np
import pdb
from pprint import pprint

import plotly.graph_objects as go
from plotly.subplots import make_subplots

from src.data import reconstruct_levels

def display_cpi_results(r):

    return 1

def display_results(r, config):
    if config["target"]["label"] == 'gdp_yoy' and r.get('annual') is not None:
        summary_rows = []
        for model_name, row in r['annual'].iterrows():
            summary_rows.append({
                'country': r['country'],
                'model':   model_name,
                'rmse_yoy_pp_test': r['leaderboard']['rmse_yoy_pp'].get(model_name, np.nan),
                '2025': round(row[2025], 2),
                '2026': round(row[2026], 2),
                '2027': round(row[2027], 2),
            })
        summary_df = pd.DataFrame(summary_rows)

        print("\n")
        header = f"FORECASTED YOY AVERAGES FOR {r['country'].upper()}"
        print(header.center(50, "="))
        print(summary_df.to_string(index=False))

    else:
        print("\n")
        header = f"BEST FORECAST: {r['best_model']} for {r['country'].upper()}"
        print(header.center(50, "="))
        print(r["fcs"][r['best_model']].to_string(index=False))

        if 'ensemble' in r["fcs"]:
            print("\n")
            header = f"ENSEMBLE FORECAST for {r['country'].upper()}"
            print(header.center(50, "="))
            print(r["fcs"]['ensemble'].to_string(index=False))
        else:
            print(f"\n  (no ensemble — no model beat naive_seasonal)")

    metric_rows = []
    for name, row in r['leaderboard'].iterrows():
        metric_rows.append({
            'country': r['country'],
            'model':   name,
            'rmse_yoy_pp': row['rmse_yoy_pp'],
            'mae_yoy_pp':  row['mae_yoy_pp'],
        })
    metric_df = pd.DataFrame(metric_rows)



    print("\n")
    header = f"MODEL EVALUATION RESULTS FOR {r['country'].upper()}"
    print(header.center(50, "="))
    print(metric_df.to_string(index=False))

def plot_country_diagnostic(target_lbl,
    country, history, fcs, best_model, log_gdp=None,
    ensemble_key=None, history_months=36,
    html_path=None, png_path=None,
):
    """Plot observed history + best-model forecast + ensemble."""
    fc_start = fcs[best_model].index[0]
    cutoff = fc_start - pd.DateOffset(months=history_months)

    if target_lbl == 'gdp_yoy':
        fc_qoqs = fcs

        hist_yoy    = (np.exp(log_gdp).pct_change(4) * 100).loc[cutoff:]
        anchor_full  = log_gdp.iloc[-1]

        chart_title = "YoY GDP Growth (%)"



        def reconstruct_all(fc_qoq):# -> tuple[Never, Any, Never]:
            full_levels = reconstruct_levels(anchor_full, fc_qoq, log_gdp)
            full_log    = np.log(full_levels)
            return (
                full_levels.loc[fc_start:],
                (full_log.diff() * 100).loc[fc_start:],
                (full_levels.pct_change(4) * 100).loc[fc_start:],
            )

        # Equal-weight ensemble of all valid non-naive models.
        # More robust than top-3 by bakeoff RMSE (noisy criterion on 8 quarters).
        # NaiveSeasonal is in `valid` if it passed bakeoff, but excluded here
        # so it stays a pure benchmark and doesn't dilute the ensemble.

        best_lvl, best_qoq_fc, best_yoy = reconstruct_all(fcs[best_model])
        if ensemble_key in fcs:
            _, _, ens_yoy = reconstruct_all(fcs[ensemble_key])
        else:
            ens_yoy = None

        hist = hist_yoy.copy()

        best_fc = best_yoy
        ens_fc  = ens_yoy



    elif target_lbl == 'cpi_yoy':


        hist = history.loc[cutoff:]

        chart_title = "YoY Inflation (%)"

        def splice(fc):
            bridge = pd.Series(hist.iloc[-1], index=[hist.index[-1]])
            return pd.concat([bridge, fc])

        best_fc = splice(fcs[best_model])
        ens_fc  = splice(fcs[ensemble_key]) if ensemble_key in fcs else None

    fig = go.Figure()

    fig.add_trace(go.Scatter(
        x=hist.index, y=hist.values, name="observed",
        line=dict(color="black", width=2.2),
        mode="lines+markers", marker=dict(size=4),
    ))

    fig.add_trace(go.Scatter(
        x=best_fc.index, y=best_fc.values, name=f"best ({best_model})",
        line=dict(color="#d62728", width=2.5),
        mode="lines+markers", marker=dict(size=5),
    ))

    if ens_fc is not None:
        fig.add_trace(go.Scatter(
            x=ens_fc.index, y=ens_fc.values, name="ensemble",
            line=dict(color="#1f77b4", width=2.5, dash="dash"),
            mode="lines+markers", marker=dict(size=5, symbol="square"),
        ))

    fig.add_vrect(
        x0=fc_start, x1=fcs[best_model].index[-1],
        fillcolor="rgba(200,200,200,0.15)", line_width=0,
        annotation_text="forecast", annotation_position="top left",
        annotation_font_color="gray",
    )
    fig.add_hline(y=0, line=dict(color="gray", width=0.5))
    fig.add_vline(x=fc_start, line=dict(color="gray", width=1, dash="dot"))

    fig.update_layout(
        height=450, width=900,
        title=dict(text=f"<b>{country}</b> — {chart_title}", x=0.02),
        yaxis_title=chart_title, xaxis_title="",
        hovermode="x unified",
        legend=dict(orientation="h", y=1.10, x=0.5, xanchor="center"),
        margin=dict(t=80, b=40, l=60, r=30),
        template="plotly_white",
    )

    if html_path:
        fig.write_html(html_path)
    if png_path:
        fig.write_image(png_path, scale=2)
    return fig