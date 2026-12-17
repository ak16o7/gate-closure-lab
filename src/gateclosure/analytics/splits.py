"""Expanding monthly train/test splits that never train on a target the test could not know.

Delivery sessions overlap: the first contracts of a month are traded, and their forecasts
made, while the last contracts of the month before are still open. A row of an earlier month
enters training only if its target was known (`known` column) before the first decision of
the test month (`decided` column). Rows still open at that point are left out.

The first decision is taken over every row of the test month, scored or not. Whether a row
has a target (`scored` column) depends on trades after its decision, so taking the cutoff
only over scored rows would let a later trade move it. Unscored rows are dropped after.
"""

import datetime as dt
from collections.abc import Iterator

import polars as pl


def monthly_splits(
    obs: pl.DataFrame, min_train_months: int, *, decided: str, known: str, scored: str
) -> Iterator[tuple[dt.date, pl.DataFrame, pl.DataFrame]]:
    """(month, train, test) for each month after the first `min_train_months`. Train and
    test hold only rows whose `scored` column is not null."""
    months: list[dt.date] = sorted(obs.get_column("month").unique().to_list())
    has_target = pl.col(scored).is_not_null()
    for i, month in enumerate(months):
        if i < min_train_months:
            continue
        rows = obs.filter(pl.col("month") == month)
        first = rows.get_column(decided).min()
        test = rows.filter(has_target)
        if test.is_empty():
            continue
        train = obs.filter((pl.col("month") < month) & (pl.col(known) < first) & has_target)
        if train.is_empty():
            continue
        yield month, train, test
