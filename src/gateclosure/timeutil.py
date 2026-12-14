"""Time handling. Everything is UTC internally. Local time appears only at parsing.

Period k of a delivery day starts at local midnight (converted to UTC) plus (k - 1) times
the period length in absolute time. This is correct on 92-, 96- and 100-period days, and
wall-clock arithmetic is never used.
"""

import datetime as dt
from zoneinfo import ZoneInfo

import polars as pl

UTC = dt.UTC
TS_DTYPE = pl.Datetime("us", "UTC")


def local_midnight_utc(day: dt.date, tz: ZoneInfo) -> dt.datetime:
    """UTC instant of local midnight at the start of `day`."""
    return dt.datetime.combine(day, dt.time(0), tzinfo=tz).astimezone(UTC)


def periods_in_day(day: dt.date, tz: ZoneInfo, period_minutes: int = 15) -> int:
    """Number of delivery periods in a local day (92/96/100 for quarter-hours)."""
    length = local_midnight_utc(day + dt.timedelta(days=1), tz) - local_midnight_utc(day, tz)
    periods, remainder = divmod(length, dt.timedelta(minutes=period_minutes))
    if remainder:
        raise ValueError(f"{day} is not a whole number of {period_minutes}-minute periods")
    return periods


def period_start_utc(
    day: dt.date, period: int, tz: ZoneInfo, period_minutes: int = 15
) -> dt.datetime:
    """UTC start of period `period` (1-based) of delivery day `day`."""
    if not 1 <= period <= periods_in_day(day, tz, period_minutes):
        raise ValueError(f"period {period} does not exist on {day}")
    return local_midnight_utc(day, tz) + (period - 1) * dt.timedelta(minutes=period_minutes)


def local_wall_time_to_utc(
    day: dt.date, time: dt.time, tz: ZoneInfo, *, fold: int = 0
) -> dt.datetime:
    return dt.datetime.combine(day, time, tzinfo=tz).replace(fold=fold).astimezone(UTC)


def midnight_utc_expr(date_col: str | pl.Expr, tz: ZoneInfo) -> pl.Expr:
    """Polars expression: UTC instant of local midnight of a Date column."""
    expr = pl.col(date_col) if isinstance(date_col, str) else date_col
    return (
        expr.cast(pl.Datetime("us"))
        .dt.replace_time_zone(tz.key, ambiguous="earliest", non_existent="raise")
        .dt.convert_time_zone("UTC")
    )


def period_start_expr(date_col: str, period_col: str, tz: ZoneInfo, period_minutes: int) -> pl.Expr:
    """Polars expression: UTC start of period k = midnight_utc + (k - 1) * period length."""
    step = pl.duration(minutes=(pl.col(period_col) - 1) * period_minutes)
    return midnight_utc_expr(date_col, tz) + step


def local_date_expr(ts_utc_col: str | pl.Expr, tz: ZoneInfo) -> pl.Expr:
    """Polars expression: local calendar date of a UTC timestamp."""
    expr = pl.col(ts_utc_col) if isinstance(ts_utc_col, str) else ts_utc_col
    return expr.dt.convert_time_zone(tz.key).dt.date()
