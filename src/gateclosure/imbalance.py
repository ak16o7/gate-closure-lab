"""Published imbalance prices per contract, shared by the backtest and the analytics.

The market spec names the e·sios series (`imbalance.esios_long`, `imbalance.esios_short`):
a long imbalance receives the first, a short one pays the second (P.O. 14.4, sections 11.1
and 11.2, reports/qa.md, section 18).
"""

from pathlib import Path

import polars as pl

from gateclosure.spec import MarketSpec
from gateclosure.store import ESIOS, read_table

LONG_PRICE = "imbalance_long_price_eur_mwh"
SHORT_PRICE = "imbalance_short_price_eur_mwh"


def imbalance_price_table(store_dir: Path, spec: MarketSpec) -> pl.DataFrame | None:
    """The zone's published imbalance prices (`ts_utc`, long, short) per settlement period,
    or None when the spec names no series or the store does not hold both."""
    long_name, short_name = spec.imbalance.esios_long, spec.imbalance.esios_short
    if long_name is None or short_name is None or not (store_dir / ESIOS).exists():
        return None
    table = read_table(store_dir, ESIOS).filter(pl.col("indicator").is_in([long_name, short_name]))
    if table.get_column("indicator").n_unique() < 2:
        return None
    return (
        table.pivot(on="indicator", index="ts_utc", values="value", aggregate_function="first")
        .rename({long_name: LONG_PRICE, short_name: SHORT_PRICE})
        .sort("ts_utc")
    )


def contract_imbalance_prices(
    contracts: pl.DataFrame, prices: pl.DataFrame, period_minutes: int
) -> pl.DataFrame:
    """Mean published price over each contract's settlement periods, by `delivery_start_utc`.

    A contract gets a price only if every settlement period inside it has one.
    """
    keys = contracts.select("delivery_start_utc", "delivery_end_utc").sort("delivery_start_utc")
    dtype = keys.schema["delivery_start_utc"]
    lo, hi = keys.get_column("delivery_start_utc").min(), keys.get_column("delivery_end_utc").max()
    periods = (
        prices.with_columns(pl.col("ts_utc").cast(dtype))
        .filter((pl.col("ts_utc") >= lo) & (pl.col("ts_utc") < hi))
        .sort("ts_utc")
        .join_asof(keys, left_on="ts_utc", right_on="delivery_start_utc", strategy="backward")
        .filter(pl.col("ts_utc") < pl.col("delivery_end_utc"))
    )
    needed = (
        pl.col("delivery_end_utc") - pl.col("delivery_start_utc")
    ).dt.total_minutes() // period_minutes
    per = periods.group_by("delivery_start_utc").agg(
        pl.col(LONG_PRICE).mean(),
        pl.col(SHORT_PRICE).mean(),
        priced=pl.col(LONG_PRICE).is_not_null() & pl.col(SHORT_PRICE).is_not_null(),
    )
    per = per.with_columns(pl.col("priced").list.sum().alias("n_priced")).drop("priced")
    out = keys.join(per, on="delivery_start_utc", how="left")
    complete = pl.col("n_priced").fill_null(0) >= needed
    return out.with_columns(
        pl.when(complete).then(pl.col(LONG_PRICE)).alias(LONG_PRICE),
        pl.when(complete).then(pl.col(SHORT_PRICE)).alias(SHORT_PRICE),
    ).select("delivery_start_utc", LONG_PRICE, SHORT_PRICE)
