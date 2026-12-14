"""Phase 3 entry point: benchmarks, day inputs from the store, and the day-parallel run.

Delivery days are independent (each starts and ends at the configured state of charge), so
they run in worker processes; at most a few days are held in memory at once.
"""

import datetime as dt
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import polars as pl

from gateclosure.analytics import indices
from gateclosure.analytics.collect import load_chunk, month_chunks
from gateclosure.analytics.config import IndicesConfig
from gateclosure.analytics.prepare import contract_calendar, halt_events, timed, zone_leg
from gateclosure.execution.estimators import daily_cost_stats, fallback_tables
from gateclosure.replay.day import DayInput, to_us, trade_arrays
from gateclosure.replay.state import decision_steps, market_state
from gateclosure.spec import MarketSpec
from gateclosure.store import (
    CONT_PRICES,
    DAY_AHEAD,
    ESIOS,
    INTRADAY_AUCTIONS,
    complete_delivery_dates,
    read_table,
)
from gateclosure.strategy.config import AssetConfig, BacktestConfig
from gateclosure.strategy.rolling import DayResult, Variant, run_variant
from gateclosure.timeutil import local_wall_time_to_utc

BENCHMARKS = ("B0", "B1", "B2", "B3", "B4_M2", "B4_M3", "B5")
HEADLINE = "B3"


def benchmarks(asset: AssetConfig, cfg: BacktestConfig) -> dict[str, Variant]:
    cap, step = cfg.fills.participation_cap, cfg.replay.step_minutes
    free = asset.model_copy(
        update={
            "fee_eur_mwh_per_side": 0.0,
            "operator_fees": (),
            "degradation_eur_per_mwh_discharged": 0.0,
        }
    )

    def cont(name: str, model: str) -> Variant:
        return Variant(name, "continuous", asset, model, cap, step)

    return {
        "B0": Variant("B0", "day_ahead", asset),
        "B1": Variant("B1", "auctions", asset),
        "B2": cont("B2", "M0"),
        "B3": cont("B3", "M1"),
        "B4_M2": cont("B4_M2", "M2"),
        "B4_M3": cont("B4_M3", "M3"),
        "B5": Variant("B5", "perfect_foresight", free),
    }


def select_benchmarks(bench: str) -> tuple[str, ...]:
    """'all', one id, or 'B4' for both B4 variants. B0 always runs: it is every base."""
    if bench == "all":
        return BENCHMARKS
    wanted = ("B4_M2", "B4_M3") if bench == "B4" else (bench,)
    unknown = [b for b in wanted if b not in BENCHMARKS]
    if unknown:
        raise ValueError(f"unknown benchmark {bench!r}; expected one of {BENCHMARKS}, B4 or all")
    return tuple(dict.fromkeys(("B0", *wanted)))


def sensitivity_variants(asset: AssetConfig, cfg: BacktestConfig) -> list[Variant]:
    """One-at-a-time changes around the defaults, for B0 (where it changes) and B3."""
    sens = cfg.sensitivities
    base = benchmarks(asset, cfg)["B3"]
    out: list[Variant] = []

    def with_asset(label: str, changed: AssetConfig) -> None:
        out.append(Variant(f"B0|{label}", "day_ahead", changed))
        out.append(
            Variant(
                f"B3|{label}",
                "continuous",
                changed,
                "M1",
                base.participation_cap,
                base.step_minutes,
            )
        )

    for cap in sens.participation_cap:
        if cap != base.participation_cap:
            out.append(
                Variant(
                    f"B3|participation_cap={cap:g}",
                    "continuous",
                    asset,
                    "M1",
                    cap,
                    base.step_minutes,
                )
            )
    for step in sens.step_minutes:
        if step != base.step_minutes:
            out.append(
                Variant(
                    f"B3|step_minutes={step}",
                    "continuous",
                    asset,
                    "M1",
                    base.participation_cap,
                    step,
                )
            )
    for hours in sens.duration_hours:
        if hours != asset.duration_hours:
            changed = asset.model_copy(update={"energy_mwh": asset.power_mw * hours})
            with_asset(f"duration_hours={hours:g}", changed)
    for fee in sens.fee_eur_mwh_per_side:
        if fee != asset.fee_eur_mwh_per_side:
            with_asset(
                f"fee_eur_mwh_per_side={fee:g}",
                asset.model_copy(update={"fee_eur_mwh_per_side": fee}),
            )
    for deg in sens.degradation_eur_per_mwh_discharged:
        if deg != asset.degradation_eur_per_mwh_discharged:
            changed = asset.model_copy(update={"degradation_eur_per_mwh_discharged": deg})
            with_asset(f"degradation_eur_per_mwh_discharged={deg:g}", changed)
    return out


# Day inputs ---------------------------------------------------------------------------------


def backtest_days(store_dir: Path, start: dt.date, cfg: BacktestConfig) -> list[dt.date]:
    excluded = set(cfg.exclude_days)
    return [d for d in complete_delivery_dates(store_dir, start=start) if d not in excluded]


def _zone_trades(store_dir: Path, days: list[dt.date], zone: str) -> pl.DataFrame:
    return timed(load_chunk(store_dir, days)).filter(zone_leg(zone))


def _floats(frame: pl.DataFrame, column: str) -> np.ndarray:
    return frame.get_column(column).cast(pl.Float64).fill_null(float("nan")).to_numpy()


LONG_PRICE = "imbalance_long_eur_mwh"
SHORT_PRICE = "imbalance_short_eur_mwh"


def published_imbalance_prices(
    store_dir: Path, spec: MarketSpec, cfg: BacktestConfig
) -> pl.DataFrame | None:
    """The zone's published imbalance prices (`ts_utc`, long, short), or None when the
    settlement uses the proxy: by configuration, or because the store has no such series."""
    long_name, short_name = spec.imbalance.esios_long, spec.imbalance.esios_short
    if cfg.settlement.imbalance_prices != "esios" or long_name is None or short_name is None:
        return None
    if not (store_dir / ESIOS).exists():
        return None
    table = read_table(store_dir, ESIOS).filter(pl.col("indicator").is_in([long_name, short_name]))
    if table.get_column("indicator").n_unique() < 2:
        return None
    return (
        table.pivot(on="indicator", index="ts_utc", values="value", aggregate_function="first")
        .rename({long_name: LONG_PRICE, short_name: SHORT_PRICE})
        .sort("ts_utc")
    )


def contract_imbalance_prices(
    contracts: pl.DataFrame, prices: pl.DataFrame, period_minutes: int
) -> pl.DataFrame:
    """Mean published price over each contract's settlement periods, by `delivery_start_utc`.

    A contract gets a price only if every settlement period inside it has one.
    """
    keys = contracts.select("delivery_start_utc", "delivery_end_utc").sort("delivery_start_utc")
    dtype = keys.schema["delivery_start_utc"]
    lo, hi = keys.get_column("delivery_start_utc").min(), keys.get_column("delivery_end_utc").max()
    periods = (
        prices.with_columns(pl.col("ts_utc").cast(dtype))
        .filter((pl.col("ts_utc") >= lo) & (pl.col("ts_utc") < hi))
        .sort("ts_utc")
        .join_asof(keys, left_on="ts_utc", right_on="delivery_start_utc", strategy="backward")
        .filter(pl.col("ts_utc") < pl.col("delivery_end_utc"))
    )
    needed = (
        pl.col("delivery_end_utc") - pl.col("delivery_start_utc")
    ).dt.total_minutes() // period_minutes
    per = periods.group_by("delivery_start_utc").agg(
        pl.col(LONG_PRICE).mean(),
        pl.col(SHORT_PRICE).mean(),
        priced=pl.col(LONG_PRICE).is_not_null() & pl.col(SHORT_PRICE).is_not_null(),
    )
    per = per.with_columns(pl.col("priced").list.sum().alias("n_priced")).drop("priced")
    out = keys.join(per, on="delivery_start_utc", how="left")
    complete = pl.col("n_priced").fill_null(0) >= needed
    return out.with_columns(
        pl.when(complete).then(pl.col(LONG_PRICE)).alias(LONG_PRICE),
        pl.when(complete).then(pl.col(SHORT_PRICE)).alias(SHORT_PRICE),
    ).select("delivery_start_utc", LONG_PRICE, SHORT_PRICE)


def day_input(
    day: dt.date,
    calendar: pl.DataFrame,
    zone_trades: pl.DataFrame,
    contract_ids: pl.DataFrame,
    ida: pl.DataFrame,
    stats: pl.DataFrame,
    spec: MarketSpec,
    cfg: BacktestConfig,
    imbalance: pl.DataFrame | None = None,
) -> DayInput:
    cal = calendar.filter(pl.col("delivery_date") == day).sort("delivery_start_utc")
    cal = cal.join(contract_ids, on="delivery_start_utc", how="left")
    starts = cal.get_column("delivery_start_utc")
    offsets, ts, price, energy = trade_arrays(
        zone_trades.filter(pl.col("delivery_date") == day), starts
    )
    ida_prices = {}
    for auction in sorted(ida.get_column("auction").unique().to_list()):
        prices = cal.select("delivery_start_utc").join(
            ida.filter(pl.col("auction") == auction).select("delivery_start_utc", "price_eur_mwh"),
            on="delivery_start_utc",
            how="left",
        )
        ida_prices[str(auction)] = _floats(prices, "price_eur_mwh")
    halts = halt_events(spec, (h.name for h in spec.auction_halts if h.halts_continuous), [day])
    opening = spec.opening()
    open_utc = local_wall_time_to_utc(
        day + dt.timedelta(days=opening.day_offset), opening.local_time, spec.tz
    )
    edges = cfg.costs.fallback_bucket_edges_minutes
    half, sigma = fallback_tables(
        stats, day, cfg.costs.fallback_lookback_days, len(edges), cfg.costs.fallback_statistic
    )
    minutes = (cal.get_column("delivery_end_utc") - starts).dt.total_minutes().unique().to_list()
    if len(minutes) != 1:
        raise ValueError(f"{day}: mixed product lengths {minutes}")
    long_price = short_price = None
    if imbalance is not None:
        per = contract_imbalance_prices(cal, imbalance, spec.imbalance.settlement_period_minutes)
        long_price, short_price = _floats(per, LONG_PRICE), _floats(per, SHORT_PRICE)
    return DayInput(
        day=day,
        period_hours=minutes[0] / 60.0,
        start_us=starts.dt.epoch("us").to_numpy().astype(np.int64),
        gct_us=cal.get_column("gate_closure_utc").dt.epoch("us").to_numpy().astype(np.int64),
        open_us=to_us(open_utc),
        halts_us=tuple(
            (to_us(r["halt_start_utc"]), to_us(r["halt_end_utc"]))
            for r in halts.iter_rows(named=True)
        ),
        da_price=_floats(cal, "da_price_eur_mwh"),
        id1_gct=_floats(cal, "id1_gct_eur_mwh"),
        id3_gct=_floats(cal, "id3_gct_eur_mwh"),
        ida_price=ida_prices,
        offsets=offsets,
        trade_ts_us=ts,
        trade_price=price,
        trade_energy=energy,
        fallback_half_spread=half,
        fallback_sigma=sigma,
        bucket_edges_minutes=edges,
        imbalance_long_price=long_price,
        imbalance_short_price=short_price,
    )


def day_inputs(
    store_dir: Path,
    spec: MarketSpec,
    cfg: BacktestConfig,
    id_cfg: IndicesConfig,
    days: Sequence[dt.date],
    *,
    log: Callable[[str], None] = lambda _: None,
    stats_out: list[pl.DataFrame] | None = None,
    skipped_out: list[dt.date] | None = None,
) -> Iterator[DayInput]:
    """Inputs for `days`, month by month. Cost fallbacks use only earlier delivery days.

    The per-day trade-pair statistics of `days` themselves are appended to `stats_out`; days
    without a complete day-ahead curve are skipped and appended to `skipped_out`.
    """
    zone = spec.zone
    edges = cfg.costs.fallback_bucket_edges_minutes
    pair_s = cfg.costs.fallback_pair_seconds
    calendar = contract_calendar(
        read_table(store_dir, CONT_PRICES), read_table(store_dir, DAY_AHEAD), days, spec
    )
    ida = read_table(store_dir, INTRADAY_AUCTIONS).filter(pl.col("zone") == zone)
    imbalance = published_imbalance_prices(store_dir, spec, cfg)
    if imbalance is None:
        log("backtest: residual imbalance at the proxy (no published imbalance prices)")
    lookback = dt.timedelta(days=cfg.costs.fallback_lookback_days)
    excluded = set(cfg.exclude_days)
    available = [
        d
        for d in complete_delivery_dates(store_dir, start=min(days) - lookback)
        if d not in excluded
    ]
    stats_parts: list[pl.DataFrame] = []
    seen: set[dt.date] = set()
    for chunk in month_chunks(days):
        log(f"backtest: {chunk[0]:%Y-%m} ({len(chunk)} days)")
        # Earlier days the chunk's fallback tables need and that no chunk has loaded yet.
        missing = [
            d
            for d in available
            if chunk[0] - lookback <= d < chunk[-1] and d not in seen and d not in chunk
        ]
        for part in month_chunks(missing):
            stats_parts.append(daily_cost_stats(_zone_trades(store_dir, part, zone), edges, pair_s))
        zone_trades = _zone_trades(store_dir, chunk, zone)
        stats_parts.append(daily_cost_stats(zone_trades, edges, pair_s))
        if stats_out is not None:
            stats_out.append(stats_parts[-1].filter(pl.col("delivery_date").is_in(chunk)))
        seen.update(missing, chunk)
        stats = pl.concat(stats_parts)
        ids = indices.contract_indices(zone_trades, id_cfg).select(
            "delivery_start_utc", "id1_gct_eur_mwh", "id3_gct_eur_mwh"
        )
        for day in chunk:
            item = day_input(day, calendar, zone_trades, ids, ida, stats, spec, cfg, imbalance)
            if not np.isfinite(item.da_price).all():
                # Every benchmark starts from the day-ahead schedule; without a full
                # day-ahead curve the day cannot be scored.
                log(f"backtest: {day} skipped, incomplete day-ahead prices")
                if skipped_out is not None:
                    skipped_out.append(day)
                continue
            yield item


# Running ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DayTask:
    day: DayInput
    variants: tuple[Variant, ...]
    cfg: BacktestConfig


def run_day(task: DayTask) -> list[DayResult]:
    day, cfg = task.day, task.cfg
    states = {}
    out = []
    for variant in task.variants:
        state = None
        if variant.kind == "continuous":
            step = variant.step_minutes
            if step not in states:
                states[step] = market_state(
                    day,
                    decision_steps(day, step),
                    step_minutes=step,
                    vwap_window_minutes=cfg.mark.vwap_window_minutes,
                    roll_window_minutes=cfg.costs.roll_window_minutes,
                    roll_min_pairs=cfg.costs.roll_min_pairs,
                    sigma_min_changes=cfg.costs.sigma_min_changes,
                )
            state = states[step]
        out.append(run_variant(day, variant, cfg, state))
    return out


def run_days(
    inputs: Iterator[DayInput],
    variants: Sequence[Variant],
    cfg: BacktestConfig,
    *,
    workers: int,
    on_day: Callable[[DayInput], None] = lambda _: None,
) -> list[DayResult]:
    """Run every variant on every day; `workers` <= 1 runs in this process."""
    results: list[DayResult] = []
    if workers <= 1:
        for day in inputs:
            on_day(day)
            results.extend(run_day(DayTask(day, tuple(variants), cfg)))
        return sorted(results, key=lambda r: (r.day, r.variant))
    limit = 2 * workers
    with ProcessPoolExecutor(max_workers=workers) as pool:
        pending: set[Future[list[DayResult]]] = set()
        for day in inputs:
            on_day(day)
            pending.add(pool.submit(run_day, DayTask(day, tuple(variants), cfg)))
            if len(pending) >= limit:
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    results.extend(future.result())
        for future in pending:
            results.extend(future.result())
    return sorted(results, key=lambda r: (r.day, r.variant))
