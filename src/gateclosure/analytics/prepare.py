"""Shared inputs of the Phase 2 analytics: trade columns, the contract calendar and halts.

Contracts are the delivery periods of complete delivery days, taken from OMIE's published
continuous-price calendar, in which every period appears whether it traded or not. Gate
closure comes from the MarketSpec. The day-ahead price of a contract is the price of the
day-ahead period that contains its start, which is hourly before the 15-minute day-ahead
regime.
"""

import datetime as dt
from collections.abc import Iterable, Sequence

import polars as pl

from gateclosure.adapters.omie import spec_gate_closure_expr
from gateclosure.spec import MarketSpec, Scope
from gateclosure.timeutil import TS_DTYPE, local_wall_time_to_utc

TRADE_COLUMNS = (
    "delivery_date",
    "delivery_start_utc",
    "gate_closure_utc",
    "trade_ts_utc",
    "price_eur_mwh",
    "energy_mwh",
    "buy_area",
    "sell_area",
    "buy_agent",
    "sell_agent",
    "is_cross_border",
    "xb_direction",
)

PRICE = pl.col("price_eur_mwh")
ENERGY = pl.col("energy_mwh")
TS = pl.col("trade_ts_utc")
GCT = pl.col("gate_closure_utc")
START = pl.col("delivery_start_utc")


def zone_leg(zone: str) -> pl.Expr:
    """Trades with at least one leg in `zone`, the set behind OMIE's published zone prices."""
    return (pl.col("buy_area") == zone) | (pl.col("sell_area") == zone)


def timed(trades: pl.DataFrame) -> pl.DataFrame:
    """Trades whose UTC timestamp is known; ambiguous DST stamps are excluded (SPEC 3.3)."""
    return trades.filter(TS.is_not_null())


def minutes(delta: pl.Expr) -> pl.Expr:
    """A Duration expression in minutes (Float64)."""
    return delta.dt.total_microseconds().cast(pl.Float64) / 60e6


def vwap_where(condition: pl.Expr) -> pl.Expr:
    """Volume-weighted average price of the rows meeting `condition`; null when none do."""
    energy = ENERGY.filter(condition).sum()
    value = (PRICE * ENERGY).filter(condition).sum()
    return pl.when(energy > 0).then(value / energy)


def energy_where(condition: pl.Expr) -> pl.Expr:
    return ENERGY.filter(condition).sum()


def contract_calendar(
    cont_prices: pl.DataFrame,
    day_ahead: pl.DataFrame,
    days: Sequence[dt.date],
    spec: MarketSpec,
) -> pl.DataFrame:
    """One row per delivery period of `spec.zone` on `days`.

    Columns: delivery_date, delivery_start_utc, delivery_end_utc, gate_closure_utc,
    hour_local, month, da_price_eur_mwh (null where no day-ahead price exists),
    da_period_minutes.
    """
    calendar = (
        cont_prices.filter(pl.col("delivery_date").is_in(list(days)))
        .select("delivery_date", "delivery_start_utc", "period_minutes")
        .with_columns(
            (START + pl.duration(minutes=pl.col("period_minutes"))).alias("delivery_end_utc"),
            pl.lit(Scope.INTRAZONAL.value).alias("scope"),
        )
        .with_columns(
            spec_gate_closure_expr(spec).alias("gate_closure_utc"),
            START.dt.convert_time_zone(spec.timezone).dt.hour().cast(pl.Int8).alias("hour_local"),
            pl.col("delivery_date").dt.truncate("1mo").alias("month"),
        )
        .drop("scope", "period_minutes")
        .sort("delivery_start_utc")
    )
    da = (
        day_ahead.filter(pl.col("zone") == spec.zone)
        .select(
            pl.col("delivery_start_utc").alias("da_start_utc"),
            pl.col("delivery_end_utc").alias("da_end_utc"),
            pl.col("price_eur_mwh").alias("da_price_eur_mwh"),
            pl.col("period_minutes").alias("da_period_minutes"),
        )
        .sort("da_start_utc")
    )
    joined = calendar.join_asof(
        da, left_on="delivery_start_utc", right_on="da_start_utc", strategy="backward"
    )
    inside = pl.col("da_end_utc") > START
    return joined.with_columns(
        pl.when(inside).then(pl.col("da_price_eur_mwh")).alias("da_price_eur_mwh"),
        pl.when(inside).then(pl.col("da_period_minutes")).alias("da_period_minutes"),
    ).drop("da_start_utc", "da_end_utc")


def halt_events(
    spec: MarketSpec, names: Iterable[str], delivery_days: Iterable[dt.date]
) -> pl.DataFrame:
    """Scheduled continuous-trading halts for each delivery day, from the MarketSpec.

    An auction held on day X for delivery X + delivery_day_offset halts the contracts of
    that delivery day. Columns: auction, delivery_date, halt_start_utc, halt_end_utc.
    """
    wanted = set(names)
    tz = spec.tz
    rows: list[dict[str, object]] = []
    for day in delivery_days:
        for halt in spec.halts_on(day):
            if halt.name not in wanted:
                continue
            held = day - dt.timedelta(days=halt.delivery_day_offset)
            rows.append(
                {
                    "auction": halt.name,
                    "delivery_date": day,
                    "halt_start_utc": local_wall_time_to_utc(held, halt.start_local, tz),
                    "halt_end_utc": local_wall_time_to_utc(held, halt.end_local, tz),
                }
            )
    schema = {
        "auction": pl.String(),
        "delivery_date": pl.Date(),
        "halt_start_utc": TS_DTYPE,
        "halt_end_utc": TS_DTYPE,
    }
    return pl.DataFrame(rows, schema=schema)
