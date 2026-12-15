"""A. Term structure: liquidity and price variability against time to gate closure.

Two time axes are compared: minutes to gate closure and minutes to delivery start. Trades are
bucketed by the time left on each axis (bucket 0 holds the last `width` minutes).

* Volume and trade counts use every timed trade once (the whole Iberian market).
* Price variability uses trades with a leg in the reference zone. Per contract, the VWAP of
  each bucket is compared with the VWAP of the bucket just before it (both must trade),
  and the change, in EUR/MWh, is attributed to the later bucket. No log returns: prices go
  negative.

Outputs are per-day sums (counts, energy, moments of the changes), so every statistic can be
bootstrapped by delivery day.
"""

import polars as pl

from gateclosure.analytics.prepare import ENERGY, GCT, START, TS, vwap_where

AXES: dict[str, pl.Expr] = {"gct": GCT, "delivery": START}


def bucket_expr(anchor: pl.Expr, width_minutes: int) -> pl.Expr:
    """Index of the `width_minutes` bucket of time left until `anchor` (0 = the last one)."""
    width_us = width_minutes * 60_000_000
    return ((anchor - TS).dt.total_microseconds() // width_us).cast(pl.Int32)


def volume_by_bucket(trades: pl.DataFrame, width_minutes: int) -> pl.DataFrame:
    """Per delivery day, axis and bucket: trades and energy_mwh."""
    frames = [
        trades.group_by("delivery_date", bucket_expr(anchor, width_minutes).alias("bucket"))
        .agg(pl.len().alias("trades"), ENERGY.sum().alias("energy_mwh"))
        .with_columns(pl.lit(axis).alias("axis"))
        for axis, anchor in AXES.items()
    ]
    return pl.concat(frames).select("delivery_date", "axis", "bucket", "trades", "energy_mwh")


def bucket_vwap_changes(zone_trades: pl.DataFrame, width_minutes: int) -> pl.DataFrame:
    """Per contract, axis and bucket: change_eur_mwh = VWAP(bucket) - VWAP(bucket + 1).

    Only pairs of adjacent buckets that both traded are kept.
    """
    frames = []
    for axis, anchor in AXES.items():
        bucket = bucket_expr(anchor, width_minutes).alias("bucket")
        per_bucket = (
            zone_trades.group_by("delivery_date", "delivery_start_utc", bucket)
            .agg(vwap_where(pl.lit(value=True)).alias("vwap_eur_mwh"))
            .sort(["delivery_start_utc", "bucket"], descending=[False, True])
        )
        contract = "delivery_start_utc"
        changes = (
            per_bucket.with_columns(
                pl.col("bucket").shift(1).over(contract).alias("prev_bucket"),
                pl.col("vwap_eur_mwh").shift(1).over(contract).alias("prev_vwap"),
            )
            .filter(pl.col("prev_bucket") == pl.col("bucket") + 1)
            .select(
                "delivery_date",
                "delivery_start_utc",
                pl.lit(axis).alias("axis"),
                "bucket",
                (pl.col("vwap_eur_mwh") - pl.col("prev_vwap")).alias("change_eur_mwh"),
            )
        )
        frames.append(changes)
    return pl.concat(frames)


def change_moments(changes: pl.DataFrame, by: list[str]) -> pl.DataFrame:
    """Count, sum, sum of squares and sum of absolute values of change_eur_mwh by `by`."""
    change = pl.col("change_eur_mwh")
    return changes.group_by(by).agg(
        pl.len().alias("n"),
        change.sum().alias("sum"),
        (change**2).sum().alias("sum_sq"),
        change.abs().sum().alias("sum_abs"),
    )
