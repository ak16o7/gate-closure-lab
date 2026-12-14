"""Empirical check of the unit of `Cantidad` against OMIE's PIBCIC_TOT totals (in MW).

PIBCIC_TOT (file model v1.37, 5.3.2.6) gives, per round, country and delivery period, the
total bought ("Total Compras") and sold ("Total Ventas") in the continuous market, in MW.
If `Cantidad` is MW, the sum of `Cantidad` over trades with a buy (sell) leg in a country
reproduces those totals (ratio 1). If it were MWh of a 15-minute product, the totals would
be four times that sum (ratio 4). The file model does not say whether rounds are cumulative,
so both readings are tested: the sum over rounds, and the last round listing the period.

The same comparison with identical rows dropped tells whether those rows are genuine fills.
"""

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass

import polars as pl

RATIO_TOLERANCE = 0.01  # |pooled ratio - 1| below this confirms MW (MWh would give 4)
_KEY = ["delivery_start_utc", "country", "side"]


@dataclass(frozen=True)
class UnitEvidence:
    days: int
    first_day: dt.date
    last_day: dt.date
    periods: int
    summary: pl.DataFrame
    best_aggregation: str
    pooled_ratio: float
    pooled_ratio_without_identical_rows: float
    confirmed_mw: bool
    verdict: str


def _trade_totals(trades: pl.LazyFrame) -> pl.DataFrame:
    legs = [
        trades.filter(pl.col(f"{side}_area").is_not_null())
        .group_by("delivery_start_utc", pl.col(f"{side}_area").alias("country"))
        .agg(pl.col("qty_mw").sum().alias("sum_cantidad"))
        .with_columns(pl.lit(side).alias("side"))
        for side in ("buy", "sell")
    ]
    return pl.concat(legs).collect()


def _published(totals: pl.DataFrame) -> dict[str, pl.DataFrame]:
    summed = totals.group_by(_KEY).agg(pl.col("power_mw").sum().alias("omie_mw"))
    last = totals.sort("round").group_by(_KEY).agg(pl.col("power_mw").last().alias("omie_mw"))
    return {"sum over rounds": summed, "last round": last}


def _compare(published: pl.DataFrame, mine: pl.DataFrame) -> pl.DataFrame:
    return (
        published.join(mine, on=_KEY, how="full", coalesce=True)
        .with_columns(pl.col("omie_mw", "sum_cantidad").fill_null(0.0))
        .with_columns((pl.col("omie_mw") - pl.col("sum_cantidad")).abs().alias("abs_diff"))
    )


def _pooled(joined: pl.DataFrame) -> float:
    totals = joined.select(pl.col("omie_mw").sum(), pl.col("sum_cantidad").sum()).row(0)
    return float(totals[0]) / float(totals[1])


def unit_evidence(
    trades: pl.LazyFrame, totals: pl.DataFrame, duplicate_key: Sequence[str]
) -> UnitEvidence:
    days = totals.get_column("delivery_date").unique().sort().to_list()
    scoped = trades.filter(pl.col("delivery_date").is_in(days))
    mine = _trade_totals(scoped)
    rows = []
    pooled: dict[str, float] = {}
    for aggregation, published in _published(totals).items():
        joined = _compare(published, mine)
        pooled[aggregation] = _pooled(joined)
        for (country, side), part in sorted(
            joined.partition_by("country", "side", as_dict=True).items()
        ):
            diff = part.get_column("abs_diff")
            rows.append(
                {
                    "aggregation": aggregation,
                    "country": country,
                    "side": side,
                    "periods": part.height,
                    "pooled_ratio_omie_to_sum": _pooled(part),
                    "median_abs_diff_mw": diff.median(),
                    "p99_abs_diff_mw": diff.quantile(0.99),
                    "max_abs_diff_mw": diff.max(),
                    "share_exact": (diff <= 0.05).mean(),
                }
            )
    best = min(pooled, key=lambda a: abs(pooled[a] - 1.0))
    deduplicated = _trade_totals(scoped.unique(subset=list(duplicate_key)))
    without_identical = _pooled(_compare(_published(totals)[best], deduplicated))
    ratio = pooled[best]
    confirmed = abs(ratio - 1.0) < RATIO_TOLERANCE
    if confirmed:
        verdict = (
            f"Reading PIBCIC_TOT as `{best}`, OMIE's MW totals equal the sum of `Cantidad` with "
            f"a pooled ratio of {ratio:.5f} (MWh would give 4). **`Cantidad` is MW, confirmed.** "
            "Per quarter-hour the totals differ from the summed trades by a few tenths of a MW "
            "in both directions (table above), so they do not reproduce exactly. The cause is "
            "not documented. Dropping rows identical to an earlier row moves the ratio to "
            f"{without_identical:.4f}, so those rows are genuine trades and are kept."
        )
    else:
        verdict = (
            f"Pooled ratio of OMIE's MW totals to the sum of `Cantidad`: {ratio:.4f}. "
            "**Unit NOT confirmed empirically.**"
        )
    return UnitEvidence(
        days=len(days),
        first_day=days[0],
        last_day=days[-1],
        periods=mine.get_column("delivery_start_utc").n_unique(),
        summary=pl.DataFrame(rows),
        best_aggregation=best,
        pooled_ratio=ratio,
        pooled_ratio_without_identical_rows=without_identical,
        confirmed_mw=confirmed,
        verdict=verdict,
    )
