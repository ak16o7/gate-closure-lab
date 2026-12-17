"""Phase 3 statistics: backtest metrics for results.json and the tables behind the charts.

Every benchmark runs on the same delivery days, so differences between benchmarks are paired
by day. Each interval is a 95% percentile interval from the block bootstrap over delivery
days (SPEC 6).
"""

import datetime as dt
import itertools
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import polars as pl

from gateclosure.analytics.summary import DAY, DayWindow, Statistic
from gateclosure.execution.estimators import ALL_BUCKETS
from gateclosure.report.results import Metric
from gateclosure.stats.bootstrap import (
    BootstrapConfig,
    FloatArray,
    mean_of_days,
    median_of_days,
    pooled_quantile,
    ratio_of_sums,
)
from gateclosure.strategy.config import AssetConfig, BacktestConfig
from gateclosure.strategy.rolling import DayResult

PREFIX = "backtest."
DAYS_PER_YEAR = 365.0
EUR_MW_YR = "EUR/MW/yr"
CONTINUOUS = ("B2", "B3", "B4_M2", "B4_M3", "B3_EXP")
LAST_HOUR_MINUTES = 60
SCALARS = (
    "pnl_eur",
    "cash_eur",
    "fees_eur",
    "operator_fee_eur",
    "degradation_eur",
    "imbalance_cost_eur",
    "imbalance_mwh",
    "imbalance_proxy_mwh",
    "imbalance_vs_late_eur",
    "imbalance_expected_eur",
    "fill_vs_window_eur",
    "fill_window_mwh",
    "fill_vs_late_eur",
    "fill_late_mwh",
    "discharge_mwh",
    "cycles",
    "traded_mwh",
    "orders",
    "ordered_mwh",
    "slippage_eur",
    "priced_cells",
    "roll_cells",
    "accounting_error_eur",
    "schedule_error_mwh",
    "end_soc_gap_mwh",
    "end_soc_value_eur",
)


@dataclass(frozen=True)
class BacktestSummary:
    metrics: dict[str, Metric]
    tables: dict[str, pl.DataFrame]


def _setting_order(value: str) -> tuple[int, float, str]:
    """Numbers in numeric order, then words in alphabetical order."""
    try:
        return (0, float(value), "")
    except ValueError:
        return (1, 0.0, value)


def results_frame(results: Sequence[DayResult]) -> pl.DataFrame:
    """One row per (variant, delivery day) with the scalar results."""
    rows = [
        {"variant": r.variant, DAY: r.day, **{c: float(getattr(r, c)) for c in SCALARS}}
        for r in results
    ]
    schema = {"variant": pl.String(), DAY: pl.Date(), **{c: pl.Float64() for c in SCALARS}}
    return pl.DataFrame(rows, schema=schema)


def bucket_labels(edges: Sequence[int]) -> list[str]:
    return [f"{a}-{b}" for a, b in itertools.pairwise(edges)] + [f"{edges[-1]}+"]


def key_of(variant: str) -> str:
    return variant.lower()


def value_token(value: str) -> str:
    """'0.05' -> '0p05' so a sensitivity value fits a metric key."""
    return value.replace(".", "p").replace("-", "m").lower()


class _Builder:
    def __init__(
        self,
        frame: pl.DataFrame,
        days: Sequence[dt.date],
        boot: BootstrapConfig,
        asset: AssetConfig,
    ) -> None:
        self.frame = frame
        self.win = DayWindow(days, boot)
        self.asset = asset
        self.metrics: dict[str, Metric] = {}

    def has(self, variant: str) -> bool:
        return variant in set(self.frame.get_column("variant").unique().to_list())

    def per_day(self, variant: str, column: str) -> FloatArray:
        return self.win.sums(self.frame.filter(pl.col("variant") == variant), column)[0]

    def put(self, key: str, statistic: Statistic, unit: str, note: str) -> None:
        self.metrics[PREFIX + key] = self.win.metric(statistic, unit=unit, note=note)

    def annual(self, pnl: FloatArray) -> Statistic:
        scale = DAYS_PER_YEAR / self.asset.power_mw
        return lambda w: (w @ pnl) / w.sum(axis=1) * scale

    def plain(self, key: str, value: float, unit: str, note: str, n: int, counts: str) -> None:
        self.metrics[PREFIX + key] = Metric(
            value=value, unit=unit, n=n, n_counts=counts, window=self.win.window, note=note
        )


def _variant_metrics(b: _Builder, variant: str, fee: float, edges: Sequence[int]) -> None:
    k = key_of(variant)
    pnl = b.per_day(variant, "pnl_eur")
    days = np.arange(b.win.n, dtype=np.int64)
    b.put(
        f"{k}.eur_per_mw_year",
        b.annual(pnl),
        EUR_MW_YR,
        f"{variant}: mean daily P&L x 365 / power (MW).",
    )
    b.put(f"{k}.pnl_eur_per_day", mean_of_days(pnl), "EUR/day", f"{variant}: mean daily P&L.")
    b.put(
        f"{k}.daily_pnl_p5_eur",
        pooled_quantile(pnl, days, 0.05),
        "EUR/day",
        f"{variant}: 5th percentile of daily P&L.",
    )
    b.put(
        f"{k}.daily_pnl_p95_eur",
        pooled_quantile(pnl, days, 0.95),
        "EUR/day",
        f"{variant}: 95th percentile of daily P&L.",
    )
    worst = int(np.argmin(pnl))
    b.plain(
        f"{k}.worst_day_pnl_eur",
        float(pnl[worst]),
        "EUR/day",
        f"{variant}: lowest daily P&L, on {b.win.days[worst]} (an extreme: no interval).",
        b.win.n,
        "delivery days",
    )
    b.put(
        f"{k}.cycles_per_day",
        mean_of_days(b.per_day(variant, "cycles")),
        "cycles/day",
        f"{variant}: energy drawn from the cells / energy capacity, per day.",
    )
    b.put(
        f"{k}.throughput_mwh_per_day",
        mean_of_days(b.per_day(variant, "discharge_mwh")),
        "MWh/day",
        f"{variant}: energy discharged to the grid per day.",
    )
    b.put(
        f"{k}.imbalance_mwh_per_day",
        mean_of_days(b.per_day(variant, "imbalance_mwh")),
        "MWh/day",
        f"{variant}: residual imbalance (|delivered - sold|) per day.",
    )
    gap = b.per_day(variant, "end_soc_gap_mwh")
    b.put(
        f"{k}.end_soc_abs_gap_mwh_per_day",
        mean_of_days(np.abs(gap)),
        "MWh/day",
        f"{variant}: |stored energy at the end of the day - the terminal state of charge|.",
    )
    b.put(
        f"{k}.end_soc_gap_mwh_per_day",
        mean_of_days(gap),
        "MWh/day",
        f"{variant}: stored energy at the end of the day above (+) or below (-) the terminal "
        "state of charge.",
    )
    b.put(
        f"{k}.end_soc_value_eur_per_day",
        mean_of_days(b.per_day(variant, "end_soc_value_eur")),
        "EUR/day",
        f"{variant}: that energy valued at the day's mean day-ahead price, net of the "
        "efficiency loss and, for a surplus, degradation (part of the P&L).",
    )
    b.put(
        f"{k}.imbalance_proxy_mwh_per_day",
        mean_of_days(b.per_day(variant, "imbalance_proxy_mwh")),
        "MWh/day",
        f"{variant}: part of the residual imbalance settled at the proxy, not at a published "
        "imbalance price.",
    )
    b.put(
        f"{k}.imbalance_cost_eur_per_day",
        mean_of_days(b.per_day(variant, "imbalance_cost_eur")),
        "EUR/day",
        f"{variant}: cost of the residual imbalance (published prices, else the proxy).",
    )
    if variant == "B1" or variant in CONTINUOUS:
        b.put(
            f"{k}.traded_mwh_per_day",
            mean_of_days(b.per_day(variant, "traded_mwh")),
            "MWh/day",
            f"{variant}: energy traded after day-ahead, both sides.",
        )
    if variant in CONTINUOUS:
        traded = b.per_day(variant, "traded_mwh")
        slip = b.per_day(variant, "slippage_eur")
        b.put(
            f"{k}.fill_rate",
            ratio_of_sums(traded, b.per_day(variant, "ordered_mwh")),
            "share",
            f"{variant}: filled / ordered energy in the continuous market.",
        )
        b.put(
            f"{k}.execution_cost_eur_per_mwh",
            ratio_of_sums(slip + fee * traded, traded),
            "EUR/MWh",
            f"{variant}: fill price against the mark at decision time, plus the fee, per MWh "
            "traded.",
        )
        window, window_mwh, late, late_mwh = b.win.sums(
            b.frame.filter(pl.col("variant") == variant),
            "fill_vs_window_eur",
            "fill_window_mwh",
            "fill_vs_late_eur",
            "fill_late_mwh",
        )
        if float(window_mwh.sum()) > 0:
            b.put(
                f"{k}.fill_vs_window_eur_mwh",
                ratio_of_sums(window, window_mwh),
                "EUR/MWh",
                f"{variant}: side x (VWAP of the trades printed in the fill window [t, t + Δ) - "
                "fill price), per MWh filled. Positive: the fill beat the trades that followed. Ex "
                "post, never a decision input.",
            )
        if float(late_mwh.sum()) > 0:
            b.put(
                f"{k}.fill_vs_id1_gct_eur_mwh",
                ratio_of_sums(late, late_mwh),
                "EUR/MWh",
                f"{variant}: side x (ID1_gct - fill price), per MWh filled in contracts with an "
                "ID1_gct. Positive: the price moved the way the variant traded, by more than the "
                "fill cost. Ex post.",
            )


def _fills_table(results: Sequence[DayResult], edges: Sequence[int]) -> pl.DataFrame:
    labels = bucket_labels(edges)
    rows = []
    for variant in CONTINUOUS:
        mine = [r for r in results if r.variant == variant]
        if not mine:
            continue
        filled = np.sum([r.bucket_filled_mwh for r in mine], axis=0)
        slip = np.sum([r.bucket_slippage_eur for r in mine], axis=0)
        total = filled.sum()
        for i, label in enumerate(labels):
            rows.append(
                {
                    "variant": variant,
                    "minutes_to_gct": label,
                    "bucket": i,
                    "filled_mwh": float(filled[i]),
                    "filled_share": float(filled[i] / total) if total > 0 else None,
                    "slippage_eur_per_mwh": float(slip[i] / filled[i]) if filled[i] > 0 else None,
                }
            )
    return pl.DataFrame(
        rows,
        schema={
            "variant": pl.String(),
            "minutes_to_gct": pl.String(),
            "bucket": pl.Int64(),
            "filled_mwh": pl.Float64(),
            "filled_share": pl.Float64(),
            "slippage_eur_per_mwh": pl.Float64(),
        },
    )


def _last_hour_share(b: _Builder, results: Sequence[DayResult], edges: Sequence[int]) -> None:
    upper: list[int | None] = [*edges[1:], None]
    inside = np.array([u is not None and u <= LAST_HOUR_MINUTES for u in upper])
    for variant in CONTINUOUS:
        mine = {r.day: r for r in results if r.variant == variant}
        if not mine:
            continue
        near = np.array([sum(np.array(mine[d].bucket_filled_mwh)[inside]) for d in b.win.days])
        total = np.array([sum(mine[d].bucket_filled_mwh) for d in b.win.days])
        b.put(
            f"{key_of(variant)}.fill_share_last_60min",
            ratio_of_sums(near, total),
            "share",
            f"{variant}: share of filled energy from orders sent at most {LAST_HOUR_MINUTES} min "
            "before gate closure, whose fill windows all lie in the last hour.",
        )


TAKER_REFERENCES = {
    "last": "the last trade before the decision",
    "window": "the VWAP of the trades in the fill window",
}


def _taker_price(b: _Builder) -> None:
    """B3 against B3 with taker fills priced from another reference: how much of the value
    rests on filling at the mark the decision saw."""
    for reference, what in TAKER_REFERENCES.items():
        other = f"B3|taker_price={reference}"
        if not (b.has("B3") and b.has(other)):
            continue
        b.put(
            f"b3_mark_minus_{reference}_eur_per_mw_year",
            b.annual(b.per_day("B3", "pnl_eur") - b.per_day(other, "pnl_eur")),
            EUR_MW_YR,
            f"B3 with taker fills priced from the mark minus the same with fills priced from "
            f"{what}. Same decision rule, same costs on top.",
        )


def _expected_imbalance(b: _Builder) -> None:
    """B3_EXP against B3: what pricing an open position at its expected cost changed."""
    if not (b.has("B3_EXP") and b.has("B3")):
        return
    diff = b.per_day("B3_EXP", "pnl_eur") - b.per_day("B3", "pnl_eur")
    b.put(
        "b3_exp_minus_b3_eur_per_mw_year",
        b.annual(diff),
        EUR_MW_YR,
        "B3 deciding with expected imbalance costs minus B3 with the penalty. Both settled "
        "at the published imbalance prices.",
    )
    premium = b.per_day("B3", "imbalance_vs_late_eur") - b.per_day(
        "B3_EXP", "imbalance_vs_late_eur"
    )
    b.put(
        "b3_exp_minus_b3.imbalance_premium_eur_per_mw_year",
        b.annual(premium),
        EUR_MW_YR,
        "Part of B3_EXP - B3 from the imbalance prices beyond the late price (ID1_gct, else "
        "day-ahead) on the energy each variant left open.",
    )
    b.put(
        "b3_exp_minus_b3.trading_at_late_eur_per_mw_year",
        b.annual(diff - premium),
        EUR_MW_YR,
        "The rest of B3_EXP - B3: trades, degradation and open energy valued at the late "
        "price. It holds the price moves between a decision to leave energy open and gate "
        "closure.",
    )
    for variant in ("B3", "B3_EXP"):
        k = key_of(variant)
        rows = b.frame.filter(pl.col("variant") == variant)
        mwh, vs_late, expected = b.win.sums(
            rows, "imbalance_mwh", "imbalance_vs_late_eur", "imbalance_expected_eur"
        )
        if float(mwh.sum()) <= 0:
            continue
        b.put(
            f"{k}.imbalance_cost_vs_late_eur_per_mwh",
            ratio_of_sums(vs_late, mwh),
            "EUR/MWh",
            f"{variant}: residual imbalance cost per MWh beyond closing at the late price "
            "(ID1_gct, else day-ahead), at the published imbalance prices.",
        )
        if variant == "B3_EXP":
            b.put(
                f"{k}.imbalance_expected_premium_eur_per_mwh",
                ratio_of_sums(expected, mwh),
                "EUR/MWh",
                "B3_EXP: the same cost as its decisions expected it, from premiums estimated "
                "on earlier days only.",
            )


def _comparisons(b: _Builder) -> None:
    def pair(a: str, c: str) -> FloatArray:
        return b.per_day(a, "pnl_eur") - b.per_day(c, "pnl_eur")

    for a, c, label in (
        ("B1", "B0", "auction re-optimisation (ex post)"),
        ("B3", "B0", "continuous trading under M1"),
        ("B4_M2", "B0", "continuous trading under M2"),
        ("B4_M3", "B0", "continuous trading under M3"),
        ("B2", "B0", "continuous trading under M0"),
    ):
        if b.has(a) and b.has(c):
            b.put(
                f"uplift_{key_of(a)}_minus_{key_of(c)}_eur_per_mw_year",
                b.annual(pair(a, c)),
                EUR_MW_YR,
                f"{a} - {c}: value of {label} over day-ahead alone.",
            )
    if b.has("B2") and b.has("B3"):
        b.put(
            "inflation_b2_minus_b3_eur_per_mw_year",
            b.annual(pair("B2", "B3")),
            EUR_MW_YR,
            "B2 - B3: value the naive fill model adds over the taker model on the same "
            "decision rule.",
        )
        b2, b3 = b.per_day("B2", "pnl_eur"), b.per_day("B3", "pnl_eur")
        b.put(
            "inflation_b2_over_b3_share",
            lambda w: (w @ b2) / (w @ b3) - 1.0,
            "share",
            "(B2 - B3) / B3: inflation of P&L under the naive fill model, relative to B3.",
        )
    if b.has("B3") and b.has("B5"):
        b.put(
            "capture_ratio_b3_over_b5",
            ratio_of_sums(b.per_day("B3", "pnl_eur"), b.per_day("B5", "pnl_eur")),
            "share",
            "B3 / B5: P&L of the headline strategy over perfect foresight with one price per "
            "quarter-hour (ID3_gct).",
        )
    for a in ("B2", "B3"):
        if b.has(a) and b.has("B5"):
            b.put(
                f"{key_of(a)}_minus_b5_eur_per_mw_year",
                b.annual(pair(a, "B5")),
                EUR_MW_YR,
                f"{a} - B5: a rolling strategy can exceed the one-shot benchmark.",
            )


def _sensitivities(b: _Builder, cfg: BacktestConfig) -> pl.DataFrame:
    rows: list[dict[str, object]] = []
    names = sorted(v for v in b.frame.get_column("variant").unique().to_list() if "|" in v)
    params: dict[str, set[str]] = {}
    for name in names:
        param, value = name.split("|", 1)[1].split("=", 1)
        params.setdefault(param, set()).add(value)
    defaults = {
        "participation_cap": f"{cfg.fills.participation_cap:g}",
        "step_minutes": f"{cfg.replay.step_minutes}",
        "duration_hours": f"{b.asset.duration_hours:g}",
        "fee_eur_mwh_per_side": f"{b.asset.fee_eur_mwh_per_side:g}",
        "degradation_eur_per_mwh_discharged": f"{b.asset.degradation_eur_per_mwh_discharged:g}",
        "half_spread_scale": "1",
        "taker_price": cfg.fills.taker_price,
    }
    for param, values in params.items():
        for value in sorted({*values, defaults[param]}, key=_setting_order):
            default = value == defaults[param]
            b3_name = "B3" if default else f"B3|{param}={value}"
            b0_name = f"B0|{param}={value}"
            b0_name = b0_name if b.has(b0_name) else "B0"
            if not (b.has(b3_name) and b.has(b0_name)):
                continue
            base = f"sensitivity.{param}.{value_token(value)}."
            b3 = b.per_day(b3_name, "pnl_eur")
            b0 = b.per_day(b0_name, "pnl_eur")
            if not default:
                b.put(
                    base + "b3_eur_per_mw_year",
                    b.annual(b3),
                    EUR_MW_YR,
                    f"B3 with {param} = {value}.",
                )
                b.put(
                    base + "b3_minus_b0_eur_per_mw_year",
                    b.annual(b3 - b0),
                    EUR_MW_YR,
                    f"B3 - B0 with {param} = {value} (B0 changes only with asset settings).",
                )
            rows.append(
                {
                    "parameter": param,
                    "value": value,
                    "is_default": default,
                    "b3_key": PREFIX
                    + (
                        f"{key_of('B3')}.eur_per_mw_year"
                        if default
                        else base + "b3_eur_per_mw_year"
                    ),
                    "uplift_key": PREFIX
                    + (
                        "uplift_b3_minus_b0_eur_per_mw_year"
                        if default
                        else base + "b3_minus_b0_eur_per_mw_year"
                    ),
                }
            )
    return pl.DataFrame(
        rows,
        schema={
            "parameter": pl.String(),
            "value": pl.String(),
            "is_default": pl.Boolean(),
            "b3_key": pl.String(),
            "uplift_key": pl.String(),
        },
    )


def _ticks(b: _Builder, stats: pl.DataFrame, edges: Sequence[int]) -> pl.DataFrame:
    """Why the fallback half-spread is not the median over all trade pairs."""
    days = stats.filter(pl.col("bucket") == ALL_BUCKETS)
    zero, same, changes = b.win.sums(days, "zero_changes", "same_second_pairs", "changes")
    b.put(
        "ticks.zero_change_share",
        ratio_of_sums(zero, changes),
        "share",
        "Consecutive trades of a contract (reference-zone leg) printing at the same price.",
    )
    b.put(
        "ticks.same_second_share",
        ratio_of_sums(same, changes),
        "share",
        "Consecutive trades of a contract stamped in the same second.",
    )
    for column, label in (
        ("median_abs_change_eur_mwh", "all pairs (SPEC)"),
        ("median_nonzero_abs_change_eur_mwh", "pairs whose price changed"),
    ):
        defined = days.filter(pl.col(column).is_not_null())
        window = b.win.of(defined)
        values = window.sums(defined, column)[0]
        b.metrics[PREFIX + f"ticks.{column}"] = window.metric(
            median_of_days(values),
            unit="EUR/MWh",
            note=f"Median over days of each day's median |price change| between consecutive "
            f"trades less than the fallback pair gap apart, {label}.",
        )
    labels = bucket_labels(edges)
    table = (
        stats.filter(pl.col("bucket") >= 0)
        .group_by("bucket")
        .agg(
            pl.col("median_abs_change_eur_mwh").median().alias("median_abs_change_eur_mwh"),
            pl.col("median_nonzero_abs_change_eur_mwh")
            .median()
            .alias("median_nonzero_abs_change_eur_mwh"),
            pl.col("std_change_eur_mwh").median().alias("std_change_eur_mwh"),
            (pl.col("zero_changes").sum() / pl.col("changes").sum()).alias("zero_change_share"),
            pl.len().alias("days"),
        )
        .sort("bucket")
        .with_columns(
            pl.col("bucket")
            .map_elements(lambda i: labels[i], return_dtype=pl.String)
            .alias("minutes_to_gct")
        )
    )
    return table


def summarize(
    results: Sequence[DayResult],
    stats: pl.DataFrame,
    cfg: BacktestConfig,
    asset: AssetConfig,
    boot: BootstrapConfig,
) -> BacktestSummary:
    frame = results_frame(results)
    days = sorted(set(frame.get_column(DAY).to_list()))
    b = _Builder(frame, days, boot, asset)
    edges = cfg.report.fill_bucket_edges_minutes
    variants = [v for v in frame.get_column("variant").unique().to_list() if "|" not in v]
    for variant in sorted(variants):
        _variant_metrics(b, variant, asset.fee_eur_mwh_per_side, edges)
    _comparisons(b)
    _expected_imbalance(b)
    _taker_price(b)
    _last_hour_share(b, results, edges)
    if b.has("B3"):
        b3 = frame.filter(pl.col("variant") == "B3")
        roll, priced = b.win.sums(b3, "roll_cells", "priced_cells")
        b.put(
            "costs.roll_priced_share",
            ratio_of_sums(roll, priced),
            "share",
            "Tradable contract-steps whose half-spread came from the Roll estimator (the rest "
            "use the fallback by minutes to gate closure).",
        )
    sensitivity = _sensitivities(b, cfg)
    n_runs = frame.height
    b.plain(
        "qa.max_accounting_error_eur",
        float(frame.get_column("accounting_error_eur").fill_null(0.0).to_numpy().max(initial=0.0)),
        "EUR",
        "Largest gap, over every benchmark and day, between cash and fees summed from the trade "
        "rows and the running totals.",
        n_runs,
        "benchmark-days",
    )
    b.plain(
        "qa.max_schedule_error_mwh",
        float(frame.get_column("schedule_error_mwh").fill_null(0.0).to_numpy().max(initial=0.0)),
        "MWh",
        "Largest gap, over every benchmark, day and quarter-hour, between the physical schedule "
        "and the net position plus residual imbalance.",
        n_runs,
        "benchmark-days",
    )
    tables = {
        "daily_pnl": frame.select("variant", DAY, "pnl_eur", "cycles", "imbalance_mwh").sort(
            "variant", DAY
        ),
        "monthly_pnl": frame.filter(~pl.col("variant").str.contains("|", literal=True))
        .group_by(pl.col(DAY).dt.truncate("1mo").alias("month"), "variant")
        .agg(pl.col("pnl_eur").sum(), pl.len().alias("days"))
        .with_columns((pl.col("pnl_eur") / asset.power_mw).alias("pnl_eur_per_mw"))
        .sort("month", "variant"),
        "fills_by_bucket": _fills_table(results, edges),
        "sensitivity": sensitivity,
        "ticks_by_bucket": _ticks(b, stats, cfg.costs.fallback_bucket_edges_minutes),
    }
    return BacktestSummary(metrics=b.metrics, tables=tables)
