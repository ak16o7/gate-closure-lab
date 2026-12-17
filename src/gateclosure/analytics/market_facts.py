"""Market facts for the Phase 1 checkpoint: per-day aggregates and block bootstrap CIs.

Every statistic covers complete delivery days only (both sessions D-1 and D built). Shares of
volume near gate closure use trades whose timestamp is known (ambiguous DST stamps excluded).
Agent counts are aggregates. No agent is ever named.
"""

import datetime as dt

import numpy as np
import polars as pl

from gateclosure.report.results import ConfidenceInterval, Metric, Window
from gateclosure.stats.bootstrap import (
    BootstrapConfig,
    Estimate,
    bootstrap,
    mean_of_days,
    median_from_histogram,
    median_of_days,
    ratio_of_sums,
)


def _energy_where(condition: pl.Expr) -> pl.Expr:
    return pl.col("energy_mwh").filter(condition).sum()


def daily_aggregates(trades: pl.LazyFrame, days: list[dt.date]) -> pl.DataFrame:
    """One row per complete delivery day."""
    agents = pl.concat([pl.col("buy_agent"), pl.col("sell_agent")]).drop_nulls()
    known = pl.col("trade_ts_utc").is_not_null()
    return (
        trades.filter(pl.col("delivery_date").is_in(days))
        .group_by("delivery_date")
        .agg(
            pl.len().alias("trades"),
            pl.col("energy_mwh").sum().alias("energy_mwh"),
            _energy_where(known).alias("energy_known_ts_mwh"),
            _energy_where(pl.col("minutes_to_gct") <= 60).alias("energy_last60_mwh"),
            _energy_where(pl.col("minutes_to_gct") <= 120).alias("energy_last120_mwh"),
            _energy_where(pl.col("is_cross_border")).alias("energy_cross_border_mwh"),
            _energy_where(pl.col("xb_direction") == "export").alias("energy_export_mwh"),
            _energy_where(pl.col("xb_direction") == "import").alias("energy_import_mwh"),
            _energy_where(pl.col("is_es_pt")).alias("energy_es_pt_mwh"),
            _energy_where(pl.col("is_self_trade")).alias("energy_self_trade_mwh"),
            pl.col("is_cross_border").sum().alias("trades_cross_border"),
            pl.col("is_self_trade").sum().alias("trades_self_trade"),
            pl.col("ts_ambiguous").sum().alias("trades_ts_ambiguous"),
            pl.col("price_eur_mwh").min().alias("price_min_eur_mwh"),
            pl.col("price_eur_mwh").max().alias("price_max_eur_mwh"),
            (
                (pl.col("price_eur_mwh") * pl.col("energy_mwh")).sum() / pl.col("energy_mwh").sum()
            ).alias("vwap_eur_mwh"),
            agents.n_unique().alias("active_agents"),
        )
        .sort("delivery_date")
        .collect()
    )


def size_histogram(trades: pl.LazyFrame, days: list[dt.date]) -> tuple[np.ndarray, np.ndarray]:
    """(counts per day and size bin, bin values in MW) for the pooled median trade size."""
    counts = (
        trades.filter(pl.col("delivery_date").is_in(days))
        .group_by("delivery_date", "qty_mw")
        .agg(pl.len().alias("n"))
        .collect()
        .pivot(on="qty_mw", index="delivery_date", values="n")
        .sort("delivery_date")
        .fill_null(0)
    )
    bins = np.array([float(c) for c in counts.columns[1:]])
    return counts.drop("delivery_date").to_numpy().astype(np.float64), bins


def active_agents_in_window(trades: pl.LazyFrame, days: list[dt.date]) -> int:
    frame = trades.filter(pl.col("delivery_date").is_in(days)).select(
        pl.concat([pl.col("buy_agent"), pl.col("sell_agent")]).drop_nulls().n_unique()
    )
    return int(frame.collect().item())


def _metric(
    estimate: Estimate, *, unit: str, window: Window, note: str = "", ci: bool = True
) -> Metric:
    interval = (
        ConfidenceInterval(
            low=estimate.low,
            high=estimate.high,
            level=estimate.level,
            n_resamples=estimate.n_resamples,
            seed=estimate.seed,
            block_days=estimate.block_days,
        )
        if ci
        else None
    )
    return Metric(
        value=estimate.value,
        unit=unit,
        n=estimate.n_days,
        n_counts="delivery days",
        window=window,
        ci=interval,
        note=note,
    )


def market_fact_metrics(
    daily: pl.DataFrame,
    size_counts: np.ndarray,
    size_bins: np.ndarray,
    window_agents: int,
    config: BootstrapConfig,
) -> dict[str, Metric]:
    days = daily.get_column("delivery_date")
    window = Window(start=days.min(), end=days.max())  # type: ignore[arg-type]
    n = daily.height

    def col(name: str) -> np.ndarray:
        return daily.get_column(name).cast(pl.Float64).to_numpy()

    def share(num: str, den: str) -> Estimate:
        return bootstrap(ratio_of_sums(col(num), col(den)), n, config)

    facts = {
        "market.volume_per_day": _metric(
            bootstrap(mean_of_days(col("energy_mwh")), n, config),
            unit="MWh/day",
            window=window,
            note="Continuous trades delivered per day, each trade counted once.",
        ),
        "market.trades_per_day": _metric(
            bootstrap(mean_of_days(col("trades")), n, config), unit="trades/day", window=window
        ),
        "market.median_trade_size": _metric(
            bootstrap(median_from_histogram(size_counts, size_bins), n, config),
            unit="MW",
            window=window,
            note="Median over all trades (pooled).",
        ),
        "market.share_volume_last_60min_before_gct": _metric(
            share("energy_last60_mwh", "energy_known_ts_mwh"),
            unit="share of volume",
            window=window,
            note="Trades with a known timestamp and minutes_to_gct <= 60.",
        ),
        "market.share_volume_last_120min_before_gct": _metric(
            share("energy_last120_mwh", "energy_known_ts_mwh"),
            unit="share of volume",
            window=window,
            note="Trades with a known timestamp and minutes_to_gct <= 120.",
        ),
        "market.cross_border_share_volume": _metric(
            share("energy_cross_border_mwh", "energy_mwh"),
            unit="share of volume",
            window=window,
            note="One blank side = counterparty outside MIBEL (reports/qa.md, section 17).",
        ),
        "market.cross_border_share_trades": _metric(
            share("trades_cross_border", "trades"),
            unit="share of trades",
            window=window,
            note="One blank side = counterparty outside MIBEL (reports/qa.md, section 17).",
        ),
        "market.es_pt_share_volume": _metric(
            share("energy_es_pt_mwh", "energy_mwh"), unit="share of volume", window=window
        ),
        "market.self_trade_share_volume": _metric(
            share("energy_self_trade_mwh", "energy_mwh"),
            unit="share of volume",
            window=window,
            note="Same agent on both sides, different units.",
        ),
        "market.self_trade_share_trades": _metric(
            share("trades_self_trade", "trades"), unit="share of trades", window=window
        ),
        "market.active_agents_per_day": _metric(
            bootstrap(median_of_days(col("active_agents")), n, config),
            unit="agents",
            window=window,
            note="Median across days of distinct Iberian agents trading that day.",
        ),
        "market.active_agents_in_window": Metric(
            value=float(window_agents),
            unit="agents",
            n=n,
            n_counts="delivery days",
            window=window,
            note="Distinct Iberian agents over the whole window (count, no interval).",
        ),
    }
    return facts
