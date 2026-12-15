"""Static charts: plotly figures exported to PNG with kaleido.

Every chart states its finding in the title and its window and N in the subtitle (SPEC 6).
Colours follow one fixed categorical order (slots 1-3 of a palette validated for colour-vision
deficiency across all pairs) and one diverging pair for signed quantities. Text never wears a
series colour. Charts are built from aggregate tables only.
"""

import json
import textwrap
from collections.abc import Sequence
from pathlib import Path

import plotly.graph_objects as go
import polars as pl
from plotly.subplots import make_subplots

INK = "#191919"
INK_2 = "#666666"
GRID = "#ebebeb"
AXIS = "#bdbdbd"
SURFACE = "#ffffff"
SERIES = ("#257de0", "#f47230", "#00b894")
NEGATIVE = "#ec4647"
NEUTRAL = "#9e9e9e"
FONT = "Inter, Segoe UI, Helvetica, Arial, sans-serif"
TITLE_CHARS = 98


def rgba(hex_color: str, alpha: float) -> str:
    r, g, b = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
    return f"rgba({r},{g},{b},{alpha})"


def wrap_title(text: str, width: int = TITLE_CHARS) -> list[str]:
    return textwrap.wrap(text, width=width) or [""]


def title_block(title: str, subtitle: str) -> tuple[dict[str, object], int]:
    """The wrapped title with its subtitle, and the top margin it needs."""
    lines = wrap_title(title)
    block: dict[str, object] = {
        "text": "<br>".join(lines),
        "x": 0.01,
        "xanchor": "left",
        "xref": "container",
        "y": 1.0,
        "yanchor": "top",
        "yref": "container",
        "pad": {"t": 18},
        "font": {"size": 19, "color": INK},
        "subtitle": {"text": subtitle, "font": {"size": 13, "color": INK_2}},
    }
    return block, 98 + 26 * (len(lines) - 1)


def styled(fig: go.Figure, title: str, subtitle: str, *, legend: bool = True) -> go.Figure:
    block, top = title_block(title, subtitle)
    fig.update_layout(
        paper_bgcolor=SURFACE,
        plot_bgcolor=SURFACE,
        font={"family": FONT, "size": 13, "color": INK},
        title=block,
        margin={"l": 72, "r": 28, "t": top, "b": 104 if legend else 64},
        showlegend=legend,
        legend={
            "orientation": "h",
            "x": 0.0,
            "xanchor": "left",
            "y": -0.16,
            "yanchor": "top",
            "font": {"size": 12, "color": INK},
            "bgcolor": "rgba(0,0,0,0)",
        },
        bargap=0.15,
        hovermode="x unified",
    )
    fig.update_xaxes(
        showgrid=False,
        linecolor=AXIS,
        ticks="outside",
        tickcolor=AXIS,
        tickfont={"color": INK_2},
        title_font={"color": INK_2, "size": 12},
        zeroline=False,
    )
    fig.update_yaxes(
        gridcolor=GRID,
        linecolor=AXIS,
        tickfont={"color": INK_2},
        title_font={"color": INK_2, "size": 12},
        zeroline=False,
    )
    return fig


def subplots(**kwargs: object) -> go.Figure:
    fig = make_subplots(**kwargs)
    fig.update_annotations(font={"size": 13, "color": INK})
    return fig


def save_png(fig: go.Figure, path: Path, *, width: int, height: int, scale: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.write_image(path, width=width, height=height, scale=scale)
    return path


def save_html(fig: go.Figure, path: Path, *, title: str, subtitle: str, div_id: str) -> Path:
    """An interactive page of `fig` with its title. Plotly comes from its CDN, and the fixed
    div id keeps reruns byte-identical, so the page diffs cleanly. Needs no browser to write."""
    page = go.Figure(fig)
    block, top = title_block(title, subtitle)
    page.update_layout(title=block, margin={"t": top})
    path.parent.mkdir(parents=True, exist_ok=True)
    html = page.to_html(include_plotlyjs="cdn", full_html=True, div_id=div_id)
    # One trailing newline, as the end-of-file hook expects of committed reports.
    path.write_bytes((html.rstrip() + "\n").encode("utf-8"))
    return path


def figure_from_html(path: Path) -> go.Figure:
    """The figure of a page written by save_html, read back from its Plotly.newPlot call, so a
    static image can be rendered later without rerunning the analysis."""
    text = path.read_text(encoding="utf-8")
    start = text.find("Plotly.newPlot(")
    if start < 0:
        raise ValueError(f"{path.name}: no Plotly.newPlot call")
    decoder = json.JSONDecoder()
    pos = start + len("Plotly.newPlot(")
    parts: list[object] = []
    for _ in range(3):  # div id, data, layout
        while text[pos] in " \t\r\n,":
            pos += 1
        value, pos = decoder.raw_decode(text, pos)
        parts.append(value)
    _, data, layout = parts
    return go.Figure(data=data, layout=layout)


def _clip(values: Sequence[float | None], cap: float) -> list[float | None]:
    return [None if v is None else min(v, cap) for v in values]


def term_structure(table: pl.DataFrame, title: str, subtitle: str, horizon: int) -> go.Figure:
    fig = subplots(
        rows=2,
        cols=2,
        shared_yaxes="rows",
        horizontal_spacing=0.05,
        vertical_spacing=0.16,
        subplot_titles=(
            "<b>Minutes to gate closure</b> · share of volume per 5 minutes",
            "<b>Minutes to delivery</b> · share of volume per 5 minutes",
            "<b>Minutes to gate closure</b> · change of the 5-minute VWAP, EUR/MWh",
            "<b>Minutes to delivery</b> · change of the 5-minute VWAP, EUR/MWh",
        ),
    )
    stds = [v for v in table.get_column("std_change_eur_mwh").to_list() if v is not None]
    cap = sorted(stds)[int(0.97 * (len(stds) - 1))] * 1.25 if stds else 1.0
    for col, axis in enumerate(("gct", "delivery"), start=1):
        t = table.filter(pl.col("axis") == axis)
        mid = [(a + b) / 2 for a, b in zip(t["minutes_from"], t["minutes_to"], strict=True)]
        fig.add_bar(
            x=mid,
            y=(t["share_volume"] * 100).to_list(),
            marker={"color": SERIES[0], "line": {"width": 0}},
            name="share of volume",
            showlegend=False,
            row=1,
            col=col,
            hovertemplate="%{x:.0f} min: %{y:.2f}%<extra></extra>",
        )
        low = _clip(t["std_change_low"].to_list(), cap)
        high = _clip(t["std_change_high"].to_list(), cap)
        fig.add_scatter(
            x=mid + mid[::-1],
            y=high + low[::-1],
            fill="toself",
            fillcolor=rgba(SERIES[0], 0.15),
            line={"width": 0},
            hoverinfo="skip",
            showlegend=False,
            row=2,
            col=col,
        )
        fig.add_scatter(
            x=mid,
            y=_clip(t["std_change_eur_mwh"].to_list(), cap),
            mode="lines",
            line={"color": SERIES[0], "width": 2},
            name="standard deviation (95% band)",
            showlegend=col == 1,
            row=2,
            col=col,
        )
        fig.add_scatter(
            x=mid,
            y=t["mean_abs_change_eur_mwh"].to_list(),
            mode="lines",
            line={"color": SERIES[1], "width": 2},
            name="mean absolute change",
            showlegend=col == 1,
            row=2,
            col=col,
        )
        for x, v in zip(mid, t["std_change_eur_mwh"].to_list(), strict=True):
            if v is not None and v > cap:
                fig.add_annotation(
                    x=x,
                    y=cap,
                    text=f"{v:.0f} ▲",
                    showarrow=False,
                    yshift=8,
                    font={"size": 11, "color": INK_2},
                    row=2,
                    col=col,
                )
        xlabel = "minutes to gate closure" if axis == "gct" else "minutes to delivery start"
        for row in (1, 2):
            fig.update_xaxes(range=[horizon, 0], row=row, col=col)
        fig.update_xaxes(title_text=xlabel, row=2, col=col)
    fig.update_yaxes(ticksuffix="%", rangemode="tozero", row=1, col=1)
    fig.update_yaxes(range=[0, cap * 1.08], row=2, col=1)
    return styled(fig, title, subtitle)


INDEX_LABELS = {
    "idfull": "IDFull (whole session)",
    "id3_gct": "ID3 before gate closure",
    "id1_gct": "ID1 before gate closure",
    "id3_del": "ID3 before delivery (EPEX)",
    "id1_del": "ID1 before delivery (EPEX)",
}


def index_coverage(table: pl.DataFrame, title: str, subtitle: str) -> go.Figure:
    labels = [INDEX_LABELS[i] for i in table["index"]][::-1]
    fig = go.Figure()
    for column, name, color in (
        ("share_volume_in_window", "share of contract volume in the window", SERIES[1]),
        ("share_contracts_defined", "contracts with at least one trade", SERIES[0]),
    ):
        values = (table[column] * 100).to_list()[::-1]
        fig.add_bar(
            y=labels,
            x=values,
            orientation="h",
            name=name,
            marker={"color": color, "line": {"width": 0}},
            text=[f"{v:.1f}%" for v in values],
            textposition="outside",
            textfont={"color": INK, "size": 12},
            cliponaxis=False,
        )
    fig.update_layout(barmode="group", bargroupgap=0.08)
    fig.update_xaxes(ticksuffix="%", range=[0, 112], showgrid=True, gridcolor=GRID)
    fig.update_yaxes(showgrid=False)
    styled(fig, title, subtitle)
    fig.update_layout(legend={"traceorder": "reversed"}, margin={"l": 210})
    return fig


def spread(by_hour: pl.DataFrame, by_month: pl.DataFrame, title: str, subtitle: str) -> go.Figure:
    fig = subplots(
        rows=1,
        cols=2,
        column_widths=[0.56, 0.44],
        horizontal_spacing=0.09,
        subplot_titles=(
            "ID3_gct minus day-ahead by delivery hour (15-minute day-ahead)",
            "Median absolute spread by month",
        ),
    )
    h = by_hour["hour_local"].to_list()
    for lo, hi, alpha, name in (
        ("p10", "p90", 0.13, "10th-90th percentile"),
        ("p25", "p75", 0.3, "25th-75th percentile"),
    ):
        fig.add_scatter(
            x=h + h[::-1],
            y=by_hour[hi].to_list() + by_hour[lo].to_list()[::-1],
            fill="toself",
            fillcolor=rgba(SERIES[0], alpha),
            line={"width": 0},
            name=name,
            hoverinfo="skip",
            row=1,
            col=1,
        )
    fig.add_scatter(
        x=h,
        y=by_hour["p50"].to_list(),
        mode="lines+markers",
        line={"color": SERIES[0], "width": 2},
        marker={"size": 6},
        name="median",
        row=1,
        col=1,
    )
    fig.add_hline(y=0, line={"color": AXIS, "width": 1}, row=1, col=1)
    months = by_month["month"].to_list()
    hourly = [m == 60 for m in by_month["da_period_minutes"].to_list()]
    for flag, name, color in (
        (True, "hourly day-ahead", NEUTRAL),
        (False, "15-minute day-ahead", SERIES[0]),
    ):
        fig.add_bar(
            x=[m for m, f in zip(months, hourly, strict=True) if f == flag],
            y=[v for v, f in zip(by_month["median_abs_eur_mwh"], hourly, strict=True) if f == flag],
            name=name,
            marker={"color": color, "line": {"width": 0}},
            row=1,
            col=2,
        )
    fig.update_xaxes(title_text="local delivery hour", dtick=3, row=1, col=1)
    fig.update_yaxes(title_text="EUR/MWh", row=1, col=1)
    fig.update_yaxes(title_text="EUR/MWh", rangemode="tozero", row=1, col=2)
    fig.update_xaxes(dtick="M3", tickformat="%b %y", row=1, col=2)
    return styled(fig, title, subtitle)


TAU_LABELS = {360: "6 h", 180: "3 h", 120: "2 h", 60: "1 h", 30: "30 min", 15: "15 min"}


def efficiency(table: pl.DataFrame, title: str, subtitle: str) -> go.Figure:
    fig = subplots(
        rows=1,
        cols=2,
        horizontal_spacing=0.1,
        subplot_titles=("Out-of-sample R² against a zero forecast", "Share of signs called right"),
    )
    taus = table["tau_minutes"].to_list()
    x = list(range(len(taus)))
    ticks = [TAU_LABELS.get(t, f"{t} min") for t in taus]

    def errors(prefix: str, scale: float = 1.0) -> dict[str, object]:
        v, lo, hi = (table[f"{prefix}_{k}"] * scale for k in ("value", "low", "high"))
        return {
            "type": "data",
            "symmetric": False,
            "array": (hi - v).to_list(),
            "arrayminus": (v - lo).to_list(),
            "thickness": 1.5,
            "width": 4,
        }

    fig.add_scatter(
        x=x,
        y=(table["r2_value"] * 100).to_list(),
        error_y=errors("r2", 100),
        mode="markers",
        marker={"color": SERIES[0], "size": 10},
        name="model (95% interval)",
        row=1,
        col=1,
    )
    fig.add_hline(y=0, line={"color": INK_2, "width": 1, "dash": "dash"}, row=1, col=1)
    for offset, prefix, name, color in (
        (-0.12, "hit", "model", SERIES[0]),
        (0.12, "hit_mean_only", "constant-drift benchmark", SERIES[1]),
    ):
        fig.add_scatter(
            x=[i + offset for i in x],
            y=(table[f"{prefix}_value"] * 100).to_list(),
            error_y=errors(prefix, 100),
            mode="markers",
            marker={
                "color": color,
                "size": 10,
                "symbol": "circle" if prefix == "hit" else "diamond",
            },
            name=name,
            showlegend=prefix != "hit",
            row=1,
            col=2,
        )
    fig.add_hline(y=50, line={"color": INK_2, "width": 1, "dash": "dash"}, row=1, col=2)
    for col in (1, 2):
        fig.update_xaxes(
            tickvals=x,
            ticktext=ticks,
            title_text="decision time before gate closure",
            row=1,
            col=col,
        )
    fig.update_yaxes(ticksuffix="%", row=1, col=1)
    fig.update_yaxes(ticksuffix="%", row=1, col=2)
    return styled(fig, title, subtitle)


def fundamentals(table: pl.DataFrame, title: str, subtitle: str) -> go.Figure:
    """Mean ID3_gct - DA by bin of residual-load forecast revision, with 95% whiskers."""
    fig = go.Figure()
    x = table["mean_residual_revision_gw"].to_list()
    v, lo, hi = (table[c] for c in ("mean_id3_gct_minus_da_eur_mwh", "low", "high"))
    fig.add_scatter(
        x=x,
        y=v.to_list(),
        error_y={
            "type": "data",
            "symmetric": False,
            "array": (hi - v).to_list(),
            "arrayminus": (v - lo).to_list(),
            "thickness": 1.5,
            "width": 4,
        },
        mode="lines+markers",
        line={"color": SERIES[0], "width": 2},
        marker={"color": SERIES[0], "size": 9},
        name="mean ID3_gct - DA (95% interval)",
        customdata=table.select("contracts", "days").to_numpy(),
        hovertemplate=(
            "revision %{x:.2f} GW<br>ID3_gct - DA %{y:.2f} EUR/MWh"
            "<br>%{customdata[0]:,} contracts on %{customdata[1]} days<extra></extra>"
        ),
    )
    fig.add_hline(y=0, line={"color": INK_2, "width": 1, "dash": "dash"})
    fig.add_vline(x=0, line={"color": INK_2, "width": 1, "dash": "dash"})
    fig.update_xaxes(
        title_text="residual-load forecast revision H+3 - D+1, GW (bin mean, + = more load "
        "left for dispatchable plants)"
    )
    fig.update_yaxes(title_text="ID3_gct - day-ahead, EUR/MWh")
    return styled(fig, title, subtitle, legend=False)


def outside_option(table: pl.DataFrame, title: str, subtitle: str, reference: str) -> go.Figure:
    """Mean cost of staying short and staying long against closing late, by delivery hour."""
    fig = go.Figure()
    x = table["hour_local"].to_list()
    for offset, prefix, name, color, symbol in (
        (-0.12, "short", f"staying short: short price - {reference}", SERIES[0], "circle"),
        (0.12, "long", f"staying long: {reference} - long price", SERIES[1], "diamond"),
    ):
        v, lo, hi = (
            table[c] for c in (f"{prefix}_cost_eur_mwh", f"{prefix}_low", f"{prefix}_high")
        )
        fig.add_scatter(
            x=[h + offset for h in x],
            y=v.to_list(),
            error_y={
                "type": "data",
                "symmetric": False,
                "array": (hi - v).to_list(),
                "arrayminus": (v - lo).to_list(),
                "thickness": 1.5,
                "width": 3,
            },
            mode="lines+markers",
            line={"color": color, "width": 2},
            marker={"color": color, "size": 8, "symbol": symbol},
            name=name,
            customdata=(
                table[f"share_{'short_cheaper' if prefix == 'short' else 'long_better'}"] * 100
            ).to_list(),
            hovertemplate=(
                "hour %{x:.0f}<br>%{y:.1f} EUR/MWh<br>staying open was better in "
                "%{customdata:.0f}% of quarter-hours<extra></extra>"
            ),
        )
    fig.add_hline(y=0, line={"color": INK_2, "width": 1, "dash": "dash"})
    fig.update_xaxes(title_text="delivery hour (local time)", tickvals=list(range(0, 24, 2)))
    fig.update_yaxes(title_text="EUR/MWh, above 0, closing late was cheaper")
    return styled(fig, title, subtitle)


def auction_profile(
    table: pl.DataFrame, halt_minutes: int, liq_minutes: int, title: str, subtitle: str
) -> go.Figure:
    fig = subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.1,
        subplot_titles=("Volume per minute, MWh per halt", "Cross-border share of that volume"),
    )
    for i, auction in enumerate(sorted(table["auction"].unique().to_list())):
        t = table.filter(pl.col("auction") == auction).sort("minute_from_halt_start")
        x = (t["minute_from_halt_start"] + 0.5).to_list()
        for row, column, scale in ((1, "energy_mwh_per_halt", 1.0), (2, "xb_share", 100.0)):
            y = (t[column] * scale).to_list()
            before = [(a, b) for a, b in zip(x, y, strict=True) if a < 0]
            after = [(a, b) for a, b in zip(x, y, strict=True) if a >= 0]
            for part, show in ((before, row == 1), (after, False)):
                fig.add_scatter(
                    x=[p[0] for p in part],
                    y=[p[1] for p in part],
                    mode="lines+markers",
                    line={"color": SERIES[i], "width": 2},
                    marker={"size": 6},
                    name=auction,
                    legendgroup=auction,
                    showlegend=show,
                    row=row,
                    col=1,
                )
    for row in (1, 2):
        fig.add_vrect(
            x0=-liq_minutes, x1=0, fillcolor=rgba(NEUTRAL, 0.12), line_width=0, row=row, col=1
        )
        fig.add_vrect(
            x0=0, x1=halt_minutes, fillcolor=rgba(NEUTRAL, 0.32), line_width=0, row=row, col=1
        )
    fig.add_annotation(
        x=-liq_minutes / 2,
        y=0.97,
        xref="x",
        yref="y domain",
        text="cross-border suspended",
        showarrow=False,
        yanchor="top",
        font={"size": 11, "color": INK_2},
    )
    fig.add_annotation(
        x=halt_minutes / 2,
        y=0.97,
        xref="x",
        yref="y domain",
        text="no trading",
        showarrow=False,
        yanchor="top",
        font={"size": 11, "color": INK_2},
    )
    fig.update_xaxes(
        title_text="minutes from the start of the halt (auction gate closure)", row=2, col=1
    )
    fig.update_yaxes(rangemode="tozero", row=1, col=1)
    fig.update_yaxes(ticksuffix="%", range=[0, 100], row=2, col=1)
    return styled(fig, title, subtitle)


def auction_convergence(table: pl.DataFrame, title: str, subtitle: str) -> go.Figure:
    fig = go.Figure()
    lo = float(min(table["gap_before_eur_mwh"].min(), table["jump_eur_mwh"].min()))  # type: ignore[type-var,arg-type]
    hi = float(max(table["gap_before_eur_mwh"].max(), table["jump_eur_mwh"].max()))  # type: ignore[type-var,arg-type]
    fig.add_scatter(
        x=[lo, hi],
        y=[lo, hi],
        mode="lines",
        line={"color": INK_2, "width": 1, "dash": "dash"},
        name="full convergence to the auction price",
    )
    for i, auction in enumerate(sorted(table["auction"].unique().to_list())):
        t = table.filter(pl.col("auction") == auction).sort("bin")
        fig.add_scatter(
            x=t["gap_before_eur_mwh"].to_list(),
            y=t["jump_eur_mwh"].to_list(),
            mode="lines+markers",
            line={"color": SERIES[i], "width": 2},
            marker={"size": 9, "line": {"color": SURFACE, "width": 2}},
            name=auction,
        )
    fig.add_hline(y=0, line={"color": AXIS, "width": 1})
    fig.add_vline(x=0, line={"color": AXIS, "width": 1})
    fig.update_xaxes(
        title_text="auction price minus continuous VWAP just before the halt, EUR/MWh (bin mean)"
    )
    fig.update_yaxes(title_text="continuous VWAP jump across the halt, EUR/MWh (bin mean)")
    return styled(fig, title, subtitle)


def coupling(
    hist: pl.DataFrame, by_hour: pl.DataFrame, cuts: tuple[float, float], title: str, subtitle: str
) -> go.Figure:
    fig = subplots(
        rows=1,
        cols=2,
        column_widths=[0.42, 0.58],
        horizontal_spacing=0.09,
        subplot_titles=(
            "Contracts by cross-border share of their volume",
            "Net cross-border flow by delivery hour, MWh per day",
        ),
    )
    mid = ((hist["bin_from"] + hist["bin_to"]) / 2 * 100).to_list()
    fig.add_bar(
        x=mid,
        y=(hist["share_contracts"] * 100).to_list(),
        marker={"color": NEUTRAL, "line": {"width": 0}},
        name="contracts",
        showlegend=False,
        row=1,
        col=1,
    )
    for cut in cuts:
        fig.add_vline(x=cut * 100, line={"color": INK_2, "width": 1, "dash": "dot"}, row=1, col=1)
    for x, y, label in (
        (cuts[0] * 100, 0.8, "← isolated"),
        ((cuts[0] + cuts[1]) * 50, 0.98, "mixed"),
        ((cuts[1] + 1) * 50, 0.98, "coupled"),
    ):
        fig.add_annotation(
            x=x,
            y=y,
            xref="x",
            yref="y domain",
            text=label,
            showarrow=False,
            xanchor="left" if y < 0.9 else "center",
            xshift=4 if y < 0.9 else 0,
            yanchor="top",
            font={"size": 11, "color": INK_2},
        )
    net = by_hour["net_import_mwh"].to_list()
    hours = by_hour["hour_local"].to_list()
    err_hi = (by_hour["high"] - by_hour["net_import_mwh"]).to_list()
    err_lo = (by_hour["net_import_mwh"] - by_hour["low"]).to_list()
    for positive, name, color in (
        (True, "net import into Iberia", SERIES[0]),
        (False, "net export from Iberia", NEGATIVE),
    ):
        idx = [i for i, v in enumerate(net) if (v >= 0) == positive]
        fig.add_bar(
            x=[hours[i] for i in idx],
            y=[net[i] for i in idx],
            error_y={
                "type": "data",
                "symmetric": False,
                "array": [err_hi[i] for i in idx],
                "arrayminus": [err_lo[i] for i in idx],
                "thickness": 1.2,
                "width": 3,
                "color": INK_2,
            },
            marker={"color": color, "line": {"width": 0}},
            name=name,
            row=1,
            col=2,
        )
    fig.add_hline(y=0, line={"color": AXIS, "width": 1}, row=1, col=2)
    fig.update_xaxes(
        title_text="cross-border share of contract volume", ticksuffix="%", row=1, col=1
    )
    fig.update_yaxes(title_text="share of contracts", ticksuffix="%", row=1, col=1)
    fig.update_xaxes(title_text="local delivery hour", dtick=3, row=1, col=2)
    fig.update_layout(barmode="relative")
    fig = styled(fig, title, subtitle)
    fig.update_layout(legend={"x": 0.5})
    return fig


def concentration(table: pl.DataFrame, title: str, subtitle: str) -> go.Figure:
    t = table.reverse()
    v = t["hhi_value"]
    fig = go.Figure(
        go.Bar(
            x=[f"{b} min" for b in t["bucket"]],
            y=v.to_list(),
            error_y={
                "type": "data",
                "symmetric": False,
                "array": (t["hhi_high"] - v).to_list(),
                "arrayminus": (v - t["hhi_low"]).to_list(),
                "thickness": 1.5,
                "width": 4,
                "color": INK_2,
            },
            marker={"color": SERIES[0], "line": {"width": 0}},
            text=[f"{x:,.0f}" for x in v],
            textposition="inside",
            insidetextanchor="start",
            textfont={"color": SURFACE, "size": 12},
            name="HHI",
        )
    )
    fig.update_xaxes(title_text="time left to gate closure when the trade happened")
    fig.update_yaxes(
        title_text="HHI of agent volume (0-10,000), mean over days", rangemode="tozero"
    )
    return styled(fig, title, subtitle, legend=False)
