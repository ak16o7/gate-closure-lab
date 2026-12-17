"""Expanding monthly train/test splits that never train on a target the test could not know.

Delivery sessions overlap: the first contracts of a month are traded, and their forecasts
made, while the last contracts of the month before are still open. A row of an earlier month
enters training only if its target was known (`known` column) before the first decision of
the test month (`decided` column). Rows still open at that point are left out.
"""

import datetime as dt
from collections.abc import Iterator

import polars as pl


def monthly_splits(
    obs: pl.DataFrame, min_train_months: int, *, decided: str, known: str
) -> Iterator[tuple[dt.date, pl.DataFrame, pl.DataFrame]]:
    """(month, train, test) for each month after the first `min_train_months`."""
    months: list[dt.date] = sorted(obs.get_column("month").unique().to_list())
    for i, month in enumerate(months):
        if i < min_train_months:
            continue
        test = obs.filter(pl.col("month") == month)
        if test.is_empty():
            continue
        first = test.get_column(decided).min()
        train = obs.filter((pl.col("month") < month) & (pl.col(known) < first))
        if train.is_empty():
            continue
        yield month, train, test
