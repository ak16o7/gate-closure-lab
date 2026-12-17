"""Fallback spread and volatility estimates by bucket of minutes to gate closure.

When a contract has too few recent trades for the Roll estimator (see replay.state), the
half-spread falls back to the median |price change| between consecutive trades of a contract
that are less than `pair_seconds` apart (over all such pairs, or only those whose price
changed), and sigma to the std of consecutive price changes, both by bucket of minutes to gate
closure. The table for delivery day D is the median, over the `lookback_days` delivery days
ending `lag_days` before D, of each day's value. Contracts for D open on D-1 while D-1's own
contracts still trade, so D-1 is never in the window: `lag_days` is at least 2.
"""

import datetime as dt
from collections.abc import Sequence

import numpy as np
import polars as pl

from gateclosure.analytics.prepare import GCT, PRICE, TS, minutes
from gateclosure.replay.day import FloatArray

ALL_BUCKETS = -1


def bucket_expr(edges: Sequence[int]) -> pl.Expr:
    """Index of the bucket [edge_i, edge_{i+1}) of minutes to gate closure. The last is open."""
    left = minutes(GCT - TS)
    expr: pl.Expr = pl.lit(len(edges) - 1)
    for i in reversed(range(len(edges) - 1)):
        expr = pl.when(left < edges[i + 1]).then(pl.lit(i)).otherwise(expr)
    return expr.cast(pl.Int64)


def daily_cost_stats(
    zone_trades: pl.DataFrame, edges: Sequence[int], pair_seconds: int
) -> pl.DataFrame:
    """Per delivery day and bucket of consecutive trade pairs of a contract.

    median_abs_change_eur_mwh and median_nonzero_abs_change_eur_mwh over the pairs less than
    pair_seconds apart (all of them, and those whose price changed), std_change_eur_mwh over
    all pairs, and counts: changes, quick_pairs, zero_changes, same_second_pairs. Bucket
    ALL_BUCKETS (-1) holds the same statistics over every bucket of the day.
    """
    contract = "delivery_start_utc"
    changes = (
        zone_trades.select(
            "delivery_date", contract, "gate_closure_utc", "trade_ts_utc", "price_eur_mwh"
        )
        .sort(contract, "trade_ts_utc", maintain_order=True)
        .with_columns(
            (PRICE - PRICE.shift(1).over(contract)).alias("change"),
            ((TS - TS.shift(1).over(contract)).dt.total_microseconds() / 1e6).alias("gap_s"),
            bucket_expr(edges).alias("bucket"),
        )
        .filter(pl.col("change").is_not_null())
    )
    quick = pl.col("gap_s") < pair_seconds
    moved = pl.col("change") != 0
    aggs = [
        pl.col("change").abs().filter(quick).median().alias("median_abs_change_eur_mwh"),
        pl.col("change")
        .abs()
        .filter(quick & moved)
        .median()
        .alias("median_nonzero_abs_change_eur_mwh"),
        quick.sum().cast(pl.Int64).alias("quick_pairs"),
        (~moved).sum().cast(pl.Int64).alias("zero_changes"),
        (pl.col("gap_s") < 1).sum().cast(pl.Int64).alias("same_second_pairs"),
        pl.col("change").std().alias("std_change_eur_mwh"),
        pl.len().cast(pl.Int64).alias("changes"),
    ]
    by_bucket = changes.group_by("delivery_date", "bucket").agg(aggs)
    whole_day = (
        changes.group_by("delivery_date")
        .agg(aggs)
        .with_columns(pl.lit(ALL_BUCKETS, dtype=pl.Int64).alias("bucket"))
    )
    return pl.concat([by_bucket, whole_day.select(by_bucket.columns)]).sort(
        "delivery_date", "bucket"
    )


def fallback_tables(
    stats: pl.DataFrame,
    day: dt.date,
    lookback_days: int,
    n_buckets: int,
    statistic: str = "median_nonzero_abs_change",
    *,
    lag_days: int,
) -> tuple[FloatArray, FloatArray]:
    """(half_spread, sigma) by bucket for `day`, from the `lookback_days` delivery days ending
    `lag_days` before it.

    NaN where no day in the window has a value: the replay then cannot price that bucket and
    does not trade it.
    """
    if lag_days < 2:
        raise ValueError("lag_days must be at least 2: D-1 still trades while D is traded")
    last = day - dt.timedelta(days=lag_days)
    first = last - dt.timedelta(days=lookback_days - 1)
    window = stats.filter(pl.col("delivery_date").is_between(first, last))
    table = window.group_by("bucket").agg(
        pl.col(f"{statistic}_eur_mwh").drop_nulls().median().alias("half"),
        pl.col("std_change_eur_mwh").drop_nulls().median().alias("sigma"),
    )
    half = np.full(n_buckets, np.nan)
    sigma = np.full(n_buckets, np.nan)
    for row in table.iter_rows(named=True):
        b = int(row["bucket"])
        if 0 <= b < n_buckets:
            half[b] = np.nan if row["half"] is None else float(row["half"])
            sigma[b] = np.nan if row["sigma"] is None else float(row["sigma"])
    return half, sigma
