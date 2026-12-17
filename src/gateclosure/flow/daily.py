"""Per-chunk flow aggregates: legs by archetype, markouts, pairs, net-position paths.

A trade has two legs: the buyer (side +1) and the seller (side -1). Each Iberian leg is
classified by its unit's archetype. The blank leg of a cross-border trade is `foreign`.
Markouts (SPEC 4, Phase 4): markout_h = side x (reference_h - price), where reference_h is
the VWAP of the contract's trades in [t + h - w, t + h + w]. When t + h is after gate
closure the SPEC takes ID1_gct instead. ID1_gct averages the last hour, which can include
trades made before the trade itself, so that comparison is not a later move: it is kept
apart (`late_*` columns) and never pooled with the forward markout. Reference prices use
every timed trade with a leg in the reference zone.

Outputs are per delivery day and archetype, except `agents`, which holds per-agent volume
summed over the chunk for disclosure control. Agent codes stay in memory: nothing written
to disk or to reports carries them.
"""

from dataclasses import dataclass
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl
from numpy.typing import NDArray

from gateclosure.analytics.concentration import bucket_expr
from gateclosure.analytics.config import IndicesConfig
from gateclosure.analytics.indices import contract_indices
from gateclosure.analytics.prepare import ENERGY, PRICE, START, TS, minutes, zone_leg
from gateclosure.flow.config import FOREIGN, UNREGISTERED, FlowConfig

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
    "buy_unit",
    "sell_unit",
    "is_cross_border",
    "is_self_trade",
)
US_PER_MINUTE = 60_000_000
_CONTRACT_SHIFT = 44  # 2^44 us is about 200 days: room for a chunk's trade times


@dataclass(frozen=True)
class ChunkFlow:
    cube: pl.DataFrame  # day, archetype, side, bucket, hour, xb: energy, legs, markout sums
    agents: pl.DataFrame  # archetype, agent, side, bucket, hour: energy over the chunk
    pairs: pl.DataFrame  # day, archetype: unit-contract pairs, two-sided, gross, |net|
    path: pl.DataFrame  # day, archetype, bin: net energy (buy - sell)
    self_trades: pl.DataFrame  # day, archetype: energy of legs in self-trades
    coverage: pl.DataFrame  # day: identified, registered and unmapped leg energy


def reference_prices(
    trades: pl.DataFrame, horizons: tuple[int, ...], half_window_minutes: float, id1: pl.Series
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """(forward, late): (n_trades, n_horizons) reference prices for trades sorted by
    contract, then time.

    forward is the VWAP around t + h where t + h is at or before gate closure, NaN after it or
    for a window with no trade. late is the contract's ID1_gct (`id1`, NaN if undefined) where
    t + h is after gate closure, NaN before it.
    """
    contract = trades.get_column("delivery_start_utc").rank("dense").cast(pl.Int64).to_numpy() - 1
    ts = trades.get_column("trade_ts_utc").dt.epoch("us").to_numpy()
    gct = trades.get_column("gate_closure_utc").dt.epoch("us").to_numpy()
    price = trades.get_column("price_eur_mwh").to_numpy()
    energy = trades.get_column("energy_mwh").to_numpy()
    base = int(ts.min()) - 24 * 60 * US_PER_MINUTE
    key = (contract << _CONTRACT_SHIFT) | (ts - base)
    if np.any(np.diff(key) < 0):
        raise ValueError("trades must be sorted by contract, then trade time")
    cum_e = np.concatenate([[0.0], np.cumsum(energy)])
    cum_pe = np.concatenate([[0.0], np.cumsum(price * energy)])
    half = round(half_window_minutes * US_PER_MINUTE)
    id1_values = id1.to_numpy().astype(np.float64)
    forward = np.full((len(ts), len(horizons)), np.nan)
    late = np.full((len(ts), len(horizons)), np.nan)
    for k, h in enumerate(horizons):
        target = ts + h * US_PER_MINUTE
        lo = np.searchsorted(key, (contract << _CONTRACT_SHIFT) | (target - half - base), "left")
        hi = np.searchsorted(key, (contract << _CONTRACT_SHIFT) | (target + half - base), "right")
        e = cum_e[hi] - cum_e[lo]
        with np.errstate(invalid="ignore", divide="ignore"):
            vwap = np.where(e > 0, (cum_pe[hi] - cum_pe[lo]) / e, np.nan)
        after = target > gct
        forward[:, k] = np.where(after, np.nan, vwap)
        late[:, k] = np.where(after, id1_values, np.nan)
    return forward, late


def _legs(trades: pl.DataFrame, archetype_of: pl.DataFrame) -> pl.DataFrame:
    """Buy and sell legs with archetype (unit register) or `foreign` (blank side)."""
    shared = [c for c in trades.columns if not c.startswith(("buy_", "sell_"))]
    legs = pl.concat(
        [
            trades.select(
                *shared,
                pl.lit(sign, pl.Int8).alias("side"),
                pl.col(f"{name}_agent").alias("agent"),
                pl.col(f"{name}_unit").alias("unit"),
            )
            for name, sign in (("buy", 1), ("sell", -1))
        ]
    )
    return legs.join(archetype_of, on="unit", how="left").with_columns(
        pl.when(pl.col("agent").is_null())
        .then(pl.lit(FOREIGN))
        .otherwise(pl.col("archetype").fill_null(UNREGISTERED))
        .alias("archetype"),
        pl.col("registered").fill_null(value=False),
        pl.col("unmapped").fill_null(value=False),
    )


def chunk_flow(
    raw_trades: pl.DataFrame,
    archetype_of: pl.DataFrame,
    cfg: FlowConfig,
    indices: IndicesConfig,
    tz: ZoneInfo,
) -> ChunkFlow:
    """All per-day aggregates of the delivery days in `raw_trades`.

    `archetype_of` maps unit -> archetype, with flags `registered` (unit in the register)
    and `unmapped` (technology in no configured list).
    """
    m = cfg.markouts
    trades = (
        raw_trades.filter(zone_leg(cfg.reference_zone) & TS.is_not_null())
        .sort("delivery_start_utc", "trade_ts_utc")
        .with_columns(pl.col("is_self_trade").fill_null(value=False))
    )
    id1 = contract_indices(trades, indices).select("delivery_start_utc", "id1_gct_eur_mwh")
    trades = trades.join(id1, on="delivery_start_utc", how="left", maintain_order="left")
    refs, late_refs = reference_prices(
        trades, m.horizons_minutes, m.half_window_minutes, trades.get_column("id1_gct_eur_mwh")
    )
    midnight = (
        pl.col("delivery_date")
        .cast(pl.Datetime("us"))
        .dt.replace_time_zone(tz.key)
        .dt.convert_time_zone("UTC")
    )
    liq = cfg.liquidity
    since = minutes(TS - midnight) - 60.0 * liq.path_start_hours
    trades = trades.with_columns(
        *(pl.Series(f"ref_{h}", refs[:, k]) for k, h in enumerate(m.horizons_minutes)),
        *(pl.Series(f"late_ref_{h}", late_refs[:, k]) for k, h in enumerate(m.horizons_minutes)),
        bucket_expr(m.bucket_edges_minutes).alias("bucket"),
        START.dt.convert_time_zone(tz.key).dt.hour().cast(pl.Int8).alias("hour"),
        (since // liq.path_bin_minutes).cast(pl.Int32).alias("bin"),
        pl.col("is_cross_border").fill_null(value=False).alias("xb"),
    )
    legs = _legs(trades, archetype_of)
    identified = pl.col("agent").is_not_null()

    coverage = legs.group_by("delivery_date").agg(
        ENERGY.filter(identified).sum().alias("identified_energy_mwh"),
        ENERGY.filter(identified & pl.col("registered")).sum().alias("registered_energy_mwh"),
        ENERGY.filter(identified & pl.col("unmapped")).sum().alias("unmapped_energy_mwh"),
    )
    self_trades = (
        legs.filter(pl.col("is_self_trade"))
        .group_by("delivery_date", "archetype")
        .agg(ENERGY.sum().alias("self_energy_mwh"))
    )
    if cfg.exclude_self_trades:
        legs = legs.filter(~pl.col("is_self_trade"))

    marks: list[pl.Expr] = []
    for h in m.horizons_minutes:
        for prefix in ("", "late_"):
            markout = pl.col("side").cast(pl.Float64) * (pl.col(f"{prefix}ref_{h}") - PRICE)
            defined = markout.is_not_nan() & markout.is_not_null()
            marks += [
                ENERGY.filter(defined).sum().alias(f"{prefix}defined_energy_mwh_{h}"),
                (ENERGY * markout).filter(defined).sum().alias(f"{prefix}markout_energy_eur_{h}"),
            ]
    cube = legs.group_by("delivery_date", "archetype", "side", "bucket", "hour", "xb").agg(
        ENERGY.sum().alias("energy_mwh"), pl.len().alias("legs"), *marks
    )
    agents = (
        legs.filter(identified)
        .group_by("archetype", "agent", "side", "bucket", "hour")
        .agg(ENERGY.sum().alias("energy_mwh"))
    )
    per_pair = (
        legs.filter(identified)
        .group_by("delivery_date", "archetype", "unit", "delivery_start_utc")
        .agg(
            ENERGY.filter(pl.col("side") == 1).sum().alias("bought"),
            ENERGY.filter(pl.col("side") == -1).sum().alias("sold"),
        )
    )
    pairs = per_pair.group_by("delivery_date", "archetype").agg(
        pl.len().alias("pairs"),
        ((pl.col("bought") > 0) & (pl.col("sold") > 0)).sum().alias("two_sided_pairs"),
        (pl.col("bought") + pl.col("sold")).sum().alias("gross_mwh"),
        (pl.col("bought") - pl.col("sold")).abs().sum().alias("abs_net_mwh"),
    )
    path = (
        legs.filter((pl.col("bin") >= 0) & (pl.col("bin") < liq.path_bins))
        .group_by("delivery_date", "archetype", "bin")
        .agg((ENERGY * pl.col("side").cast(pl.Float64)).sum().alias("net_mwh"))
    )
    return ChunkFlow(
        cube=cube,
        agents=agents,
        pairs=pairs,
        path=path,
        self_trades=self_trades,
        coverage=coverage,
    )


def archetype_table(units: pl.DataFrame, cfg: FlowConfig) -> pl.DataFrame:
    """unit -> archetype, registered, unmapped, from the parsed register."""
    mapping = cfg.technology_map()
    return units.select(
        "unit",
        pl.col("technology")
        .replace_strict(mapping, default=cfg.disclosure.fallback, return_dtype=pl.String)
        .alias("archetype"),
        pl.lit(value=True).alias("registered"),
        pl.col("technology").is_in(list(mapping)).not_().fill_null(value=True).alias("unmapped"),
    )
