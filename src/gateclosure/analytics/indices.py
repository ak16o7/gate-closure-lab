"""B. Gate-closure-relative price indices, and why delivery-relative ones break in Iberia.

Per contract, from trades with a leg in the reference zone:

* `idfull`: VWAP of every timed trade of the contract;
* `id3_gct`, `id1_gct`: VWAP over [GC - 3h, GC] and [GC - 1h, GC];
* `id3_del`, `id1_del`: the delivery-relative windows [start - 3h, start) and
  [start - 1h, start), as defined for EPEX's ID3 and ID1.

With 24 hourly gate-closure rounds, gate closure is 60 to 105 minutes before delivery, so the
last hour before delivery holds no trades and `id1_del` is undefined.
"""

import polars as pl

from gateclosure.analytics.config import IndicesConfig
from gateclosure.analytics.prepare import GCT, START, TS, energy_where, vwap_where

INDICES = ("idfull", "id3_gct", "id1_gct", "id3_del", "id1_del")


def index_windows(config: IndicesConfig) -> dict[str, pl.Expr]:
    id3 = pl.duration(minutes=config.id3_minutes)
    id1 = pl.duration(minutes=config.id1_minutes)
    return {
        "idfull": TS.is_not_null(),
        "id3_gct": (GCT - id3 <= TS) & (TS <= GCT),
        "id1_gct": (GCT - id1 <= TS) & (TS <= GCT),
        "id3_del": (START - id3 <= TS) & (TS < START),
        "id1_del": (START - id1 <= TS) & (TS < START),
    }


def contract_indices(zone_trades: pl.DataFrame, config: IndicesConfig) -> pl.DataFrame:
    """Per contract: `<index>_eur_mwh` (null if no trade), `<index>_energy_mwh`."""
    aggs: list[pl.Expr] = []
    for name, window in index_windows(config).items():
        aggs += [
            vwap_where(window).alias(f"{name}_eur_mwh"),
            energy_where(window).alias(f"{name}_energy_mwh"),
        ]
    return zone_trades.group_by("delivery_start_utc").agg(aggs)


def with_calendar(indices: pl.DataFrame, calendar: pl.DataFrame) -> pl.DataFrame:
    """Every contract of the calendar (untraded ones too), with the ID3_gct - DA spread."""
    filled = {f"{name}_energy_mwh": 0.0 for name in INDICES}
    return (
        calendar.join(indices, on="delivery_start_utc", how="left")
        .with_columns(pl.col(c).fill_null(v) for c, v in filled.items())
        .with_columns(
            (pl.col("id3_gct_eur_mwh") - pl.col("da_price_eur_mwh")).alias(
                "id3_gct_minus_da_eur_mwh"
            ),
            (pl.col("id1_gct_eur_mwh") - pl.col("da_price_eur_mwh")).alias(
                "id1_gct_minus_da_eur_mwh"
            ),
        )
    )


def daily_coverage(contracts: pl.DataFrame) -> pl.DataFrame:
    """Per delivery day: contracts, contracts with each index defined, energy in each window."""
    aggs = [pl.len().alias("contracts")]
    for name in INDICES:
        aggs += [
            pl.col(f"{name}_eur_mwh").is_not_null().sum().alias(f"{name}_defined"),
            pl.col(f"{name}_energy_mwh").sum().alias(f"{name}_energy_mwh"),
        ]
    return contracts.group_by("delivery_date").agg(aggs).sort("delivery_date")
