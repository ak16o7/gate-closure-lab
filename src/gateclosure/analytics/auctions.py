"""D. Auctions: the continuous market around the IDA2 and IDA3 halts.

Timing (NEMO Committee, "Information Package About Intraday Auction - IDA", p. 4): SIDC
halts cross-border allocation in continuous trading from 20 minutes before each IDA gate
closure for 40 minutes; final results are published, and continuous cross-border trading
reopens, 20 minutes after gate closure. OMIE's trades show no trade at all in the 20 minutes
after gate closure (the halt [s, e] in config/markets), so the clearing price is public when
continuous trading resumes at e.

Covered contracts are those with a clearing price in the auction's marginalpibc file; a
cancelled auction publishes none, and continuous trading then did not halt (reports/qa.md).
Per covered contract, from trades with a leg in the reference zone:

* energy and cross-border energy in the `liquidity` minutes before s and after e, and
  energy per minute (the profile);
* vwap_before over [s - j, s), vwap_after over [e, e + j), jump = after - before;
* a placebo jump with both windows moved `placebo_offset` earlier, with no halt between;
* the clearing price: gap_before = IDA - vwap_before, gap_after = IDA - vwap_after.

Convergence: OLS of the jump on gap_before, walk-forward by month, scored out of sample
against a zero forecast.
"""

import datetime as dt

import numpy as np
import polars as pl

from gateclosure.analytics.config import AuctionsConfig
from gateclosure.analytics.prepare import ENERGY, TS, energy_where, vwap_where

S = pl.col("halt_start_utc")
E = pl.col("halt_end_utc")


def covered_contracts(events: pl.DataFrame, ida_prices: pl.DataFrame, zone: str) -> pl.DataFrame:
    """Contracts with a clearing price in a halting auction, with that auction's halt window."""
    prices = ida_prices.filter(pl.col("zone") == zone).select(
        "auction",
        "delivery_date",
        "delivery_start_utc",
        pl.col("price_eur_mwh").alias("ida_price_eur_mwh"),
    )
    return prices.join(events, on=["auction", "delivery_date"])


def contract_windows(
    zone_trades: pl.DataFrame, covered: pl.DataFrame, config: AuctionsConfig
) -> pl.DataFrame:
    """Per auction and covered contract: window VWAPs, energies, jumps and gaps."""
    liq = pl.duration(minutes=config.liquidity_window_minutes)
    jump = pl.duration(minutes=config.jump_window_minutes)
    shift = pl.duration(minutes=config.placebo_offset_minutes)
    before = (S - jump <= TS) & (TS < S)
    after = (TS >= E) & (E + jump > TS)
    placebo_before = (S - shift - jump <= TS) & (S - shift > TS)
    placebo_after = (E - shift <= TS) & (E - shift + jump > TS)
    liq_before = (S - liq <= TS) & (TS < S)
    liq_after = (TS >= E) & (E + liq > TS)
    placebo_liq_before = (S - shift - liq <= TS) & (S - shift > TS)
    xb = pl.col("is_cross_border")
    keys = ["auction", "delivery_date", "delivery_start_utc"]
    windows = (
        zone_trades.select(
            "delivery_start_utc", "trade_ts_utc", "price_eur_mwh", "energy_mwh", "is_cross_border"
        )
        .join(covered.select(*keys, "halt_start_utc", "halt_end_utc"), on="delivery_start_utc")
        .group_by(keys)
        .agg(
            vwap_where(before).alias("vwap_before_eur_mwh"),
            vwap_where(after).alias("vwap_after_eur_mwh"),
            vwap_where(placebo_before).alias("placebo_before_eur_mwh"),
            vwap_where(placebo_after).alias("placebo_after_eur_mwh"),
            energy_where(liq_before).alias("energy_before_mwh"),
            energy_where(liq_after).alias("energy_after_mwh"),
            energy_where(placebo_liq_before).alias("placebo_energy_before_mwh"),
            energy_where(liq_before & xb).alias("xb_energy_before_mwh"),
            energy_where(liq_after & xb).alias("xb_energy_after_mwh"),
            energy_where(placebo_liq_before & xb).alias("placebo_xb_energy_before_mwh"),
            ((TS >= S) & (TS < E)).sum().alias("trades_in_halt"),
        )
    )
    filled = covered.join(windows, on=keys, how="left").with_columns(
        pl.col("^.*energy.*_mwh$").fill_null(0.0), pl.col("trades_in_halt").fill_null(0)
    )
    ida = pl.col("ida_price_eur_mwh")
    return filled.with_columns(
        (pl.col("vwap_after_eur_mwh") - pl.col("vwap_before_eur_mwh")).alias("jump_eur_mwh"),
        (pl.col("placebo_after_eur_mwh") - pl.col("placebo_before_eur_mwh")).alias(
            "placebo_jump_eur_mwh"
        ),
        (ida - pl.col("vwap_before_eur_mwh")).alias("gap_before_eur_mwh"),
        (ida - pl.col("vwap_after_eur_mwh")).alias("gap_after_eur_mwh"),
        pl.col("delivery_date").dt.truncate("1mo").alias("month"),
    )


def minute_profile(
    zone_trades: pl.DataFrame, covered: pl.DataFrame, config: AuctionsConfig
) -> pl.DataFrame:
    """Energy and cross-border energy per auction, delivery day and minute.

    Minutes before the halt are negative (minute -1 is [s - 1 min, s)); minutes after it
    count from e (minute 0 is [e, e + 1 min)).
    """
    liq = config.liquidity_window_minutes
    minute_us = 60_000_000
    rel_before = ((TS - S).dt.total_microseconds() // minute_us).cast(pl.Int32)
    rel_after = ((TS - E).dt.total_microseconds() // minute_us).cast(pl.Int32)
    joined = zone_trades.select(
        "delivery_start_utc", "trade_ts_utc", "energy_mwh", "is_cross_border"
    ).join(
        covered.select(
            "auction", "delivery_date", "delivery_start_utc", "halt_start_utc", "halt_end_utc"
        ),
        on="delivery_start_utc",
    )
    side_before = joined.filter((S - pl.duration(minutes=liq) <= TS) & (TS < S)).select(
        "auction",
        "delivery_date",
        pl.lit("before").alias("side"),
        rel_before.alias("minute"),
        ENERGY,
        "is_cross_border",
    )
    side_after = joined.filter((TS >= E) & (E + pl.duration(minutes=liq) > TS)).select(
        "auction",
        "delivery_date",
        pl.lit("after").alias("side"),
        rel_after.alias("minute"),
        ENERGY,
        "is_cross_border",
    )
    return (
        pl.concat([side_before, side_after])
        .group_by("auction", "delivery_date", "side", "minute")
        .agg(
            ENERGY.sum().alias("energy_mwh"),
            energy_where(pl.col("is_cross_border")).alias("xb_energy_mwh"),
        )
    )


def convergence_walk_forward(contracts: pl.DataFrame, min_train_months: int) -> pl.DataFrame:
    """Out-of-sample prediction of the jump from gap_before (OLS with intercept)."""
    usable = contracts.filter(
        pl.col("jump_eur_mwh").is_not_null() & pl.col("gap_before_eur_mwh").is_not_null()
    )
    months: list[dt.date] = sorted(usable.get_column("month").unique().to_list())
    tested = []
    for i, month in enumerate(months):
        if i < min_train_months:
            continue
        train = usable.filter(pl.col("month") < month)
        test = usable.filter(pl.col("month") == month)
        x = train.get_column("gap_before_eur_mwh").to_numpy()
        design = np.column_stack([np.ones_like(x), x])
        beta, *_ = np.linalg.lstsq(design, train.get_column("jump_eur_mwh").to_numpy(), rcond=None)
        x_test = test.get_column("gap_before_eur_mwh").to_numpy()
        predicted = beta[0] + beta[1] * x_test
        tested.append(
            test.select("auction", "delivery_date", "jump_eur_mwh").with_columns(
                pl.Series("y_hat_eur_mwh", predicted),
                pl.lit(float(beta[1])).alias("slope"),
            )
        )
    schema = {
        "auction": pl.String(),
        "delivery_date": pl.Date(),
        "jump_eur_mwh": pl.Float64(),
        "y_hat_eur_mwh": pl.Float64(),
        "slope": pl.Float64(),
    }
    return pl.concat(tested) if tested else pl.DataFrame(schema=schema)
