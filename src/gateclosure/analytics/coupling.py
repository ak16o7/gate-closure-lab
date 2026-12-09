"""E. Coupling: how much of each contract trades with a foreign counterparty, and in which
direction.

A trade with one blank side is read as cross-border (the foreign counterparty is not named in
OMIE's file). This reading is a hypothesis: it is not validated against ENTSO-E cross-border
flows (no API token). Direction is seen from Iberia: a blank buyer means Iberia sells
(export), a blank seller means Iberia buys (import).

Per contract over all of its trades (each counted once): energy, cross-border energy, imports
and exports. The regime of a contract is ex post (whole-session share), so it describes the
market and is not a trading signal.
"""

import polars as pl

from gateclosure.analytics.config import CouplingConfig
from gateclosure.analytics.prepare import energy_where

REGIMES = ("isolated", "mixed", "coupled")


def contract_flows(trades: pl.DataFrame) -> pl.DataFrame:
    """Per contract: energy_mwh, xb_energy_mwh, import_mwh, export_mwh."""
    direction = pl.col("xb_direction")
    return trades.group_by("delivery_start_utc").agg(
        pl.col("energy_mwh").sum().alias("energy_mwh"),
        energy_where(pl.col("is_cross_border")).alias("xb_energy_mwh"),
        energy_where(direction == "import").alias("import_mwh"),
        energy_where(direction == "export").alias("export_mwh"),
    )


def regime_expr(config: CouplingConfig) -> pl.Expr:
    share = pl.col("xb_share")
    return (
        pl.when(share < config.isolated_below)
        .then(pl.lit(REGIMES[0]))
        .when(share >= config.coupled_from)
        .then(pl.lit(REGIMES[2]))
        .otherwise(pl.lit(REGIMES[1]))
    )


def classify(flows: pl.DataFrame, calendar: pl.DataFrame, config: CouplingConfig) -> pl.DataFrame:
    """Traded calendar contracts with xb_share, net_import_mwh and regime."""
    return (
        calendar.select("delivery_date", "delivery_start_utc", "hour_local", "month")
        .join(flows, on="delivery_start_utc")
        .filter(pl.col("energy_mwh") > 0)
        .with_columns(
            (pl.col("xb_energy_mwh") / pl.col("energy_mwh")).alias("xb_share"),
            (pl.col("import_mwh") - pl.col("export_mwh")).alias("net_import_mwh"),
        )
        .with_columns(regime_expr(config).alias("regime"))
    )
