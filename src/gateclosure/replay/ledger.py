"""Position ledger at a fixed resolution: every product is booked as its quarter-hour legs.

A trade's power (MW) applies to each leg it covers, so an hourly product is four quarter-hour
legs, a half-hour product two and a block as many as it spans. A leg's energy is power times
leg length. Positions are read as of a time t from fills with trade_ts_utc < t only, the same
no-look-ahead rule as the replay. Gate closure comes from the MarketSpec: a fill at or after
its product's gate closure is rejected, and `tradable` says which products are still open.

Fills: delivery_start_utc, delivery_end_utc, trade_ts_utc, side (+1 buy, -1 sell), qty_mw.
"""

import datetime as dt

import polars as pl

from gateclosure.gates import spec_gate_closure_expr
from gateclosure.spec import MarketSpec, Scope
from gateclosure.timeutil import TS_DTYPE, local_date_expr

RESOLUTION_MINUTES = 15
FILL_COLUMNS = ("delivery_start_utc", "delivery_end_utc", "trade_ts_utc", "side", "qty_mw")
_US_PER_MINUTE = 60_000_000


class LedgerError(ValueError):
    """A fill cannot be booked."""


def _check_fills(fills: pl.DataFrame, resolution_minutes: int) -> None:
    missing = [c for c in FILL_COLUMNS if c not in fills.columns]
    if missing:
        raise LedgerError(f"fills lack columns {missing}")
    step = resolution_minutes * _US_PER_MINUTE
    start = pl.col("delivery_start_utc").dt.epoch("us")
    length = pl.col("delivery_end_utc").dt.epoch("us") - start
    problems = fills.select(
        (~pl.col("side").is_in([1, -1])).sum().alias("side not +1/-1"),
        (pl.col("qty_mw") < 0).sum().alias("negative qty_mw"),
        (start % step != 0).sum().alias("start off the grid"),
        ((length <= 0) | (length % step != 0)).sum().alias("length not whole legs"),
        pl.col("trade_ts_utc").is_null().sum().alias("no trade time"),
    ).row(0, named=True)
    bad = {k: v for k, v in problems.items() if v}
    if bad:
        raise LedgerError(f"fills rejected ({resolution_minutes}-min ledger): {bad}")


def legs(fills: pl.DataFrame, resolution_minutes: int = RESOLUTION_MINUTES) -> pl.DataFrame:
    """One row per fill and leg: fill (row index), period_start_utc, power_mw, energy_mwh."""
    _check_fills(fills, resolution_minutes)
    step = pl.duration(minutes=resolution_minutes)
    n_legs = (
        pl.col("delivery_end_utc") - pl.col("delivery_start_utc")
    ).dt.total_minutes() // resolution_minutes
    return (
        fills.with_row_index("fill")
        .with_columns(pl.int_ranges(0, n_legs).alias("leg"))
        .explode("leg")
        .with_columns(
            (pl.col("delivery_start_utc") + step * pl.col("leg"))
            .cast(TS_DTYPE)
            .alias("period_start_utc"),
            (pl.col("side") * pl.col("qty_mw")).alias("power_mw"),
        )
        .with_columns(
            (pl.col("power_mw") * resolution_minutes / 60.0).alias("energy_mwh"),
        )
        .select("fill", "trade_ts_utc", "period_start_utc", "power_mw", "energy_mwh")
    )


def position(
    fills: pl.DataFrame,
    *,
    as_of_utc: dt.datetime | None = None,
    resolution_minutes: int = RESOLUTION_MINUTES,
) -> pl.DataFrame:
    """Net position per period from fills strictly before `as_of_utc` (all fills if None)."""
    booked = fills if as_of_utc is None else fills.filter(pl.col("trade_ts_utc") < as_of_utc)
    return (
        legs(booked, resolution_minutes)
        .group_by("period_start_utc")
        .agg(pl.col("power_mw").sum(), pl.col("energy_mwh").sum(), pl.len().alias("legs"))
        .sort("period_start_utc")
    )


def with_gate_closure(products: pl.DataFrame, spec: MarketSpec, scope: Scope) -> pl.DataFrame:
    """Add delivery_date, scope and gate_closure_utc to rows with delivery_start_utc."""
    out = products.with_columns(
        local_date_expr("delivery_start_utc", spec.tz).alias("delivery_date"),
        pl.lit(scope.value).alias("scope"),
    ).with_columns(spec_gate_closure_expr(spec).alias("gate_closure_utc"))
    if out.get_column("gate_closure_utc").null_count():
        raise LedgerError(f"{spec.zone}: no {scope} gate-closure rule for some delivery dates")
    return out


def book(
    fills: pl.DataFrame,
    spec: MarketSpec,
    scope: Scope,
    *,
    resolution_minutes: int = RESOLUTION_MINUTES,
) -> pl.DataFrame:
    """Legs of fills that all trade before their gate closure. Raises on any late fill."""
    closed = with_gate_closure(fills, spec, scope)
    late = closed.filter(pl.col("trade_ts_utc") >= pl.col("gate_closure_utc"))
    if late.height:
        first = late.sort("trade_ts_utc").row(0, named=True)
        raise LedgerError(
            f"{late.height} fills at or after gate closure ({scope}). First: product starting "
            f"{first['delivery_start_utc']} closed {first['gate_closure_utc']}, traded "
            f"{first['trade_ts_utc']}"
        )
    return legs(fills, resolution_minutes)


def tradable(
    products: pl.DataFrame, spec: MarketSpec, scope: Scope, as_of_utc: dt.datetime
) -> pl.DataFrame:
    """Products (delivery_start_utc, delivery_end_utc) with their gate closure and whether
    they can still trade at `as_of_utc` in `scope`."""
    return with_gate_closure(products, spec, scope).with_columns(
        (pl.lit(as_of_utc).cast(TS_DTYPE) < pl.col("gate_closure_utc")).alias("open")
    )
