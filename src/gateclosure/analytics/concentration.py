"""F. Concentration: Herfindahl-Hirschman index of agent volume by time to gate closure.

Each Iberian leg of a trade credits its energy to that leg's agent; the foreign leg of a
cross-border trade has no agent and is left out. Per delivery day and bucket of minutes to
gate closure, HHI = 10,000 x sum of squared agent shares. Only the index and the number of
agents leave this module; agent codes never do.
"""

import itertools
from collections.abc import Sequence

import polars as pl

from gateclosure.analytics.prepare import ENERGY, GCT, TS, minutes


def bucket_labels(edges: Sequence[int]) -> list[str]:
    labels = [f"{lo}-{hi}" for lo, hi in itertools.pairwise(edges)]
    return [*labels, f"{edges[-1]}+"]


def bucket_expr(edges: Sequence[int]) -> pl.Expr:
    """Label of the minutes-to-gate-closure bucket [lo, hi); the last bucket is open."""
    left = minutes(GCT - TS)
    labels = bucket_labels(edges)
    expr: pl.Expr = pl.lit(labels[-1])
    for hi, label in reversed(list(zip(edges[1:], labels[:-1], strict=True))):
        expr = pl.when(left < hi).then(pl.lit(label)).otherwise(expr)
    return expr


def daily_hhi(trades: pl.DataFrame, edges: Sequence[int]) -> pl.DataFrame:
    """Per delivery day and bucket: hhi (0-10,000), agents, energy_mwh (sum over legs)."""
    bucketed = trades.with_columns(bucket_expr(edges).alias("bucket"))
    legs = pl.concat(
        [
            bucketed.select(
                "delivery_date", "bucket", pl.col(f"{side}_agent").alias("agent"), ENERGY
            )
            for side in ("buy", "sell")
        ]
    ).drop_nulls("agent")
    per_agent = legs.group_by("delivery_date", "bucket", "agent").agg(ENERGY.sum())
    share = ENERGY / ENERGY.sum().over("delivery_date", "bucket")
    return (
        per_agent.with_columns(share.alias("share"))
        .group_by("delivery_date", "bucket")
        .agg(
            (10_000 * (pl.col("share") ** 2).sum()).alias("hhi"),
            pl.len().alias("agents"),
            ENERGY.sum().alias("energy_mwh"),
        )
        .sort("delivery_date", "bucket")
    )
