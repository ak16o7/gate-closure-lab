"""The outside option: settling an open position at the imbalance price instead of closing it
in the last hour before gate closure.

For each quarter-hour contract with a late price and published imbalance prices:

- a short position either buys late, at about ID1_gct, or pays the short imbalance price:
  `short_cost = short price - ID1_gct`, what staying short cost per MWh;
- a long position either sells late or receives the long imbalance price:
  `long_cost = ID1_gct - long price`, what staying long cost per MWh.

Positive means closing the position late was the better choice. The two add up to the gap
between the short and long prices (zero when one single price applies). Both are ex post: at
gate closure the imbalance price is not known yet. ID1_gct is a VWAP; closing late also pays
the half-spread and any fee, which this comparison leaves out.
"""

import datetime as dt

import polars as pl

from gateclosure.imbalance import LONG_PRICE, SHORT_PRICE

SHORT_COST = "short_cost_eur_mwh"
LONG_COST = "long_cost_eur_mwh"
DUAL = "dual_spread_eur_mwh"
SINGLE = "single_price"
LATE = "late_price_eur_mwh"
DEFINED = "late_price_defined"


def observations(
    contracts: pl.DataFrame,
    prices: pl.DataFrame,
    *,
    reference: str,
    start: dt.date,
    period_minutes: int,
    single_tolerance_eur_mwh: float,
) -> pl.DataFrame:
    """One row per contract of one settlement period with both imbalance prices, from `start`;
    the cost columns are null where the contract has no `reference` price."""
    minutes = (pl.col("delivery_end_utc") - pl.col("delivery_start_utc")).dt.total_minutes()
    late = pl.col(reference)
    return (
        contracts.filter((pl.col("delivery_date") >= start) & (minutes == period_minutes))
        .join(prices, on="delivery_start_utc", how="inner")
        .filter(pl.col(LONG_PRICE).is_not_null() & pl.col(SHORT_PRICE).is_not_null())
        .select(
            "delivery_date",
            "delivery_start_utc",
            "hour_local",
            late.alias(LATE),
            LONG_PRICE,
            SHORT_PRICE,
            (pl.col(SHORT_PRICE) - late).alias(SHORT_COST),
            (late - pl.col(LONG_PRICE)).alias(LONG_COST),
            (pl.col(SHORT_PRICE) - pl.col(LONG_PRICE)).alias(DUAL),
            ((pl.col(SHORT_PRICE) - pl.col(LONG_PRICE)).abs() <= single_tolerance_eur_mwh)
            .cast(pl.Float64)
            .alias(SINGLE),
            late.is_not_null().cast(pl.Float64).alias(DEFINED),
        )
        .sort("delivery_start_utc")
    )
