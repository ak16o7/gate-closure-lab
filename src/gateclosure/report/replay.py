"""reports/replay_<date>.html: one delivery day of the headline strategy, step by step.

Three contracts (those where B3 filled the most energy), each with its trades aggregated
to one-minute VWAP prints (marker area by volume), the mark the strategy saw, gate closure,
the auction halts, B3's orders (at the mark when sent) and fills (inside the following step),
then the state of charge of B0 and B3. Times are shown in market local time.
"""

import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import plotly.graph_objects as go

from gateclosure.replay.day import US_PER_MINUTE, from_us
from gateclosure.report import charts
from gateclosure.strategy.rolling import DayResult
from gateclosure.strategy.run import ReplayDay

N_CONTRACTS = 3
LEAD_HOURS = 6


def _local(us: int | np.integer, tz: ZoneInfo) -> dt.datetime:
    return from_us(int(us)).astimezone(tz).replace(tzinfo=None)


def _records(result: DayResult) -> list[dict[str, float | int | str]]:
    detail = result.detail or {}
    records = detail.get("records", [])
    return list(records) if isinstance(records, list) else []


def pick_contracts(replay: ReplayDay, n: int = N_CONTRACTS) -> list[int]:
    """Contracts where B3 filled the most energy. Ties and gaps by |ID3_gct - DA|."""
    day = replay.day
    filled = np.zeros(day.n_contracts)
    for r in _records(replay.b3):
        filled[int(r["contract"])] += float(r["filled_mwh"])
    gap = np.nan_to_num(np.abs(day.id3_gct - day.da_price))
    order = sorted(range(day.n_contracts), key=lambda j: (-filled[j], -gap[j], j))
    return sorted(order[:n])


def _minute_trades(
    ts: np.ndarray, price: np.ndarray, energy: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    if ts.size == 0:
        empty = np.array([], dtype=np.float64)
        return np.array([], dtype=np.int64), empty, empty, empty
    minute = ts // US_PER_MINUTE
    keys, inverse = np.unique(minute, return_inverse=True)
    volume = np.bincount(inverse, weights=energy)
    value = np.bincount(inverse, weights=price * energy)
    count = np.bincount(inverse).astype(np.float64)
    return keys * US_PER_MINUTE, value / volume, volume, count


def replay_figure(replay: ReplayDay, tz: ZoneInfo, divergence_eur_mwh: float) -> go.Figure:
    day, state = replay.day, replay.state
    contracts = pick_contracts(replay)
    titles = []
    for j in contracts:
        start = _local(day.start_us[j], tz)
        end = start + dt.timedelta(hours=day.period_hours)
        gct = _local(day.gct_us[j], tz)
        titles.append(f"Delivery {start:%H:%M}-{end:%H:%M} · gate closure {gct:%H:%M}")
    titles.append("State of charge at the end of each quarter-hour (MWh)")
    fig = charts.subplots(
        rows=len(contracts) + 1,
        cols=1,
        vertical_spacing=0.06,
        subplot_titles=titles,
        row_heights=[1.0] * len(contracts) + [1.1],
    )
    records = _records(replay.b3)
    step = dt.timedelta(minutes=state.step_minutes)
    for row, j in enumerate(contracts, start=1):
        first = row == 1
        rows = day.contract_trades(j)
        when, vwap, volume, count = _minute_trades(
            day.trade_ts_us[rows], day.trade_price[rows], day.trade_energy[rows]
        )
        scale = float(volume.max()) if volume.size else 1.0
        fig.add_scatter(
            x=[_local(t, tz) for t in when],
            y=vwap,
            mode="markers",
            name="Trades, one-minute VWAP (area by volume)",
            legendgroup="trades",
            showlegend=first,
            marker={
                "size": 5 + 13 * np.sqrt(volume / scale),
                "color": charts.rgba(charts.NEUTRAL, 0.45),
                "line": {"width": 0},
            },
            customdata=np.column_stack([volume, count]) if volume.size else None,
            hovertemplate="%{x|%H:%M} · %{y:.2f} EUR/MWh · %{customdata[0]:.1f} MWh in "
            "%{customdata[1]:.0f} trades<extra></extra>",
            row=row,
            col=1,
        )
        live = (state.steps_us < day.gct_us[j]) & (state.steps_us >= day.open_us)
        fig.add_scatter(
            x=[_local(t, tz) for t in state.steps_us[live]],
            y=state.mark[live, j],
            mode="lines",
            line={"color": charts.SERIES[0], "width": 2, "shape": "hv"},
            name="Mark seen by the strategy",
            legendgroup="mark",
            showlegend=first,
            hovertemplate="%{x|%H:%M} · mark %{y:.2f} EUR/MWh<extra></extra>",
            row=row,
            col=1,
        )
        mine = [r for r in records if int(r["contract"]) == j]
        for side, label, symbol, color in (
            (1, "buy", "triangle-up", charts.SERIES[2]),
            (-1, "sell", "triangle-down", charts.SERIES[1]),
        ):
            sent = [r for r in mine if int(r["side"]) == side]
            done = [r for r in sent if float(r["filled_mwh"]) > 0]
            fig.add_scatter(
                x=[_local(int(r["step_us"]), tz) for r in sent],
                y=[float(r["mark_eur_mwh"]) for r in sent],
                mode="markers",
                name=f"B3 {label} order (at the mark)",
                legendgroup=f"order{side}",
                showlegend=first,
                marker={
                    "symbol": f"{symbol}-open",
                    "size": 9,
                    "color": color,
                    "line": {"width": 1.5},
                },
                customdata=[float(r["ordered_mwh"]) for r in sent],
                hovertemplate="%{x|%H:%M} · " + label + " %{customdata:.2f} MWh<extra></extra>",
                row=row,
                col=1,
            )
            fig.add_scatter(
                x=[_local(int(r["step_us"]), tz) + step / 2 for r in done],
                y=[float(r["price_eur_mwh"]) for r in done],
                mode="markers",
                name=f"B3 {label} fill (within the next step)",
                legendgroup=f"fill{side}",
                showlegend=first,
                marker={
                    "symbol": symbol,
                    "size": 10,
                    "color": color,
                    "line": {"color": charts.SURFACE, "width": 1.5},
                },
                customdata=[float(r["filled_mwh"]) for r in done],
                hovertemplate="fill %{y:.2f} EUR/MWh · %{customdata:.2f} MWh<extra></extra>",
                row=row,
                col=1,
            )
        gct = _local(day.gct_us[j], tz)
        start = _local(day.start_us[j], tz)
        fig.add_vline(
            x=gct, line={"color": charts.INK, "width": 1.5, "dash": "dash"}, row=row, col=1
        )
        fig.add_vline(
            x=start, line={"color": charts.AXIS, "width": 1, "dash": "dot"}, row=row, col=1
        )
        if np.isfinite(day.da_price[j]):
            fig.add_hline(
                y=float(day.da_price[j]),
                line={"color": charts.NEUTRAL, "width": 1, "dash": "dot"},
                row=row,
                col=1,
            )
        for h0, h1 in day.halts_us:
            fig.add_vrect(
                x0=_local(h0, tz),
                x1=_local(h1, tz),
                fillcolor=charts.rgba(charts.NEUTRAL, 0.18),
                line_width=0,
                row=row,
                col=1,
            )
        sent_times = [int(r["step_us"]) for r in mine]
        left = min([*sent_times, int(day.gct_us[j]) - LEAD_HOURS * 60 * US_PER_MINUTE])
        fig.update_xaxes(
            range=[_local(left, tz) - dt.timedelta(minutes=10), start + dt.timedelta(minutes=10)],
            tickformat="%H:%M",
            row=row,
            col=1,
        )
        fig.update_yaxes(title_text="EUR/MWh", row=row, col=1)
    soc_row = len(contracts) + 1
    starts = [_local(t, tz) for t in day.start_us]
    ends = [s + dt.timedelta(hours=day.period_hours) for s in starts]
    for result, name, color, dash in (
        (replay.b0, "B0 day-ahead schedule", charts.NEUTRAL, "dot"),
        (replay.b3, "B3 after continuous trading", charts.SERIES[0], "solid"),
    ):
        soc = (result.detail or {}).get("soc_mwh", [])
        fig.add_scatter(
            x=ends,
            y=list(soc) if isinstance(soc, list) else [],
            mode="lines",
            line={"color": color, "width": 2, "dash": dash},
            name=name,
            hovertemplate="%{x|%H:%M} · %{y:.1f} MWh<extra>" + name + "</extra>",
            row=soc_row,
            col=1,
        )
    fig.update_xaxes(tickformat="%H:%M", title_text=f"Local time ({tz.key})", row=soc_row, col=1)
    fig.update_yaxes(title_text="MWh", rangemode="tozero", row=soc_row, col=1)
    title = f"Replay of delivery day {day.day}: the headline strategy, step by step"
    subtitle = (
        f"Day with the largest mean |ID3_gct - day-ahead| in the window "
        f"({divergence_eur_mwh:.1f} EUR/MWh) · grey bands: auction halts · dashed: gate "
        "closure · dotted: delivery start and day-ahead price · source: OMIE"
    )
    charts.styled(fig, title, subtitle)
    fig.update_layout(height=360 * len(contracts) + 420, hovermode="closest")
    return fig


def write_replay(
    replay: ReplayDay, tz: ZoneInfo, divergence_eur_mwh: float, reports_dir: Path
) -> Path:
    path = reports_dir / f"replay_{replay.day.day.isoformat()}.html"
    fig = replay_figure(replay, tz, divergence_eur_mwh)
    path.parent.mkdir(parents=True, exist_ok=True)
    html = fig.to_html(include_plotlyjs="cdn", full_html=True, div_id="replay")
    # One trailing newline, as the end-of-file hook expects of committed reports.
    path.write_bytes((html.rstrip() + "\n").encode("utf-8"))
    return path
