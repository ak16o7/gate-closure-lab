"""reports/flow.md: archetypes, markouts and liquidity provision, by archetype only.

Every number is read from the summary's metrics and tables (the same values written to
reports/results.json and reports/flow/*.csv). No agent or unit code reaches this module.
"""

import datetime as dt
from dataclasses import dataclass
from pathlib import Path

import plotly.graph_objects as go
import polars as pl

from gateclosure.analytics.concentration import bucket_labels
from gateclosure.flow.config import FOREIGN, FlowConfig
from gateclosure.flow.summary import PREFIX, FlowSummary
from gateclosure.report import charts
from gateclosure.report.markdown import fmt, pct, table
from gateclosure.report.results import Metric
from gateclosure.stats.bootstrap import resampling_text

FIGURES_DIR = "figures"
TABLES_DIR = "flow"
HORIZON_SYMBOLS = ("circle", "diamond", "square")


@dataclass(frozen=True)
class FlowFigure:
    name: str
    title: str
    subtitle: str
    fig: go.Figure


@dataclass(frozen=True)
class RegisterInfo:
    issued_on: dt.date | None
    fetched_on: dt.date
    units: int


class _N:
    def __init__(self, summary: FlowSummary) -> None:
        self.metrics = summary.metrics

    def has(self, key: str) -> bool:
        return PREFIX + key in self.metrics

    def m(self, key: str) -> Metric:
        return self.metrics[PREFIX + key]

    def v(self, key: str) -> float:
        return self.m(key).value

    def eur(self, key: str) -> str:
        m = self.m(key)
        ci = f" (95% CI {m.ci.low:+.2f} to {m.ci.high:+.2f})" if m.ci else ""
        return f"{m.value:+.2f} EUR/MWh{ci}"

    def share(self, key: str) -> str:
        m = self.m(key)
        ci = f" ({pct(m.ci.low)} to {pct(m.ci.high)})" if m.ci else ""
        return f"{pct(m.value)}{ci}"

    def mwh(self, key: str) -> str:
        m = self.m(key)
        ci = f" (95% CI {m.ci.low:+,.0f} to {m.ci.high:+,.0f})" if m.ci else ""
        return f"{m.value:+,.0f} MWh/day{ci}"

    def sign(self, key: str) -> int:
        """+1 / -1 when the interval excludes zero, 0 otherwise."""
        ci = self.m(key).ci
        if ci is None:
            return 0
        return 1 if ci.low > 0 else -1 if ci.high < 0 else 0


def _window(n: _N, key: str) -> str:
    m = n.m(key)
    return f"{m.window.start} to {m.window.end} · N = {m.n:,} {m.n_counts}"


def markout_figure(s: FlowSummary, cfg: FlowConfig) -> FlowFigure:
    n = _N(s)
    labels = cfg.labels()
    h0 = cfg.markouts.headline_horizon_minutes
    shown = [a for a in s.archetypes if n.has(f"{a}.markout_h{h0}_eur_mwh")]
    order = sorted(shown, key=lambda a: n.v(f"{a}.markout_h{h0}_eur_mwh"))
    fig = go.Figure()
    for k, h in enumerate(cfg.markouts.horizons_minutes):
        keys = [f"{a}.markout_h{h}_eur_mwh" for a in order]
        ms = [n.m(key) if n.has(key) else None for key in keys]
        values = [m.value if m else None for m in ms]
        fig.add_scatter(
            x=values,
            y=[labels[a] for a in order],
            mode="markers",
            name=f"+{h} min",
            marker={
                "size": 10,
                "color": charts.SERIES[k % len(charts.SERIES)],
                "symbol": HORIZON_SYMBOLS[k % len(HORIZON_SYMBOLS)],
                "line": {"color": charts.SURFACE, "width": 2},
            },
            error_x={
                "type": "data",
                "symmetric": False,
                "array": [(m.ci.high - m.value) if m and m.ci else None for m in ms],
                "arrayminus": [(m.value - m.ci.low) if m and m.ci else None for m in ms],
                "color": charts.SERIES[k % len(charts.SERIES)],
                "thickness": 1.5,
                "width": 0,
            },
            orientation="h",
            offsetgroup=str(h),
            hovertemplate="%{y}: %{x:+.2f} EUR/MWh<extra>+" + str(h) + " min</extra>",
        )
    fig.add_vline(x=0, line={"color": charts.AXIS, "width": 1})
    fig.update_layout(scattermode="group", hovermode="closest")
    fig.update_xaxes(title_text="markout, EUR/MWh (positive: price moved in the trade's favour)")
    fig.update_yaxes(showgrid=False)
    worst, best = order[0], order[-1]
    title = (
        f"{labels[best]} gain {n.v(f'{best}.markout_h{h0}_eur_mwh'):+.2f} EUR/MWh within "
        f"{h0} min of trading, while {labels[worst].lower()} lose "
        f"{abs(n.v(f'{worst}.markout_h{h0}_eur_mwh')):.2f}"
    )
    subtitle = (
        f"{_window(n, f'{best}.markout_h{h0}_eur_mwh')} · volume-weighted, both sides · "
        "whiskers: 95% block bootstrap"
    )
    fig = charts.styled(fig, title, subtitle)
    return FlowFigure("flow_markouts", title, subtitle, fig)


def last_hour_figure(s: FlowSummary, cfg: FlowConfig) -> FlowFigure:
    n = _N(s)
    labels = cfg.labels()
    minutes = cfg.liquidity.last_hour_minutes
    shown = [a for a in s.archetypes if n.has(f"{a}.share_of_last_hour_volume")]
    order = sorted(shown, key=lambda a: n.v(f"{a}.share_of_last_hour_volume"))
    names = [labels[a] for a in order]
    all_share = [n.v(f"{a}.share_of_volume") for a in order]
    late = [n.m(f"{a}.share_of_last_hour_volume") for a in order]
    fig = go.Figure()
    for a, name, x0, m in zip(order, names, all_share, late, strict=True):
        fig.add_scatter(
            x=[x0, m.value],
            y=[name, name],
            mode="lines",
            line={"color": charts.AXIS, "width": 2},
            showlegend=False,
            hoverinfo="skip",
            name=a,
        )
    fig.add_scatter(
        x=all_share,
        y=names,
        mode="markers",
        name="share of all volume",
        marker={"size": 10, "color": charts.NEUTRAL, "line": {"color": charts.SURFACE, "width": 2}},
        hovertemplate="%{y}: %{x:.1%} of all volume<extra></extra>",
    )
    fig.add_scatter(
        x=[m.value for m in late],
        y=names,
        mode="markers",
        name=f"share of volume in the last {minutes} min",
        marker={
            "size": 11,
            "color": charts.SERIES[0],
            "line": {"color": charts.SURFACE, "width": 2},
        },
        error_x={
            "type": "data",
            "symmetric": False,
            "array": [(m.ci.high - m.value) if m.ci else None for m in late],
            "arrayminus": [(m.value - m.ci.low) if m.ci else None for m in late],
            "color": charts.SERIES[0],
            "thickness": 1.5,
            "width": 0,
        },
        hovertemplate="%{y}: %{x:.1%} of last-hour volume<extra></extra>",
    )
    fig.update_xaxes(tickformat=".0%", title_text="share of traded leg volume", rangemode="tozero")
    fig.update_yaxes(showgrid=False)
    fig.update_layout(hovermode="closest")
    top = order[-1]
    title = (
        f"{labels[top]} carry {pct(n.v(f'{top}.share_of_last_hour_volume'), 0)} of the "
        f"volume traded in the last {minutes} min before gate closure"
    )
    subtitle = f"{_window(n, f'{top}.share_of_volume')} · whiskers: 95% block bootstrap"
    fig = charts.styled(fig, title, subtitle)
    return FlowFigure("flow_last_hour", title, subtitle, fig)


def net_by_hour_figure(s: FlowSummary, cfg: FlowConfig) -> FlowFigure:
    n = _N(s)
    labels = cfg.labels()
    frame = s.tables["net_by_hour"]
    order = [a for a in s.archetypes if a in set(frame.get_column("archetype").to_list())]
    z, text = [], []
    for a in order:
        part = frame.filter(pl.col("archetype") == a).sort("hour")
        values = part.get_column("net_mwh_per_day").to_list()
        z.append(values)
        text.append(
            ["suppressed (disclosure rule)" if v is None else f"{v:+,.0f} MWh/day" for v in values]
        )
    peak = max((abs(v) for row in z for v in row if v is not None), default=1.0)
    fig = go.Figure(
        go.Heatmap(
            z=z,
            x=list(range(24)),
            y=[labels[a] for a in order],
            text=text,
            hovertemplate="%{y}, delivery hour %{x}: %{text}<extra></extra>",
            colorscale=[[0.0, charts.NEGATIVE], [0.5, "#f2f2f2"], [1.0, charts.SERIES[0]]],
            zmin=-peak,
            zmax=peak,
            zmid=0,
            xgap=2,
            ygap=2,
            colorbar={"title": {"text": "net bought<br>MWh/day", "font": {"size": 12}}},
        )
    )
    fig.update_xaxes(title_text="local delivery hour", dtick=2)
    fig.update_layout(hovermode="closest")
    solar = cfg.solar_archetype
    lo, hi = cfg.liquidity.solar_hours
    key = f"{solar}.net_mwh_per_day_solar_hours"
    if n.has(key) and n.sign(key) != 0:
        verb = "net buyers" if n.sign(key) > 0 else "net sellers"
        title = (
            f"{labels[solar]} are {verb} for delivery at {lo}:00-{hi}:59, "
            f"{abs(n.v(key)):,.0f} MWh a day, after the day-ahead auction"
        )
    else:
        title = "Net intraday buying and selling by archetype and delivery hour"
    subtitle = (
        f"{_window(n, f'{solar}.share_of_volume') if n.has(f'{solar}.share_of_volume') else ''}"
        " · blue: net buyer, red: net seller · blank: suppressed by the disclosure rule"
    )
    fig = charts.styled(fig, title, subtitle, legend=False)
    return FlowFigure("flow_net_by_hour", title, subtitle, fig)


def solar_path_figure(s: FlowSummary, cfg: FlowConfig) -> FlowFigure | None:
    path = s.tables.get("solar_path")
    if path is None or path.is_empty():
        return None
    n = _N(s)
    labels = cfg.labels()
    solar = cfg.solar_archetype
    x = path.get_column("hours_from_midnight").to_list()
    fig = go.Figure()
    fig.add_scatter(
        x=x + x[::-1],
        y=path.get_column("high").to_list() + path.get_column("low").to_list()[::-1],
        fill="toself",
        fillcolor=charts.rgba(charts.SERIES[1], 0.18),
        line={"width": 0},
        hoverinfo="skip",
        showlegend=False,
    )
    fig.add_scatter(
        x=x,
        y=path.get_column("cumulative_net_mwh").to_list(),
        mode="lines",
        name=labels[solar],
        line={"color": charts.SERIES[1], "width": 2},
        hovertemplate="%{x:.2f} h: %{y:+,.0f} MWh<extra></extra>",
    )
    fig.add_hline(y=0, line={"color": charts.AXIS, "width": 1})
    fig.add_vline(x=0, line={"color": charts.AXIS, "width": 1, "dash": "dot"})
    fig.add_annotation(
        x=0,
        y=1,
        yref="paper",
        text="delivery day starts",
        showarrow=False,
        xanchor="left",
        yanchor="top",
        font={"color": charts.INK_2, "size": 12},
    )
    fig.update_xaxes(title_text="hours from local midnight of the delivery day (trade time)")
    fig.update_yaxes(title_text="cumulative net bought, MWh")
    end = path.row(-1, named=True)
    direction = "sold" if (end["cumulative_net_mwh"] or 0) < 0 else "bought"
    title = (
        f"By the last gate closure, {labels[solar].lower()} have net {direction} "
        f"{abs(end['cumulative_net_mwh'] or 0):,.0f} MWh of the delivery day in the "
        "continuous market"
    )
    subtitle = (
        f"{_window(n, f'{solar}.share_of_volume')} · mean over days of the cumulative net "
        "position · band: 95% block bootstrap"
    )
    fig = charts.styled(fig, title, subtitle, legend=False)
    return FlowFigure("flow_solar_path", title, subtitle, fig)


def build_figures(s: FlowSummary, cfg: FlowConfig) -> list[FlowFigure]:
    figures = [markout_figure(s, cfg), last_hour_figure(s, cfg), net_by_hour_figure(s, cfg)]
    path = solar_path_figure(s, cfg)
    return [*figures, path] if path else figures


def _findings(s: FlowSummary, cfg: FlowConfig) -> list[str]:
    n = _N(s)
    labels = cfg.labels()
    h = cfg.markouts.headline_horizon_minutes
    solar = cfg.solar_archetype
    lo, hi = cfg.liquidity.solar_hours
    out: list[str] = []

    key = f"{solar}.sell_markout_h{h}_eur_mwh"
    if n.has(key):
        size = n.eur(key)
        defined = n.share(f"{solar}.markout_defined_share_h{h}")
        bkey = f"{solar}.buy_markout_h{h}_eur_mwh"
        both = n.has(bkey) and n.sign(bkey) < 0
        if n.sign(key) < 0:
            buys = f" Their buy legs lose too: {n.eur(bkey)}." if both else ""
            out.append(
                f"**{labels[solar]} sell ahead of a price rise.** {h} min after a solar unit "
                f"sells, the contract trades higher: the sell legs' markout is {size}."
                f"{buys} *Implication:* solar flow is not informed flow. The side that "
                "buys from solar sellers gains that much before spread and fees, so a desk "
                "can quote tighter to it than to the market as a whole. "
                f"*Caveat:* defined for {defined} of solar volume (at least {h} min before "
                "gate closure, with a trade in the reference window). The undefined rest is "
                "not known to behave the same."
            )
        elif n.sign(key) > 0:
            out.append(
                f"**{labels[solar]} sell before the price falls.** Their sell legs' {h}-min "
                f"markout is {size}. *Implication:* solar selling carries information. "
                "Bidding against it loses on average. "
                f"*Caveat:* defined for {defined} of solar volume. Gross of costs."
            )
        else:
            out.append(
                f"**Solar selling carries no measurable short-term edge.** The sell legs' "
                f"{h}-min markout is {size}. *Implication:* taking the other side of solar "
                "flow earns nothing systematic before costs. "
                f"*Caveat:* defined for {defined} of solar volume."
            )

    fkey = f"{FOREIGN}.markout_h{h}_eur_mwh"
    lkey = f"{FOREIGN}.share_of_last_hour_volume"
    if n.has(fkey) and n.has(lkey):
        late = n.share(lkey)
        if n.sign(fkey) > 0:
            out.append(
                f"**Foreign flow is the informed side.** Counterparties across the border "
                f"(via SIDC) gain {n.eur(fkey)} within {h} min, and they take {late} of the "
                "volume in the last hour before gate closure. Markouts sum to zero across "
                "the two legs of a trade, so Iberian participants as a whole pay this. "
                "*Implication:* a local desk quoting into cross-border flow near gate "
                "closure should widen or skew its quotes. *Caveat:* markouts are gross of "
                "costs. Foreign means a blank side in OMIE's file, a counterparty outside "
                "MIBEL (reports/qa.md, section 17)."
            )
        else:
            out.append(
                f"**Foreign flow carries no edge.** Cross-border counterparties' {h}-min "
                f"markout is {n.eur(fkey)}, while they take {late} of last-hour volume. "
                "*Implication:* cross-border liquidity near gate closure is not toxic to "
                "quote against. *Caveat:* foreign means a blank side in OMIE's file, a "
                "counterparty outside MIBEL (reports/qa.md, section 17)."
            )

    nkey = f"{solar}.net_mwh_per_day_solar_hours"
    if n.has(nkey):
        size = n.mwh(nkey)
        if n.sign(nkey) < 0:
            out.append(
                f"**Solar units sell midday energy intraday.** For delivery at {lo}:00-{hi}:59 "
                f"they are net sellers in the continuous market: {size}. *Implication:* "
                "midday intraday supply has a predictable seller. A battery that charges "
                "midday can buy into that flow rather than in the day-ahead auction. "
                "*Caveat:* the register is a snapshot, and units tagged solar can belong to "
                "portfolios that also hold other assets."
            )
        elif n.sign(nkey) > 0:
            out.append(
                f"**Solar units buy back midday energy intraday.** For delivery at "
                f"{lo}:00-{hi}:59 they are net buyers: {size}, consistent with buying back "
                "day-ahead sales that their updated forecasts no longer support. "
                "*Implication:* midday shortfalls are bought intraday. A seller of midday "
                "energy, such as a battery discharging, meets a predictable buyer. "
                "*Caveat:* the register is a snapshot, and units tagged solar can belong "
                "to portfolios that also hold other assets."
            )
        else:
            out.append(
                f"**Solar units' midday intraday position has no consistent sign.** Net "
                f"bought for delivery at {lo}:00-{hi}:59: {size}. *Implication:* solar "
                "intraday flow is not a one-way bet across days. It follows each day's "
                "forecast error. *Caveat:* the register is a snapshot."
            )
    return out


def _profile(s: FlowSummary, cfg: FlowConfig) -> str:
    n = _N(s)
    labels = cfg.labels()
    rows = []
    for a in s.archetypes:

        def cell(stat: str, a: str = a) -> str:
            key = f"{a}.{stat}"
            return pct(n.v(key)) if n.has(key) else "n/a"

        turnover = f"{a}.turnover"
        rows.append(
            [
                labels[a],
                "n/a" if a == FOREIGN else f"{s.agents[a]:,}",
                cell("share_of_volume"),
                cell("share_of_last_hour_volume"),
                cell("own_last_hour_share"),
                cell("buy_share"),
                cell("two_sided_share"),
                fmt(n.v(turnover), 1) if n.has(turnover) else "n/a",
                cell("solar_hours_share"),
                cell("cross_border_share"),
                cell("self_trade_share"),
            ]
        )
    lo, hi = cfg.liquidity.solar_hours
    return table(
        [
            "Archetype",
            "Agents",
            "Share of volume",
            f"Share of last-{cfg.liquidity.last_hour_minutes}-min volume",
            "Own volume in last hour",
            "Buy share",
            "Two-sided unit-contracts",
            "Turnover",
            f"Volume for hours {lo}-{hi}",
            "With a foreign counterparty",
            "Self-trades",
        ],
        rows,
    )


def _signed(value: float) -> str:
    return "0.00" if abs(value) < 0.005 else f"{value:+.2f}"


def _signed_ci(m: Metric) -> str:
    ci = f" ({_signed(m.ci.low)} to {_signed(m.ci.high)})" if m.ci else ""
    return _signed(m.value) + ci


def _markout_rows(s: FlowSummary, cfg: FlowConfig) -> str:
    n = _N(s)
    labels = cfg.labels()
    h0 = cfg.markouts.headline_horizon_minutes
    rows = []
    for a in s.archetypes:
        row: list[str] = [labels[a]]
        for h in cfg.markouts.horizons_minutes:
            key = f"{a}.markout_h{h}_eur_mwh"
            row.append(_signed_ci(n.m(key)) if n.has(key) else "n/a")
        defined = f"{a}.markout_defined_share_h{h0}"
        row.append(pct(n.v(defined)) if n.has(defined) else "n/a")
        for side in ("buy", "sell"):
            key = f"{a}.{side}_markout_h{h0}_eur_mwh"
            row.append(_signed(n.v(key)) if n.has(key) else "suppressed")
        rows.append(row)
    return table(
        [
            "Archetype",
            *(f"+{h} min (95% CI)" for h in cfg.markouts.horizons_minutes),
            f"Defined at +{h0} min",
            f"Buy legs +{h0}",
            f"Sell legs +{h0}",
        ],
        rows,
    )


def _late_rows(s: FlowSummary, cfg: FlowConfig) -> str:
    n = _N(s)
    labels = cfg.labels()
    h0 = cfg.markouts.headline_horizon_minutes
    rows = []
    for a in s.archetypes:
        share, value = f"{a}.late_share_h{h0}", f"{a}.markout_vs_id1_h{h0}_eur_mwh"
        if n.has(share) and n.has(value):
            rows.append([labels[a], pct(n.v(share)), _signed_ci(n.m(value))])
    return table(
        [
            "Archetype",
            f"Volume less than {h0} min before gate closure",
            "side x (ID1_gct - price), EUR/MWh (95% CI)",
        ],
        rows,
    )


def _bucket_rows(s: FlowSummary, cfg: FlowConfig) -> str:
    labels = cfg.labels()
    h0 = cfg.markouts.headline_horizon_minutes
    frame = s.tables["markouts_by_bucket"].filter(pl.col("horizon_minutes") == h0)
    buckets = bucket_labels(cfg.markouts.bucket_edges_minutes)
    rows = []
    for bucket in buckets:
        row: list[str] = [bucket]
        for a in s.archetypes:
            cell = frame.filter((pl.col("archetype") == a) & (pl.col("bucket") == bucket))
            value = cell.get_column("markout_eur_mwh").to_list() if cell.height else [None]
            row.append("-" if value[0] is None else _signed(value[0]))
        rows.append(row)
    return table(["Minutes to gate closure", *(labels[a] for a in s.archetypes)], rows)


def render(
    s: FlowSummary,
    figures: list[FlowFigure],
    cfg: FlowConfig,
    register: RegisterInfo,
    *,
    generated_on: dt.date,
    images: bool,
) -> str:
    n = _N(s)
    labels = cfg.labels()
    key = f"{FOREIGN}.share_of_volume"
    head = n.m(key) if n.has(key) else next(iter(s.metrics.values()))
    rule = cfg.disclosure
    merged = (
        ", ".join(f"{labels[a]} into {labels[t]}" for a, t in sorted(s.merged.items())) or "none"
    )
    issued = register.issued_on.isoformat() if register.issued_on else "not printed"
    lines = [
        "# Participant flow (Phase 4)",
        "",
        f"Produced by `gateclosure flow` on {generated_on}. Every number below is read from "
        "`reports/results.json`. Tables are in `reports/flow/*.csv`. Results are published "
        "by archetype only: no firm, agent or unit appears.",
        "",
        f"- **Window:** complete delivery days {head.window.start} to {head.window.end} "
        f"(N = {head.n:,} days). Trades with a leg in {cfg.reference_zone} and a known "
        "timestamp.",
        f"- **Archetypes** come from OMIE's register of offering units "
        '(LISTA_UNIDADES, https://www.omie.es/en/list-agents, "List of units"), issued '
        f"{issued} and fetched {register.fetched_on}, {register.units:,} units. Each unit "
        "is classified by its technology column (`config/flow.yaml`). The register covers "
        f"{pct(n.v('register.registered_share'))} of the volume traded by Iberian agents, and "
        f'the rest is "{labels["unregistered"]}". The blank side of a cross-border trade '
        f'is "{labels[FOREIGN]}".',
        f"- **Disclosure rule:** a group or table cell is shown only if at least "
        f"{rule.min_agents} agents trade in it and none holds more than "
        f"{pct(rule.max_top_agent_share, 0)} of its volume. Archetypes merged: {merged}. "
        f"Cells left empty: {s.suppressed_cells}, counting those left empty only because "
        "published totals would otherwise give an empty cell away.",
        "- **Self-trades** (same agent on both sides) move energy between one firm's "
        "units. They are "
        + ("left out of every flow statistic" if cfg.exclude_self_trades else "included")
        + ", and their share is reported per archetype.",
        "- **Intervals:** 95% percentile intervals from "
        + resampling_text(
            next((m.ci.block_days for m in s.metrics.values() if m.ci is not None), 1)
        )
        + ".",
        "- **What this cannot show:** OMIE publishes trades, not orders, so nothing here "
        "says who was the aggressor. A unit's technology does not say how its owner trades "
        "it, and the register is today's list, so units retired earlier are unregistered.",
        "",
        "## Findings",
        "",
    ]
    lines += [f"{i}. {text}" for i, text in enumerate(_findings(s, cfg), start=1)]
    lines += ["", "## Archetypes", "", _profile(s, cfg), ""]
    lines += [
        "Turnover is traded volume over the absolute net position per unit and contract: "
        "1 means one-way trading, higher values mean round trips. Two-sided unit-contracts "
        "are those a unit both bought and sold.",
        "",
    ]
    for fig in figures:
        page = f"{FIGURES_DIR}/{fig.name}.html"
        picture = (
            f"![{fig.title}]({FIGURES_DIR}/{fig.name}.png)\n\n[Interactive version]({page})"
            if images
            else f"*Interactive chart: [{page}]({page}). No PNG in this run (`--no-images`).*"
        )
        lines += [f"## {fig.title}", "", picture, "", f"*{fig.subtitle}*", ""]
        if fig.name == "flow_markouts":
            h0 = cfg.markouts.headline_horizon_minutes
            hw = cfg.markouts.half_window_minutes
            lines += [
                "markout_h = side x (reference_h - price), side +1 for a buy and -1 for a "
                f"sell. Here reference_h is the contract's VWAP in [t + h - {hw:g} min, t + h + "
                f"{hw:g} min], a window that starts after the trade. Positive: the price moved "
                "in the leg's favour. A trade less than h min before gate closure has no later "
                "price to compare with, so it has no markout at h.",
                "",
                _markout_rows(s, cfg),
                "",
                f"Markout at +{h0} min by minutes to gate closure at the trade (EUR/MWh, "
                "intervals in `reports/flow/markouts_by_bucket.csv`, '-' suppressed or no "
                "volume):",
                "",
                _bucket_rows(s, cfg),
                "",
                f"For a trade less than {h0} min before gate closure the SPEC compares the "
                "price with ID1_gct, the VWAP of the last hour, instead. That average can "
                "include trades made before the trade, and the trade itself, so it is not a "
                "later move. It is reported apart and never pooled with the markout:",
                "",
                _late_rows(s, cfg),
                "",
            ]
    coverage = s.tables["coverage_by_month"]
    shares = coverage.get_column("registered_share")
    low = coverage.row(int(shares.arg_min() or 0), named=True)
    high = coverage.row(int(shares.arg_max() or 0), named=True)
    lines += [
        "## Register coverage by month",
        "",
        "The register lists the units that exist today, so a unit retired before the "
        "snapshot counts as unregistered. Volume of registered units runs from "
        f"{pct(low['registered_share'])} ({low['month']:%Y-%m}) to "
        f"{pct(high['registered_share'])} ({high['month']:%Y-%m}).",
        "",
        table(
            ["Month", "Days", "Volume of registered units", "Technology in no list"],
            [
                [
                    f"{r['month']:%Y-%m}",
                    r["days"],
                    pct(r["registered_share"]),
                    pct(r["unmapped_share"]),
                ]
                for r in coverage.iter_rows(named=True)
            ],
        ),
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


def write_report(
    s: FlowSummary,
    cfg: FlowConfig,
    register: RegisterInfo,
    reports_dir: Path,
    *,
    generated_on: dt.date,
    render_images: bool = True,
) -> list[FlowFigure]:
    figures = build_figures(s, cfg)
    for f in figures:
        charts.save_html(
            f.fig,
            reports_dir / FIGURES_DIR / f"{f.name}.html",
            title=f.title,
            subtitle=f.subtitle,
            div_id=f.name,
        )
        if render_images:
            charts.save_png(
                f.fig,
                reports_dir / FIGURES_DIR / f"{f.name}.png",
                width=cfg.charts.width_px,
                height=cfg.charts.height_px,
                scale=cfg.charts.scale,
            )
    tables = reports_dir / TABLES_DIR
    tables.mkdir(parents=True, exist_ok=True)
    for name, frame in s.tables.items():
        if not frame.is_empty():
            frame.write_csv(tables / f"{name}.csv", float_precision=4)
    text = render(s, figures, cfg, register, generated_on=generated_on, images=render_images)
    (reports_dir / "flow.md").write_bytes(text.encode("utf-8"))
    return figures
