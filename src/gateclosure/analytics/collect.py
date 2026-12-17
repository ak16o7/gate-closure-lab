"""Read the store one month at a time and build the aggregates every Phase 2 item needs.

Trades for delivery day D sit in partition D only, so per-month chunks never split a day and
per-day sums from different chunks simply concatenate. Agent codes are used only inside
`concentration.daily_hhi`. No aggregate kept here carries them.
"""

import datetime as dt
import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import polars as pl

from gateclosure.analytics import (
    auctions,
    concentration,
    coupling,
    efficiency,
    fundamentals,
    indices,
    outside_option,
)
from gateclosure.analytics import term_structure as ts
from gateclosure.analytics.config import AnalyticsConfig
from gateclosure.analytics.prepare import (
    TRADE_COLUMNS,
    contract_calendar,
    halt_events,
    timed,
    zone_leg,
)
from gateclosure.imbalance import contract_imbalance_prices, imbalance_price_table
from gateclosure.spec import MarketSpec
from gateclosure.store import (
    CONT_PRICES,
    DAY_AHEAD,
    ESIOS,
    INTRADAY_AUCTIONS,
    read_table,
    scan_trades,
)

EFFICIENCY_COLUMNS = (
    "delivery_date",
    "delivery_start_utc",
    "gate_closure_utc",
    "decision_utc",
    "month",
    "hour_local",
    *efficiency.NUMERIC_FEATURES,
    "vwap_tau_eur_mwh",
    "y_eur_mwh",
)


@dataclass(frozen=True)
class Aggregates:
    days: list[dt.date]
    calendar: pl.DataFrame
    volume: pl.DataFrame
    change_moments: pl.DataFrame
    contract_change_moments: pl.DataFrame
    contracts: pl.DataFrame
    efficiency_obs: dict[int, pl.DataFrame]
    auction_contracts: pl.DataFrame
    auction_profile: pl.DataFrame
    flows: pl.DataFrame
    hhi: pl.DataFrame
    # Hourly forecast revisions (e·sios). None when the store has no e·sios series.
    revisions: pl.DataFrame | None = None
    # Quarter-hour contracts with published imbalance prices (section H). None without them.
    outside: pl.DataFrame | None = None


def month_chunks(days: Sequence[dt.date]) -> list[list[dt.date]]:
    return [
        list(group) for _, group in itertools.groupby(sorted(days), key=lambda d: (d.year, d.month))
    ]


def load_chunk(store_dir: Path, days: list[dt.date]) -> pl.DataFrame:
    return (
        scan_trades(store_dir, start=days[0], end=days[-1])
        .filter(pl.col("delivery_date").is_in(days))
        .select(TRADE_COLUMNS)
        .collect()
    )


def collect_aggregates(
    store_dir: Path,
    spec: MarketSpec,
    config: AnalyticsConfig,
    days: Sequence[dt.date],
    *,
    log: Callable[[str], None] = lambda _: None,
) -> Aggregates:
    """Aggregates over `days` for the reference zone `spec.zone`."""
    zone = spec.zone
    calendar = contract_calendar(
        read_table(store_dir, CONT_PRICES), read_table(store_dir, DAY_AHEAD), days, spec
    )
    all_halts = halt_events(spec, (h.name for h in spec.auction_halts), days)
    covered = auctions.covered_contracts(
        halt_events(spec, config.auctions.halts, days),
        read_table(store_dir, INTRADAY_AUCTIONS),
        zone,
    )
    late_bucket = config.indices.id3_minutes // config.term_structure.bucket_minutes
    width = config.term_structure.bucket_minutes
    parts: dict[str, list[pl.DataFrame]] = {
        k: []
        for k in (
            "volume",
            "moments",
            "contract_moments",
            "indices",
            "auction",
            "profile",
            "flows",
            "hhi",
        )
    }
    eff_parts: dict[int, list[pl.DataFrame]] = {tau: [] for tau in config.efficiency.taus_minutes}

    for chunk in month_chunks(days):
        log(f"analytics: {chunk[0]:%Y-%m} ({len(chunk)} days)")
        trades = load_chunk(store_dir, chunk)
        known = timed(trades)
        zone_trades = known.filter(zone_leg(zone))
        cal = calendar.filter(pl.col("delivery_date").is_in(chunk))

        parts["volume"].append(ts.volume_by_bucket(known, width))
        changes = ts.bucket_vwap_changes(zone_trades, width)
        parts["moments"].append(ts.change_moments(changes, ["delivery_date", "axis", "bucket"]))
        late = changes.filter((pl.col("axis") == "gct") & (pl.col("bucket") < late_bucket))
        parts["contract_moments"].append(
            ts.change_moments(late, ["delivery_date", "delivery_start_utc"])
        )
        parts["indices"].append(indices.contract_indices(zone_trades, config.indices))

        halts = all_halts.filter(pl.col("delivery_date").is_in(chunk))
        for tau in config.efficiency.taus_minutes:
            decisions = efficiency.decision_times(cal, tau)
            features = efficiency.decision_features(
                efficiency.trades_before(zone_trades, decisions),
                decisions,
                halts,
                config.efficiency,
            )
            target = efficiency.targets(zone_trades, decisions, config.indices.id1_minutes)
            eff_parts[tau].append(
                efficiency.observations(features, target).select(EFFICIENCY_COLUMNS)
            )

        cov = covered.filter(pl.col("delivery_date").is_in(chunk))
        parts["auction"].append(auctions.contract_windows(zone_trades, cov, config.auctions))
        parts["profile"].append(auctions.minute_profile(zone_trades, cov, config.auctions))
        parts["flows"].append(coupling.contract_flows(trades))
        parts["hhi"].append(
            concentration.daily_hhi(known, config.concentration.bucket_edges_minutes)
        )

    contracts = indices.with_calendar(pl.concat(parts["indices"]), calendar)
    return Aggregates(
        days=sorted(days),
        calendar=calendar,
        volume=pl.concat(parts["volume"]),
        change_moments=pl.concat(parts["moments"]),
        contract_change_moments=pl.concat(parts["contract_moments"]),
        contracts=contracts,
        efficiency_obs={tau: pl.concat(frames) for tau, frames in eff_parts.items()},
        auction_contracts=pl.concat(parts["auction"]),
        auction_profile=pl.concat(parts["profile"]),
        flows=coupling.classify(pl.concat(parts["flows"]), calendar, config.coupling),
        hhi=pl.concat(parts["hhi"]),
        revisions=_revisions(store_dir, config),
        outside=_outside(store_dir, spec, config, contracts),
    )


def _outside(
    store_dir: Path, spec: MarketSpec, config: AnalyticsConfig, contracts: pl.DataFrame
) -> pl.DataFrame | None:
    o_cfg = config.outside_option
    if o_cfg is None:
        return None
    table = imbalance_price_table(store_dir, spec)
    if table is None:
        return None
    period = spec.imbalance.settlement_period_minutes
    return outside_option.observations(
        contracts,
        contract_imbalance_prices(contracts, table, period),
        reference=f"{o_cfg.reference_index}_eur_mwh",
        start=config.da_quarter_hour_start,
        period_minutes=period,
        single_tolerance_eur_mwh=o_cfg.single_price_tolerance_eur_mwh,
    )


def _revisions(store_dir: Path, config: AnalyticsConfig) -> pl.DataFrame | None:
    if config.fundamentals is None or not (store_dir / ESIOS).exists():
        return None
    table = read_table(store_dir, ESIOS)
    f = config.fundamentals
    wanted = {*f.demand, *f.wind, *f.solar}
    if wanted.isdisjoint(table.get_column("indicator").unique().to_list()):
        return None  # imbalance prices only: section G is skipped, a partial set still fails
    return fundamentals.hourly_revisions(table, f)
