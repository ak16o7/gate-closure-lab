"""Phase 3 entry point: choose the days and variants, run them, summarise."""

import datetime as dt
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import polars as pl

from gateclosure.analytics.config import IndicesConfig
from gateclosure.replay.day import DayInput
from gateclosure.replay.state import MarketState, decision_steps, market_state
from gateclosure.spec import MarketSpec
from gateclosure.stats.bootstrap import BootstrapConfig
from gateclosure.store import AUCTION_FILES, read_table
from gateclosure.strategy.config import AssetConfig, BacktestConfig
from gateclosure.strategy.rolling import DayResult, run_variant
from gateclosure.strategy.runner import (
    backtest_days,
    benchmarks,
    day_inputs,
    published_imbalance_prices,
    run_days,
    sensitivity_variants,
)
from gateclosure.strategy.summary import BacktestSummary, summarize


@dataclass(frozen=True)
class BacktestRun:
    days: list[dt.date]
    skipped: list[dt.date]
    excluded: list[dt.date]
    benchmarks: tuple[str, ...]
    results: list[DayResult]
    summary: BacktestSummary
    divergence: dict[dt.date, float]  # mean |ID3_gct - DA| per day, EUR/MWh
    # Auction-days without a price, by cause: 'no result' (OMIE's file holds only
    # 'MARGINALPIBC;' and '*'), 'file missing' (HTTP 404) or 'no zone prices'.
    auctions_without_prices: dict[str, list[str]]  # e.g. {'file missing': ['2026-03-17 IDA1']}


def auction_gaps(store_dir: Path, gaps: Sequence[str]) -> dict[str, list[str]]:
    """Group '<date> <auction>' entries by why the auction has no price for the zone."""
    out: dict[str, list[str]] = {"no result": [], "file missing": [], "no zone prices": []}
    if not gaps:
        return out
    files = read_table(store_dir, AUCTION_FILES).select("file_date", "auction", "empty")
    empty = {(str(d), a): e for d, a, e in files.iter_rows()}
    for item in sorted(gaps):
        day, auction = item.split(" ")
        flag = empty.get((day, auction))
        cause = "file missing" if flag is None else "no result" if flag else "no zone prices"
        out[cause].append(item)
    return out


def divergence(day: DayInput) -> float:
    """Mean |ID3_gct - day-ahead| over the day's contracts with an ID3_gct price."""
    gap = np.abs(day.id3_gct - day.da_price)
    return float(np.nanmean(gap)) if np.isfinite(gap).any() else float("nan")


def run_backtest(
    store_dir: Path,
    start: dt.date,
    spec: MarketSpec,
    cfg: BacktestConfig,
    asset: AssetConfig,
    id_cfg: IndicesConfig,
    boot: BootstrapConfig,
    *,
    chosen: Sequence[str],
    sensitivities: bool,
    workers: int,
    log: Callable[[str], None] = lambda _: None,
) -> BacktestRun:
    days = backtest_days(store_dir, start, cfg)
    if not days:
        raise ValueError(f"no complete delivery days from {start} in {store_dir}")
    table = benchmarks(asset, cfg)
    variants = [table[name] for name in chosen]
    expected = None
    if sensitivities:
        variants += sensitivity_variants(asset, cfg)
        expected = cfg.sensitivities.expected_imbalance
        if expected is not None and published_imbalance_prices(store_dir, spec, cfg) is None:
            # Without published prices there is nothing to estimate the premiums from.
            log("backtest: B3_EXP left out, the store has no published imbalance prices")
            variants = [v for v in variants if v.imbalance == "penalty"]
            expected = None
    stats: list[pl.DataFrame] = []
    skipped: list[dt.date] = []
    spread: dict[dt.date, float] = {}
    no_auction: list[str] = []

    def seen(day: DayInput) -> None:
        spread[day.day] = divergence(day)
        no_auction.extend(
            f"{day.day} {name}"
            for name, prices in sorted(day.ida_price.items())
            if not np.isfinite(prices).any()
        )

    inputs = day_inputs(
        store_dir,
        spec,
        cfg,
        id_cfg,
        days,
        log=log,
        stats_out=stats,
        skipped_out=skipped,
        expected=expected,
    )
    results = run_days(inputs, variants, cfg, workers=workers, on_day=seen)
    if not results:
        raise ValueError("no delivery day could be scored")
    summary = summarize(results, pl.concat(stats), cfg, asset, boot)
    return BacktestRun(
        days=sorted({r.day for r in results}),
        skipped=sorted(skipped),
        excluded=sorted(cfg.exclude_days),
        benchmarks=tuple(chosen),
        results=results,
        summary=summary,
        divergence=spread,
        auctions_without_prices=auction_gaps(store_dir, no_auction),
    )


@dataclass(frozen=True)
class ReplayDay:
    day: DayInput
    state: MarketState
    b0: DayResult
    b3: DayResult


def most_divergent_day(spread: dict[dt.date, float]) -> dt.date:
    finite = {d: v for d, v in spread.items() if np.isfinite(v)}
    return max(finite, key=lambda d: (finite[d], d))


def replay_day(
    store_dir: Path,
    spec: MarketSpec,
    cfg: BacktestConfig,
    asset: AssetConfig,
    id_cfg: IndicesConfig,
    day: dt.date,
) -> ReplayDay:
    """B0 and B3 on one day with every order and fill kept, for the replay page."""
    item = next(iter(day_inputs(store_dir, spec, cfg, id_cfg, [day])))
    table = benchmarks(asset, cfg)
    step = table["B3"].step_minutes
    state = market_state(
        item,
        decision_steps(item, step),
        step_minutes=step,
        vwap_window_minutes=cfg.mark.vwap_window_minutes,
        roll_window_minutes=cfg.costs.roll_window_minutes,
        roll_min_pairs=cfg.costs.roll_min_pairs,
        sigma_min_changes=cfg.costs.sigma_min_changes,
    )
    return ReplayDay(
        day=item,
        state=state,
        b0=run_variant(item, table["B0"], cfg, keep_records=True),
        b3=run_variant(item, table["B3"], cfg, state, keep_records=True),
    )
