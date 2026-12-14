"""Coverage of the optional e·sios series over the QA window (reports/qa.md, section 18)."""

import datetime as dt
from zoneinfo import ZoneInfo

import polars as pl

from gateclosure.ingest.esios import EsiosSpec


def window_utc(days: list[dt.date], tz: ZoneInfo) -> tuple[dt.datetime, dt.datetime]:
    """[local midnight of the first day, local midnight after the last day), in UTC."""
    first = dt.datetime.combine(days[0], dt.time(), tzinfo=tz).astimezone(dt.UTC)
    after = days[-1] + dt.timedelta(days=1)
    last = dt.datetime.combine(after, dt.time(), tzinfo=tz).astimezone(dt.UTC)
    return first, last


def esios_coverage(
    table: pl.DataFrame, spec: EsiosSpec, days: list[dt.date], tz: ZoneInfo
) -> pl.DataFrame:
    """Per configured indicator: values expected on its grid over the window, present,
    missing, null and duplicated, with the first and last timestamp found."""
    lo, hi = window_utc(days, tz)
    minutes = (hi - lo).total_seconds() / 60
    rows = []
    for name, indicator in spec.indicators.items():
        inside = table.filter(
            (pl.col("indicator") == name) & (pl.col("ts_utc") >= lo) & (pl.col("ts_utc") < hi)
        )
        on_grid = inside.filter(
            (
                (pl.col("ts_utc").dt.epoch("s") - int(lo.timestamp()))
                % (indicator.period_minutes * 60)
            )
            == 0
        )
        present = on_grid.filter(pl.col("value").is_not_null()).get_column("ts_utc").n_unique()
        expected = int(minutes // indicator.period_minutes)
        rows.append(
            {
                "indicator": name,
                "id": indicator.id,
                "period_minutes": indicator.period_minutes,
                "unit": indicator.unit,
                "expected": expected,
                "present": present,
                "missing": expected - present,
                "nulls": inside.get_column("value").null_count(),
                "duplicates": inside.height - inside.get_column("ts_utc").n_unique(),
                "first_utc": inside.get_column("ts_utc").min(),
                "last_utc": inside.get_column("ts_utc").max(),
            }
        )
    return pl.DataFrame(rows)
