"""reports/backtest.md, its charts, and the assumptions table shared with the README.

Every number in the text comes from results.json. Chart data come from the tables written to
reports/backtest/*.csv. The assumptions table renders the configuration itself (SPEC rule 9).
Wording that depends on a sign or an interval is chosen from the numbers.
"""

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import plotly.graph_objects as go
import polars as pl

from gateclosure.report import charts
from gateclosure.report.markdown import date_list, fmt, metric_cells, pct, table
from gateclosure.report.results import Metric, Results
from gateclosure.stats.bootstrap import resampling_text
from gateclosure.strategy.config import BACKTEST_CONFIG_NAME, AssetConfig, BacktestConfig
from gateclosure.strategy.summary import PREFIX, bucket_labels, value_token

FIGURES_DIR = "figures"
TABLES_DIR = "backtest"
README_BEGIN = "<!-- backtest-assumptions:begin -->"
README_END = "<!-- backtest-assumptions:end -->"
BENCH_LABELS = {
    "B0": "B0 day-ahead only (ex post)",
    "B1": "B1 B0 + intraday auctions (ex post)",
    "B2": "B2 B0 + continuous, M0 naive fills",
    "B3": "B3 B0 + continuous, M1 taker fills (headline)",
    "B4_M2": "B4 B0 + continuous, M2 passive fills",
    "B4_M3": "B4 B0 + continuous, M3 hybrid fills",
    "B5": "B5 perfect foresight, one price per quarter-hour (ID3_gct), no costs",
}
TAKER_LEVEL = {"mark": "mark", "last": "last trade before t", "window": "window VWAP"}
SENSITIVITY_LABELS = {
    "participation_cap": "Participation cap π",
    "step_minutes": "Decision step Δ (min)",
    "duration_hours": "Duration (h, at 10 MW)",
    "fee_eur_mwh_per_side": "Fee (EUR/MWh per side)",
    "degradation_eur_per_mwh_discharged": "Degradation (EUR/MWh discharged)",
    "half_spread_scale": "Half-spread (x the estimate)",
    "taker_price": "Taker fill priced from",
}


class _Numbers:
    def __init__(self, results: Results) -> None:
        self.metrics = results.metrics

    def has(self, key: str) -> bool:
        return PREFIX + key in self.metrics

    def m(self, key: str) -> Metric:
        return self.metrics[PREFIX + key]

    def v(self, key: str) -> float:
        return self.m(key).value

    def k(self, key: str) -> str:
        """Thousands of EUR, e.g. '93.7k'."""
        return f"{self.v(key) / 1000:,.1f}k"

    def ci_k(self, key: str) -> str:
        ci = self.m(key).ci
        return f"{ci.low / 1000:,.1f}k to {ci.high / 1000:,.1f}k" if ci else "n/a"

    def pct(self, key: str) -> str:
        return pct(self.v(key))

    def above_zero(self, key: str) -> bool:
        ci = self.m(key).ci
        return ci is not None and ci.low > 0

    def below_zero(self, key: str) -> bool:
        ci = self.m(key).ci
        return ci is not None and ci.high < 0


def _window(n: _Numbers, key: str) -> str:
    m = n.m(key)
    return f"{m.window.start} to {m.window.end} · N = {m.n:,} {m.n_counts}"


# Assumptions --------------------------------------------------------------------------------


def residual_imbalance_text(n: "_Numbers") -> str:
    """How much of the headline's residual imbalance met a published price."""
    total, proxy = "b3.imbalance_mwh_per_day", "b3.imbalance_proxy_mwh_per_day"
    if not (n.has(total) and n.has(proxy)) or n.v(total) <= 0:
        return ""
    published = 1.0 - n.v(proxy) / n.v(total)
    return (
        f"For B3, {published:.1%} of the residual imbalance "
        f"({n.v(total):.3f} MWh/day) was settled at published imbalance prices, at a cost of "
        f"{n.v('b3.imbalance_cost_eur_per_day'):.1f} EUR/day."
    )


def imbalance_settlement_text(cfg: BacktestConfig) -> str:
    premium = f"{cfg.settlement.imbalance_premium_eur_mwh:g}"
    proxy = (
        f"short pays max(DA, ID1_gct) + {premium}, long receives min(DA, ID1_gct) - {premium} "
        "EUR/MWh"
    )
    if cfg.settlement.imbalance_prices == "esios":
        return (
            "settled residual at REE's published imbalance prices per 15 min (e·sios: a long "
            "position receives the up price, a short one pays the down price, P.O. 14.4). "
            f"Where none is published, a proxy: {proxy}"
        )
    return f"settled residual at a proxy: {proxy}"


def assumptions_rows(asset: AssetConfig, cfg: BacktestConfig) -> list[list[str]]:
    eta = asset.one_way_efficiency
    sens = cfg.sensitivities

    def values(items: Sequence[float]) -> str:
        return " / ".join(f"{v:g}" for v in items) or "none"

    fee = operator_fee_text(asset) + (
        f". On top, {asset.fee_eur_mwh_per_side:g} EUR/MWh per side in every market"
        if asset.fee_eur_mwh_per_side
        else ". No fee per MWh traded"
    )
    return [
        [
            "Asset",
            f"{asset.power_mw:g} MW / {asset.energy_mwh:g} MWh battery "
            f"({asset.duration_hours:g} h at full power)",
            "assets",
        ],
        [
            "Round-trip efficiency",
            f"{pct(asset.round_trip_efficiency, 0)}, split as sqrt = {pct(eta)} each way",
            "assets",
        ],
        [
            "State of charge",
            f"{pct(asset.soc_min_share, 0)} to {pct(asset.soc_max_share, 0)}. Each day starts "
            f"at {pct(asset.initial_soc_share, 0)}, and every plan aims to end it at "
            f"{pct(asset.terminal_soc_share, 0)} (missing that costs "
            f"{cfg.strategy.terminal_soc_penalty_eur_mwh:,.0f} EUR/MWh in the LP). Energy "
            "the battery still holds above or below that at the end of the day is valued at "
            "the day's mean day-ahead price, net of the efficiency loss (and of degradation "
            "for a surplus)",
            "assets + backtest:strategy, settlement",
        ],
        [
            "Dispatch",
            "quarter-hour by quarter-hour, in delivery order. Once a gate closes, the battery "
            "follows the final position as closely as its power, state of charge and cycle "
            "budget allow, "
            "and that quarter-hour is fixed for every later plan. Within a quarter-hour it may "
            "switch direction, but charge plus discharge never exceeds its rated power",
            "assets",
        ],
        [
            "Cycles",
            f"at most {asset.max_cycles_per_day:g} per day (energy drawn from the cells / "
            "capacity)",
            "assets",
        ],
        [
            "Degradation",
            f"{asset.degradation_eur_per_mwh_discharged:g} EUR/MWh discharged",
            "assets",
        ],
        ["Fees", fee, "assets"],
        ["Minimum order", f"{asset.min_order_mw:g} MW (orders are rounded down)", "assets"],
        ["Reference zone", cfg.reference_zone, "backtest:reference_zone"],
        [
            "Decision steps",
            f"every {cfg.replay.step_minutes} min (UTC grid) from contract opening to the last "
            "gate closure. No orders during auction halts. A decision at t sees only trades "
            "before t",
            "backtest:replay",
        ],
        [
            "Mark",
            f"VWAP of the last {cfg.mark.vwap_window_minutes} min before t, else the last "
            "trade, else day-ahead. A contract whose last trade is older than "
            f"{cfg.mark.max_mark_age_minutes} min is not traded",
            "backtest:mark",
        ],
        [
            "Half-spread",
            f"Roll estimator on trade-to-trade price changes over the last "
            f"{cfg.costs.roll_window_minutes} min (at least {cfg.costs.roll_min_pairs} pairs, "
            "negative autocovariance), otherwise the median |price change| of "
            + (
                "price-changing pairs"
                if cfg.costs.fallback_statistic == "median_nonzero_abs_change"
                else "all pairs"
            )
            + f" under {cfg.costs.fallback_pair_seconds} s apart, by minutes to gate closure, "
            f"from the {cfg.costs.fallback_lookback_days} delivery days ending "
            f"{cfg.costs.fallback_lag_days} days before the traded day",
            "backtest:costs",
        ],
        [
            "Volatility sigma",
            f"std of trade-to-trade price changes over the same window (at least "
            f"{cfg.costs.sigma_min_changes}), else the same kind of fallback",
            "backtest:costs",
        ],
        [
            "Fill models",
            f"M1 price = {TAKER_LEVEL[cfg.fills.taker_price]} ± (half-spread + kappa sigma "
            f"sqrt(q/V)), kappa = {cfg.fills.impact_kappa:g}. "
            f"Fills at most π = {pct(cfg.fills.participation_cap, 0)} of the volume V in "
            f"[t, t + Δ), M2 passive limit at mark ∓ half-spread, M3 switches to M1 "
            f"{cfg.fills.hybrid_switch_minutes} min before gate closure",
            "backtest:fills",
        ],
        [
            "Order rule",
            f"re-solve the LP each step. Send the change only if it beats doing nothing by "
            f"more than {cfg.strategy.hysteresis_eur:g} EUR after costs",
            "backtest:strategy",
        ],
        [
            "Imbalance",
            f"LP penalty {cfg.strategy.imbalance_penalty_eur_mwh:,.0f} EUR/MWh. "
            + imbalance_settlement_text(cfg),
            "backtest:strategy, settlement",
        ],
        *(
            [
                [
                    "Expected-imbalance variant (B3_EXP)",
                    f"B3 whose decisions price an open position at the mark ± its expected "
                    f"imbalance premium against the late price ({exp.reference_index}), by "
                    f"local delivery hour, from the {exp.lookback_days} delivery days ending "
                    f"{exp.lag_days} days before the day traded, floored at "
                    f"{exp.min_premium_eur_mwh:g} EUR/MWh. Dispatch and settlement as B3",
                    "backtest:sensitivities",
                ]
            ]
            if (exp := sens.expected_imbalance) is not None
            else []
        ),
        [
            "Sensitivities",
            f"π {values(sens.participation_cap)}. Δ {values(sens.step_minutes)} min. Duration "
            f"{values(sens.duration_hours)} h. Fee {values(sens.fee_eur_mwh_per_side)}. "
            f"Degradation {values(sens.degradation_eur_per_mwh_discharged)}. Half-spread x "
            f"{values(sens.half_spread_scale)}. Taker fill priced from "
            f"{' / '.join(sens.taker_price) or 'none'}",
            "backtest:sensitivities",
        ],
    ]


def operator_fee_text(asset: AssetConfig) -> str:
    """OMIE's fixed operator fee as configured, per year and per MW of nameplate power."""
    if not asset.operator_fees:
        return "no operator fee configured"
    share = asset.operator_fee_availability_share
    parts = [
        f"{fee.eur_per_mw_month:g} EUR per MW of available power per month from "
        f"{fee.effective_from} ({12 * share * fee.eur_per_mw_month:,.0f} EUR/MW/yr at "
        f"{100 * share:g}% availability)"
        for fee in asset.operator_fees
    ]
    return "OMIE operator fee " + ", then ".join(parts)


def assumptions_table(asset: AssetConfig, cfg: BacktestConfig) -> str:
    def one(source: str) -> str:
        file, _, keys = source.strip().partition(":")
        name = cfg.asset if file == "assets" else BACKTEST_CONFIG_NAME
        label = f"`config/{file}/{name}.yaml`"
        if keys:
            label += " (" + ", ".join(f"`{key.strip()}`" for key in keys.split(",")) + ")"
        return label

    def where(source: str) -> str:
        """'assets + backtest:strategy, settlement' names two files, the second with keys."""
        return " and ".join(one(part) for part in source.split("+"))

    rows = [[name, value, where(source)] for name, value, source in assumptions_rows(asset, cfg)]
    return table(["Assumption", "Value", "Config"], rows)


def inject_readme(readme: str, block: str) -> str:
    start, end = readme.find(README_BEGIN), readme.find(README_END)
    if start < 0 or end < start:
        raise ValueError(f"README lacks the {README_BEGIN} / {README_END} markers")
    return readme[: start + len(README_BEGIN)] + "\n" + block.strip() + "\n" + readme[end:]


# Charts -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Figure:
    name: str
    title: str
    subtitle: str
    fig: go.Figure


def _bar_error(n: _Numbers, key: str) -> dict[str, object]:
    ci = n.m(key).ci
    if ci is None:
        return {}
    v = n.v(key)
    return {
        "error_y": {
            "type": "data",
            "symmetric": False,
            "array": [ci.high - v],
            "arrayminus": [v - ci.low],
            "color": charts.INK_2,
            "thickness": 1.5,
            "width": 6,
        }
    }


def _label_above(fig: go.Figure, n: _Numbers, x: str, key: str) -> None:
    """The bar's value above its whisker, so the label never sits on the error bar."""
    value = n.v(key)
    ci = n.m(key).ci
    fig.add_annotation(
        x=x,
        y=max(value, ci.high) if ci else value,
        text=f"{value / 1000:,.1f}k",
        showarrow=False,
        yanchor="bottom",
        yshift=4,
        font={"color": charts.INK},
    )


def waterfall(n: _Numbers) -> Figure | None:
    if not (n.has("b0.eur_per_mw_year") and n.has("b3.eur_per_mw_year")):
        return None
    b0, b3 = n.v("b0.eur_per_mw_year"), n.v("b3.eur_per_mw_year")
    fig = go.Figure()

    def total(label: str, key: str, color: str) -> None:
        value = n.v(key)
        fig.add_bar(
            x=[label],
            y=[value],
            marker={"color": color, "line": {"color": charts.SURFACE, "width": 2}},
            showlegend=False,
            hovertemplate=f"{key.split('.')[0].upper()}: %{{y:,.0f}} EUR/MW/yr<extra></extra>",
            **_bar_error(n, key),
        )
        _label_above(fig, n, label, key)

    uplift = b3 - b0
    total("B0<br>day-ahead only", "b0.eur_per_mw_year", charts.NEUTRAL)
    fig.add_bar(
        x=["+ continuous<br>(M1 taker)"],
        y=[abs(uplift)],
        base=[min(b0, b3)],
        marker={"color": charts.SERIES[2] if uplift >= 0 else charts.NEGATIVE},
        text=[f"{uplift / 1000:+,.1f}k"],
        textposition="outside",
        showlegend=False,
        hovertemplate="B3 - B0: %{customdata:,.0f} EUR/MW/yr<extra></extra>",
        customdata=[uplift],
    )
    total("B3<br>headline", "b3.eur_per_mw_year", charts.SERIES[0])
    if n.has("b2.eur_per_mw_year"):
        b2 = n.v("b2.eur_per_mw_year")
        fig.add_bar(
            x=["+ naive fills<br>(M0 inflation)"],
            y=[abs(b2 - b3)],
            base=[min(b2, b3)],
            marker={
                "color": charts.rgba(charts.SERIES[1], 0.35),
                "pattern": {"shape": "/", "fgcolor": charts.SERIES[1], "solidity": 0.4},
                "line": {"color": charts.SERIES[1], "width": 1},
            },
            text=[f"{(b2 - b3) / 1000:+,.1f}k"],
            textposition="outside",
            showlegend=False,
            hovertemplate="B2 - B3: %{customdata:,.0f} EUR/MW/yr<extra></extra>",
            customdata=[b2 - b3],
        )
        fig.add_bar(
            x=["B2<br>naive backtest"],
            y=[b2],
            marker={
                "color": charts.rgba(charts.SERIES[1], 0.35),
                "pattern": {"shape": "/", "fgcolor": charts.SERIES[1], "solidity": 0.4},
                "line": {"color": charts.SERIES[1], "width": 1},
            },
            showlegend=False,
            hovertemplate="B2: %{y:,.0f} EUR/MW/yr<extra></extra>",
            **_bar_error(n, "b2.eur_per_mw_year"),
        )
        _label_above(fig, n, "B2<br>naive backtest", "b2.eur_per_mw_year")
    if n.has("b5.eur_per_mw_year"):
        fig.add_bar(
            x=["B5<br>perfect foresight,<br>one price per QH"],
            y=[n.v("b5.eur_per_mw_year")],
            marker={"color": charts.SURFACE, "line": {"color": charts.INK, "width": 1.5}},
            showlegend=False,
            hovertemplate="B5: %{y:,.0f} EUR/MW/yr<extra></extra>",
            **_bar_error(n, "b5.eur_per_mw_year"),
        )
        _label_above(fig, n, "B5<br>perfect foresight,<br>one price per QH", "b5.eur_per_mw_year")
    direction = "adds" if uplift >= 0 else "loses"
    title = (
        f"Continuous trading with taker fills {direction} {abs(uplift) / 1000:,.1f}k EUR/MW/yr "
        "over day-ahead alone"
    )
    if n.has("inflation_b2_over_b3_share"):
        title += (
            f". Naive fills would report {n.pct('inflation_b2_over_b3_share')} more than the "
            "taker model"
        )
    subtitle = (
        f"{_window(n, 'b3.eur_per_mw_year')} · bars: EUR per MW per year. Whiskers: 95% "
        "block bootstrap. Hatched: not achievable"
    )
    fig.update_layout(barmode="overlay", bargap=0.35)
    fig.update_yaxes(title_text="EUR per MW per year", rangemode="tozero")
    charts.styled(fig, title, subtitle, legend=False)
    return Figure("backtest_waterfall", title, subtitle, fig)


def monthly(n: _Numbers, frame: pl.DataFrame) -> Figure | None:
    shown = [v for v in ("B0", "B3", "B5") if v in set(frame.get_column("variant").to_list())]
    if "B3" not in shown or "B0" not in shown:
        return None
    data = frame.with_columns(
        (pl.col("pnl_eur_per_mw") / pl.col("days") * 365.0).alias("eur_per_mw_year")
    ).sort("month")
    wide = data.pivot(on="variant", index="month", values="eur_per_mw_year").sort("month")
    above = (wide.get_column("B3") > wide.get_column("B0")).sum()
    months = wide.height
    fig = go.Figure()
    colors = {"B0": charts.NEUTRAL, "B3": charts.SERIES[0], "B5": charts.INK}
    dashes = {"B0": "solid", "B3": "solid", "B5": "dot"}
    for variant in shown:
        part = data.filter(pl.col("variant") == variant)
        fig.add_scatter(
            x=part.get_column("month").to_list(),
            y=part.get_column("eur_per_mw_year").to_list(),
            mode="lines+markers",
            name=BENCH_LABELS[variant],
            line={"color": colors[variant], "width": 2, "dash": dashes[variant]},
            marker={"size": 8, "line": {"color": charts.SURFACE, "width": 2}},
            hovertemplate="%{x|%b %Y}: %{y:,.0f} EUR/MW/yr<extra>" + variant + "</extra>",
        )
    if above == months:
        title = "Continuous trading beats day-ahead alone in every month"
    elif above == 0:
        title = "Continuous trading never beats day-ahead alone in a month"
    else:
        title = "Continuous trading beats day-ahead alone in most but not all months"
    subtitle = f"{_window(n, 'b3.eur_per_mw_year')} · each month annualised: P&L / MW / days x 365"
    fig.update_yaxes(title_text="EUR per MW per year", rangemode="tozero")
    fig.update_xaxes(dtick="M1", tickformat="%b<br>%Y")
    charts.styled(fig, title, subtitle)
    return Figure("backtest_monthly", title, subtitle, fig)


def fills(n: _Numbers, frame: pl.DataFrame, edges: Sequence[int]) -> Figure | None:
    shown = [v for v in ("B3", "B4_M2", "B4_M3") if v in set(frame.get_column("variant").to_list())]
    if not shown:
        return None
    labels = bucket_labels(edges)
    fig = charts.subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.12,
        subplot_titles=("Share of filled energy", "Fill price against the mark (EUR/MWh)"),
    )
    names = {"B3": "M1 taker (B3)", "B4_M2": "M2 passive", "B4_M3": "M3 hybrid"}
    for i, variant in enumerate(shown):
        part = frame.filter(pl.col("variant") == variant).sort("bucket")
        color = charts.SERIES[i]
        fig.add_bar(
            x=labels,
            y=part.get_column("filled_share").to_list(),
            name=names[variant],
            marker={"color": color, "line": {"color": charts.SURFACE, "width": 2}},
            legendgroup=variant,
            row=1,
            col=1,
            hovertemplate="%{x} min: %{y:.1%}<extra>" + names[variant] + "</extra>",
        )
        fig.add_scatter(
            x=labels,
            y=part.get_column("slippage_eur_per_mwh").to_list(),
            name=names[variant],
            mode="lines+markers",
            line={"color": color, "width": 2},
            marker={"size": 8, "line": {"color": charts.SURFACE, "width": 2}},
            legendgroup=variant,
            showlegend=False,
            row=2,
            col=1,
            hovertemplate="%{x} min: %{y:.2f} EUR/MWh<extra>" + names[variant] + "</extra>",
        )
    fig.update_yaxes(tickformat=".0%", row=1, col=1)
    fig.update_yaxes(zeroline=True, zerolinecolor=charts.AXIS, row=2, col=1)
    fig.update_xaxes(title_text="Minutes to gate closure when the order was sent", row=2, col=1)
    title = "Where the continuous fills happen, and what they cost against the mark"
    if n.has("b3.fill_share_last_60min"):
        title = (
            f"{n.pct('b3.fill_share_last_60min')} of taker fills come in the last hour before "
            "gate closure"
        )
        if n.has("b4_m2.fill_share_last_60min"):
            title += f", {n.pct('b4_m2.fill_share_last_60min')} of passive fills"
    subtitle = (
        f"{_window(n, 'b3.eur_per_mw_year')} · buckets include their upper edge · positive "
        "cost: worse than the mark"
    )
    fig.update_layout(barmode="group")
    charts.styled(fig, title, subtitle)
    return Figure("backtest_fills", title, subtitle, fig)


# Markdown -----------------------------------------------------------------------------------


def _scorecard(n: _Numbers, benches: Sequence[str]) -> str:
    rows = []
    for b in benches:
        k = b.lower()
        if not n.has(f"{k}.eur_per_mw_year"):
            continue
        cost = (
            fmt(n.v(f"{k}.execution_cost_eur_per_mwh"), 2)
            if n.has(f"{k}.execution_cost_eur_per_mwh")
            else "n/a"
        )
        rows.append(
            [
                BENCH_LABELS[b],
                n.k(f"{k}.eur_per_mw_year"),
                n.ci_k(f"{k}.eur_per_mw_year"),
                fmt(n.v(f"{k}.cycles_per_day"), 2),
                fmt(n.v(f"{k}.throughput_mwh_per_day"), 1),
                fmt(n.v(f"{k}.daily_pnl_p5_eur"), 0),
                fmt(n.v(f"{k}.daily_pnl_p95_eur"), 0),
                fmt(n.v(f"{k}.worst_day_pnl_eur"), 0),
                fmt(n.v(f"{k}.imbalance_mwh_per_day"), 3),
                cost,
            ]
        )
    return table(
        [
            "Benchmark",
            "EUR/MW/yr",
            "95% CI",
            "Cycles/day",
            "Discharged MWh/day",
            "Daily P&L P5",
            "P95",
            "Worst day",
            "Residual imbalance MWh/day",
            "Execution cost EUR/MWh",
        ],
        rows,
    )


def _metric_rows(n: _Numbers, rows: Sequence[tuple[str, str, bool]]) -> str:
    out = [
        [label, *metric_cells(n.m(key), share=share)] for key, label, share in rows if n.has(key)
    ]
    return table(["Statistic", "Value", "95% CI", "N", "Window"], out)


def _sensitivity(n: _Numbers, frame: pl.DataFrame) -> str:
    rows = []
    for row in frame.iter_rows(named=True):
        b3_key = row["b3_key"].removeprefix(PREFIX)
        up_key = row["uplift_key"].removeprefix(PREFIX)
        if not (n.has(b3_key) and n.has(up_key)):
            continue
        value = row["value"] + (" (default)" if row["is_default"] else "")
        rows.append(
            [
                SENSITIVITY_LABELS.get(row["parameter"], row["parameter"]),
                value,
                n.k(b3_key),
                n.ci_k(b3_key),
                n.k(up_key),
                n.ci_k(up_key),
            ]
        )
    return table(
        ["Parameter", "Value", "B3 EUR/MW/yr", "95% CI", "B3 - B0 EUR/MW/yr", "95% CI"], rows
    )


def expected_imbalance_section(n: _Numbers, cfg: BacktestConfig) -> list[str]:
    """B3_EXP against B3, when the sensitivity ran."""
    exp = cfg.sensitivities.expected_imbalance
    diff = "b3_exp_minus_b3_eur_per_mw_year"
    if exp is None or not n.has(diff):
        return []
    ref = exp.reference_index.upper().replace("_GCT", "_gct")
    if n.below_zero(diff):
        verdict = "earns less"
        implication = (
            "Leaving a position open because its expected imbalance cost looks small does not "
            "pay: the penalty rule, which closes every position it can, earns more."
        )
    elif n.above_zero(diff):
        verdict = "earns more"
        implication = (
            "Pricing the outside option at its expected cost pays: closing every position "
            "whatever it costs leaves money on the table."
        )
    else:
        verdict = "earns no measurably different amount"
        implication = (
            "Whether an open position is penalised or priced makes no measurable difference."
        )
    lines = [
        "## Imbalance at its expected cost (B3_EXP)",
        "",
        "B3_EXP is B3 with one change: its decisions price a position left open at the mark "
        f"plus the expected cost of staying short (short imbalance price - {ref}) or minus that "
        f"of staying long ({ref} - long imbalance price), instead of the "
        f"{cfg.strategy.imbalance_penalty_eur_mwh:,.0f} EUR/MWh penalty. The expected costs are "
        f"means by local delivery hour over the {exp.lookback_days} delivery days ending "
        f"{exp.lag_days} days before the day traded (REE publishes imbalance prices after "
        "delivery), floored at "
        f"{exp.min_premium_eur_mwh:g} EUR/MWh. The battery still follows its positions as "
        "closely as it physically can, and both variants are settled at the published "
        "imbalance prices.",
        "",
        f"B3_EXP leaves {fmt(n.v('b3_exp.imbalance_mwh_per_day'), 2)} MWh/day open against "
        f"{fmt(n.v('b3.imbalance_mwh_per_day'), 3)} for B3, and {verdict}: "
        f"{n.k(diff)} EUR/MW/yr (95% CI {n.ci_k(diff)}, {n.m(diff).n} delivery days, "
        f"{n.m(diff).window.start} to {n.m(diff).window.end}). {implication}",
        "",
    ]
    lines += _expected_split(n, ref)
    rows = [
        ("b3_exp.eur_per_mw_year", "B3_EXP, EUR/MW/yr", True),
        (diff, "B3_EXP - B3, EUR/MW/yr", True),
        (PREMIUM_PART, f"  of which imbalance prices beyond {ref}, EUR/MW/yr", True),
        (TRADING_PART, f"  of which trading, open energy valued at {ref}, EUR/MW/yr", True),
        ("b3_exp.imbalance_mwh_per_day", "B3_EXP residual imbalance, MWh/day", False),
        ("b3.imbalance_mwh_per_day", "B3 residual imbalance, MWh/day", False),
        (
            "b3_exp.imbalance_cost_vs_late_eur_per_mwh",
            f"B3_EXP: imbalance cost beyond closing at {ref}, EUR/MWh (realised)",
            False,
        ),
        (
            "b3_exp.imbalance_expected_premium_eur_per_mwh",
            "B3_EXP: the same, as its decisions expected it, EUR/MWh",
            False,
        ),
    ]
    body = []
    for key, label, keur in rows:
        if not n.has(key):
            continue
        m = n.m(key)
        value, ci = (n.k(key), n.ci_k(key)) if keur else (fmt(m.value, 2), _ci(m))
        body.append([label, value, ci, f"{m.n} {m.n_counts}"])
    lines += [table(["Statistic", "Value", "95% CI", "N"], body), ""]
    return lines


def doubled_spread_key(cfg: BacktestConfig) -> str | None:
    """Key of B3 - B0 at the largest half-spread scale in the sensitivities, if it ran."""
    scales = [s for s in cfg.sensitivities.half_spread_scale if s > 1.0]
    if not scales:
        return None
    token = value_token(f"{max(scales):g}")
    return f"sensitivity.half_spread_scale.{token}.b3_minus_b0_eur_per_mw_year"


def fill_markout_section(n: _Numbers, cfg: BacktestConfig) -> list[str]:
    """Where B3's continuous value comes from: its fills against the trades that followed."""
    cost, window, late = (
        "b3.execution_cost_eur_per_mwh",
        "b3.fill_vs_window_eur_mwh",
        "b3.fill_vs_id1_gct_eur_mwh",
    )
    if not (n.has(cost) and n.has(window) and n.has(late)):
        return []
    text = (
        f"B3 pays {fmt(n.v(cost), 2)} EUR/MWh against the mark (half-spread, impact and fee). "
        "Measured against the trades that followed, as side x (reference - fill price) per MWh "
        f"filled, its fills come to {fmt(n.v(window), 2)} EUR/MWh against the VWAP of the trades "
        f"printed in the fill window and {fmt(n.v(late), 2)} EUR/MWh against the contract's "
        "ID1_gct. These are ex post measures, never decision inputs."
    )
    if n.above_zero(late):
        traded, thru = "b3.traded_mwh_per_day", "b3.throughput_mwh_per_day"
        text += (
            " The price kept moving the way B3 traded, so a fill was worth more at gate closure "
            "than it cost"
            + (
                f". Repeated over {fmt(n.v(traded), 0)} MWh traded a day against "
                f"{fmt(n.v(thru), 0)} MWh of physical throughput, this is where B3's continuous "
                "value comes from, and why B3 can beat B5, which trades each contract once at "
                "ID3_gct."
                if n.has(traded) and n.has(thru)
                else "."
            )
            + " Trade data cannot split this into reversion of prices that overshot and "
            "bid-ask bounce (a mark sitting at the bid when the LP buys, so the true offer was "
            "a full spread away). With no order book, the half-spread is the assumption to stress."
        )
    doubled = doubled_spread_key(cfg)
    if doubled and n.has(doubled):
        scale = max(s for s in cfg.sensitivities.half_spread_scale if s > 1.0)
        base = "uplift_b3_minus_b0_eur_per_mw_year"
        if n.has(base):
            text += (
                f" At {scale:g} times the estimated half-spread, B3 - B0 is {n.k(doubled)} "
                f"EUR/MW/yr (95% CI {n.ci_k(doubled)}) against {n.k(base)} at the estimate."
            )
    rows = [
        (cost, "B3 cost against the mark, incl. fee (EUR/MWh)", False),
        (window, "B3 fill against the fill window's VWAP (EUR/MWh)", False),
        (late, "B3 fill against ID1_gct (EUR/MWh)", False),
        ("b4_m2.fill_vs_id1_gct_eur_mwh", "M2 (passive) fill against ID1_gct (EUR/MWh)", False),
        ("b4_m3.fill_vs_id1_gct_eur_mwh", "M3 (hybrid) fill against ID1_gct (EUR/MWh)", False),
        ("b2.fill_vs_id1_gct_eur_mwh", "M0 (naive) fill against ID1_gct (EUR/MWh)", False),
    ]
    return ["## Where the continuous value comes from", "", text, "", _metric_rows(n, rows), ""]


TAKER_KEYS = {
    "last": "sensitivity.taker_price.last.b3_minus_b0_eur_per_mw_year",
    "window": "sensitivity.taker_price.window.b3_minus_b0_eur_per_mw_year",
}


def taker_price_section(n: _Numbers, cfg: BacktestConfig) -> list[str]:
    """B3 - B0 with taker fills priced from the mark, the last trade, or the fill window."""
    base = "uplift_b3_minus_b0_eur_per_mw_year"
    window, last = TAKER_KEYS["window"], TAKER_KEYS["last"]
    if cfg.fills.taker_price != "mark" or not (n.has(base) and n.has(window)):
        return []
    text = (
        f"M1 prices a taker fill from the mark, the VWAP of the {cfg.mark.vwap_window_minutes} "
        "minutes before the decision, but the volume it takes comes from the trades in the "
        f"{cfg.replay.step_minutes} minutes after it. In a fast market that is liquidity at a "
        "price that may already be gone. Priced instead "
        + (
            f"from the last trade before the decision, B3 - B0 is {n.k(last)} EUR/MW/yr "
            f"(95% CI {n.ci_k(last)}), and "
            if n.has(last)
            else ""
        )
        + f"from the VWAP of the trades in the fill window it is {n.k(window)} "
        f"(95% CI {n.ci_k(window)}), against {n.k(base)} from the mark. The decision rule, "
        "half-spread, impact and fees are the same in all three."
    )
    diff = "b3_mark_minus_window_eur_per_mw_year"
    if n.has(diff):
        text += (
            f" Pricing at the window instead of the mark costs B3 {n.k(diff)} EUR/MW/yr "
            f"(95% CI {n.ci_k(diff)})."
        )
    mark_vs_last = "b3_mark_minus_last_eur_per_mw_year"
    if n.has(last) and n.has(mark_vs_last) and abs(n.v(mark_vs_last)) < 0.1 * abs(n.v(base)):
        text += (
            f" Pricing from the last trade instead of the mark changes B3 by {n.k(mark_vs_last)} "
            f"(95% CI {n.ci_k(mark_vs_last)}), so the lag of the mark is not what matters. What "
            "matters is how the price moves after the decision, while the order would be working."
        )
    if not n.above_zero(window):
        text += (
            " Once fills pay the level the market moved to, the continuous market adds nothing "
            "measurable over day-ahead. The uplift at the mark therefore rests on the "
            "execution-price model, not on the battery's flexibility."
        )
    elif n.v(window) < 0.5 * n.v(base):
        text += " Most of the uplift at the mark rests on the execution-price model."
    else:
        text += " Most of the uplift survives fills at the level the market moved to."
    text += (
        " The three are scenarios, not bounds. A real taker fills against the order book "
        "when its order arrives and could do better or worse than any of them, which trade "
        "data cannot show. The intervals measure how much the result varies across days, not "
        "how far the fill model may be off."
    )
    return ["## Execution price", "", text, ""]


PREMIUM_PART = "b3_exp_minus_b3.imbalance_premium_eur_per_mw_year"
TRADING_PART = "b3_exp_minus_b3.trading_at_late_eur_per_mw_year"


def _expected_split(n: _Numbers, ref: str) -> list[str]:
    """Where B3_EXP - B3 comes from: the imbalance premium, or the trading around it."""
    if not (n.has(PREMIUM_PART) and n.has(TRADING_PART)):
        return []
    realised = "b3_exp.imbalance_cost_vs_late_eur_per_mwh"
    expected = "b3_exp.imbalance_expected_premium_eur_per_mwh"
    text = (
        f"The difference splits in two. Imbalance prices beyond {ref} on the energy left open "
        f"account for {n.k(PREMIUM_PART)} EUR/MW/yr (95% CI {n.ci_k(PREMIUM_PART)}). The "
        f"trading itself, with open energy valued at {ref}, for {n.k(TRADING_PART)} "
        f"(95% CI {n.ci_k(TRADING_PART)})."
    )
    if n.has(realised) and n.has(expected):
        text += (
            f" Per MWh left open, the premium came to {fmt(n.v(realised), 2)} EUR/MWh against "
            f"the {fmt(n.v(expected), 2)} the decisions expected."
        )
    if n.below_zero(TRADING_PART) and abs(n.v(TRADING_PART)) > abs(n.v(PREMIUM_PART)):
        text += (
            " Most of the loss is therefore not the imbalance price: it sits in the price moves "
            "between a decision to leave energy open and gate closure, which a premium "
            f"measured against {ref} does not price. Energy left open stays exposed to the "
            "market until gate closure, and on these data that exposure cost more than "
            "closing would have."
        )
    return [text, ""]


def _ci(m: Metric) -> str:
    return f"{fmt(m.ci.low, 2)} to {fmt(m.ci.high, 2)}" if m.ci else "n/a"


def auction_gap_text(gaps: dict[str, list[str]]) -> str:
    """One sentence on the auction-days B1 had to skip, by cause."""
    causes = {
        "no result": "OMIE published no result (the file holds only `MARGINALPIBC;` and `*`)",
        "file missing": "the file is missing on OMIE's server (HTTP 404, every version)",
        "no zone prices": "the file has no price for the reference zone",
    }
    parts = [
        f"{causes[cause][0].upper()}{causes[cause][1:]} for {len(items)}: {', '.join(items)}"
        for cause, items in gaps.items()
        if items
    ]
    if not parts:
        return "Every intraday auction in the window has a price."
    total = sum(len(items) for items in gaps.values())
    return (
        f"{total} auction-days have no price. "
        + ". ".join(parts)
        + ". B1 skips that auction on those days."
    )


def render(
    results: Results,
    figures: Sequence[Figure],
    tables: dict[str, pl.DataFrame],
    asset: AssetConfig,
    cfg: BacktestConfig,
    *,
    benches: Sequence[str],
    skipped: Sequence[dt.date],
    excluded: Sequence[dt.date],
    missing_auctions: dict[str, list[str]],
    replay_file: str | None,
    generated_on: dt.date,
    images: bool = True,
) -> str:
    n = _Numbers(results)
    head = n.m("b0.eur_per_mw_year")
    boot = head.ci
    lines = [
        "# BESS backtest (Phase 3)",
        "",
        f"Produced by `gateclosure backtest` on {generated_on}. Every number below is read from "
        "`reports/results.json`. Chart data are in `reports/backtest/*.csv`.",
        "",
        f"- **Window:** complete delivery days {head.window.start} to {head.window.end} "
        f"(N = {head.n:,} days). Days left out by config: {date_list(list(excluded))}. "
        f"For an incomplete day-ahead curve: {date_list(list(skipped))}.",
        f"- **Asset:** {asset.name}. Every day starts at {pct(asset.initial_soc_share, 0)} "
        "state of charge, so days are independent. Full assumptions at the end.",
        "- **Physical dispatch:** in delivery order. Once a quarter-hour's gate closes, the "
        "battery follows its final position as closely as its power, state of charge and "
        "cycle budget allow, and every later decision starts from what it actually did. A day "
        f"can therefore end off the {pct(asset.terminal_soc_share, 0)} target, and that energy "
        "is valued at the day's mean day-ahead price, net of the efficiency loss"
        + (
            f" (B3: {fmt(n.v('b3.end_soc_abs_gap_mwh_per_day'), 2)} MWh/day off target on "
            f"average, net value {fmt(n.v('b3.end_soc_value_eur_per_day'), 1)} EUR/day)."
            if n.has("b3.end_soc_abs_gap_mwh_per_day") and n.has("b3.end_soc_value_eur_per_day")
            else "."
        ),
        "- **Intervals:** 95% percentile intervals from "
        f"{resampling_text(boot.block_days) if boot else 'a block bootstrap over delivery days'} "
        f"({boot.n_resamples if boot else 'n/a'} resamples, seed "
        f"{boot.seed if boot else 'n/a'}). Benchmarks run on the same days, so differences "
        "are paired by day.",
        "- **What this cannot show:** OMIE publishes trades, not orders. Every fill model is an "
        "assumption about how an order would have filled against the recorded trades. None "
        "sees the order book.",
        "",
        "## Headline",
        "",
    ]
    if n.has("b3.eur_per_mw_year"):
        verb = "earns"
        lines.append(
            f"The headline strategy (B3: day-ahead schedule, then rolling re-optimisation in the "
            f"continuous market with taker fills) {verb} **{n.k('b3.eur_per_mw_year')} EUR/MW/yr** "
            f"(95% CI {n.ci_k('b3.eur_per_mw_year')})."
        )
    if n.has("uplift_b3_minus_b0_eur_per_mw_year"):
        key = "uplift_b3_minus_b0_eur_per_mw_year"
        if n.above_zero(key):
            claim = "more than day-ahead alone, and the interval excludes zero"
        elif n.below_zero(key):
            claim = "less than day-ahead alone, and the interval excludes zero"
        else:
            claim = "against day-ahead alone, an interval that includes zero"
        lines.append(f"That is {n.k(key)} ({n.ci_k(key)}) {claim}.")
    if n.has("inflation_b2_over_b3_share"):
        lines.append(
            f"The same decision rule with naive fills (M0: the whole order at the next window's "
            f"VWAP, no size limit) reports {n.k('b2.eur_per_mw_year')} EUR/MW/yr, "
            f"{n.pct('inflation_b2_over_b3_share')} more "
            f"({n.k('inflation_b2_minus_b3_eur_per_mw_year')} EUR/MW/yr): the gap between what "
            "most backtests do and the taker model."
        )
    if n.has("capture_ratio_b3_over_b5"):
        lines.append(
            f"B3 earns {n.pct('capture_ratio_b3_over_b5')} of B5. B5 knows every price in "
            "advance but trades each quarter-hour once, at its realised ID3_gct, without costs."
        )
        key = "b3_minus_b5_eur_per_mw_year"
        why = (
            "a strategy that re-trades through the session can sell high and buy back low "
            "within a contract, which a single trade at one index price cannot."
        )
        gap = f"B3 - B5 = {n.k(key)} EUR/MW/yr (95% CI {n.ci_k(key)})" if n.has(key) else ""
        if n.has(key) and n.above_zero(key):
            lines.append(f"{gap}, so B5 is not an upper bound here: {why}")
        elif n.has(key) and not n.below_zero(key):
            lines.append(
                f"{gap}: the two are level within the interval, so B5 does not bound B3 from "
                f"above as the SPEC expects. {why[0].upper()}{why[1:]}"
            )
    lines += ["", _scorecard(n, benches), ""]
    for fig in figures:
        page = f"{FIGURES_DIR}/{fig.name}.html"
        picture = (
            f"![{fig.title}]({FIGURES_DIR}/{fig.name}.png)\n\n[Interactive version]({page})"
            if images
            else f"*Interactive chart: [{page}]({page}). No PNG in this run (`--no-images`).*"
        )
        lines += [f"## {fig.title}", "", picture, "", f"*{fig.subtitle}*", ""]
        if fig.name == "backtest_waterfall":
            lines.append(
                _metric_rows(
                    n,
                    [
                        (
                            "uplift_b1_minus_b0_eur_per_mw_year",
                            "B1 - B0 (auctions, ex post)",
                            False,
                        ),
                        ("uplift_b3_minus_b0_eur_per_mw_year", "B3 - B0 (continuous, M1)", False),
                        ("uplift_b4_m2_minus_b0_eur_per_mw_year", "B4 M2 - B0 (passive)", False),
                        ("uplift_b4_m3_minus_b0_eur_per_mw_year", "B4 M3 - B0 (hybrid)", False),
                        (
                            "inflation_b2_minus_b3_eur_per_mw_year",
                            "B2 - B3 (fill-model inflation)",
                            False,
                        ),
                        ("inflation_b2_over_b3_share", "(B2 - B3) / B3", True),
                        ("capture_ratio_b3_over_b5", "B3 / B5", True),
                        ("b3_minus_b5_eur_per_mw_year", "B3 - B5", False),
                    ],
                )
            )
        if fig.name == "backtest_fills":
            lines.append(
                _metric_rows(
                    n,
                    [
                        ("b3.fill_rate", "B3 filled / ordered energy", True),
                        ("b4_m2.fill_rate", "M2 filled / ordered energy", True),
                        ("b4_m3.fill_rate", "M3 filled / ordered energy", True),
                        (
                            "b3.traded_mwh_per_day",
                            "B3 energy traded after day-ahead (MWh/day)",
                            False,
                        ),
                        (
                            "b2.traded_mwh_per_day",
                            "B2 energy traded after day-ahead (MWh/day)",
                            False,
                        ),
                        (
                            "b3.execution_cost_eur_per_mwh",
                            "B3 execution cost incl. fee (EUR/MWh)",
                            False,
                        ),
                    ],
                )
            )
        lines.append("")
    lines += fill_markout_section(n, cfg)
    lines += taker_price_section(n, cfg)
    if tables["sensitivity"].height:
        lines += [
            "## Sensitivities",
            "",
            "One setting at a time around the defaults. Everything else as in the assumptions "
            "table. B0 changes only with the asset settings (duration, fee, degradation).",
            "",
            _sensitivity(n, tables["sensitivity"]),
            "",
        ]
    lines += expected_imbalance_section(n, cfg)
    lines += [
        "## Spread estimates and the fallback",
        "",
    ]
    if n.has("ticks.zero_change_share"):
        lines.append(
            f"{n.pct('ticks.zero_change_share')} of consecutive trades in a contract print at the "
            f"same price, and {n.pct('ticks.same_second_share')} share a one-second timestamp: "
            "one aggressive order filling several resting orders. The SPEC fallback, the median "
            "|price change| of pairs under "
            f"{cfg.costs.fallback_pair_seconds} s apart, is therefore "
            f"{fmt(n.v('ticks.median_abs_change_eur_mwh'), 2)} EUR/MWh, which would make "
            "trading free whenever the Roll estimator is undefined. The fallback used is the "
            "median over the pairs whose price changed, "
            f"{fmt(n.v('ticks.median_nonzero_abs_change_eur_mwh'), 2)} EUR/MWh over the window "
            f"(setting `costs.fallback_statistic` in `config/backtest/default.yaml`)."
        )
    if n.has("costs.roll_priced_share"):
        lines.append(
            f"The Roll estimator itself prices {n.pct('costs.roll_priced_share')} of the "
            "tradable contract-steps. The rest use the fallback by minutes to gate closure "
            "(`reports/backtest/ticks_by_bucket.csv`)."
        )
    lines += [
        "",
        _metric_rows(
            n,
            [
                ("ticks.zero_change_share", "Consecutive trades at the same price", True),
                ("ticks.same_second_share", "Consecutive trades in the same second", True),
                ("ticks.median_abs_change_eur_mwh", "Median |change|, all pairs (EUR/MWh)", False),
                (
                    "ticks.median_nonzero_abs_change_eur_mwh",
                    "Median |change|, price-changing pairs (EUR/MWh)",
                    False,
                ),
                ("costs.roll_priced_share", "Tradable steps priced by Roll", True),
            ],
        ),
        "",
        "## Reading the benchmarks",
        "",
        "- **Ex post benchmarks.** B0 trades the day-ahead price as a price taker. B1 then "
        "re-optimises at the realised IDA1-3 clearing prices. Neither could be executed "
        "exactly like this: a bid sets or meets a price it does not know in advance.",
        "- **One decision rule.** B2, B3 and both B4 variants place the same orders given the "
        "same state. Only fills differ. The rule prices trades with the taker cost (half-spread "
        "+ fee), so the passive variants are not optimised for passive execution.",
        "- **Residual imbalance.** Partial fills can leave the schedule unbalanced at gate "
        "closure. The LP keeps it near zero with a large penalty. Whatever remains is settled "
        "as in the assumptions table and reported per benchmark in the scorecard. "
        + residual_imbalance_text(n),
        "- **Auction prices.** " + auction_gap_text(missing_auctions),
        "- **Fees.** OMIE charges no fee per MWh traded: "
        + operator_fee_text(asset)
        + " (reports/qa.md, section 14). A fee per MWh, as a representative or clearing "
        "member might charge, is priced in the sensitivity rows.",
        f"- **Checks.** Over every benchmark and day, cash recomputed from the trade rows "
        f"differs from the running total by at most {n.v('qa.max_accounting_error_eur'):.1e} "
        f"EUR, and the physical schedule differs from the net position plus imbalance by at "
        f"most {n.v('qa.max_schedule_error_mwh'):.1e} MWh.",
    ]
    if replay_file:
        lines.append(
            f"- **Replay.** [{replay_file}]({replay_file}) replays the day with the largest mean "
            f"|ID3_gct - day-ahead| ({fmt(n.v('replay.mean_abs_id3_minus_da_eur_mwh'), 1)} "
            "EUR/MWh): three contracts with one-minute trade prices, the mark, gate closure, "
            "halts, B3's orders and fills, and the state of charge."
        )
    lines += [
        "",
        "## Assumptions",
        "",
        assumptions_table(asset, cfg),
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


def build_figures(
    results: Results, tables: dict[str, pl.DataFrame], cfg: BacktestConfig
) -> list[Figure]:
    n = _Numbers(results)
    out = [
        waterfall(n),
        monthly(n, tables["monthly_pnl"]),
        fills(n, tables["fills_by_bucket"], cfg.report.fill_bucket_edges_minutes),
    ]
    return [f for f in out if f is not None]


def write_report(
    results: Results,
    tables: dict[str, pl.DataFrame],
    asset: AssetConfig,
    cfg: BacktestConfig,
    reports_dir: Path,
    *,
    benches: Sequence[str],
    skipped: Sequence[dt.date],
    excluded: Sequence[dt.date],
    missing_auctions: dict[str, list[str]],
    replay_file: str | None,
    generated_on: dt.date,
    render_images: bool = True,
) -> list[Figure]:
    figures = build_figures(results, tables, cfg)
    for f in figures:
        charts.save_html(
            f.fig,
            reports_dir / FIGURES_DIR / f"{f.name}.html",
            title=f.title,
            subtitle=f.subtitle,
            div_id=f.name,
        )
    if render_images:
        chart = cfg.report.charts
        for f in figures:
            charts.save_png(
                f.fig,
                reports_dir / FIGURES_DIR / f"{f.name}.png",
                width=chart.width_px,
                height=chart.height_px,
                scale=chart.scale,
            )
    text = render(
        results,
        figures,
        tables,
        asset,
        cfg,
        benches=benches,
        skipped=skipped,
        excluded=excluded,
        missing_auctions=missing_auctions,
        replay_file=replay_file,
        generated_on=generated_on,
        images=render_images,
    )
    (reports_dir / "backtest.md").write_bytes(text.encode("utf-8"))
    return figures
