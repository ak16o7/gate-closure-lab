"""Run the per-chunk flow computation over a window of delivery days, month by month."""

import datetime as dt
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from gateclosure.analytics.collect import month_chunks
from gateclosure.analytics.config import IndicesConfig
from gateclosure.flow.config import FlowConfig
from gateclosure.flow.daily import TRADE_COLUMNS, ChunkFlow, chunk_flow
from gateclosure.store import scan_trades


@dataclass(frozen=True)
class FlowData:
    cube: pl.DataFrame
    agents: pl.DataFrame  # per agent, summed over the window: disclosure control only
    pairs: pl.DataFrame
    path: pl.DataFrame
    self_trades: pl.DataFrame
    coverage: pl.DataFrame


def load_trades(store_dir: Path, days: Sequence[dt.date]) -> pl.DataFrame:
    return (
        scan_trades(store_dir, start=days[0], end=days[-1])
        .filter(pl.col("delivery_date").is_in(list(days)))
        .select(TRADE_COLUMNS)
        .collect()
    )


def _run_chunk(
    store_dir: Path,
    days: list[dt.date],
    archetype_of: pl.DataFrame,
    cfg: FlowConfig,
    indices: IndicesConfig,
    tz_key: str,
) -> ChunkFlow:
    return chunk_flow(load_trades(store_dir, days), archetype_of, cfg, indices, ZoneInfo(tz_key))


def collect_flow(
    store_dir: Path,
    days: Sequence[dt.date],
    archetype_of: pl.DataFrame,
    cfg: FlowConfig,
    indices: IndicesConfig,
    tz: ZoneInfo,
    *,
    workers: int = 1,
    log: Callable[[str], None] = lambda _: None,
) -> FlowData:
    chunks = month_chunks(days)
    results: list[ChunkFlow] = []
    if workers <= 1:
        for chunk in chunks:
            log(f"flow: {chunk[0]:%Y-%m} ({len(chunk)} days)")
            results.append(_run_chunk(store_dir, chunk, archetype_of, cfg, indices, tz.key))
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures: list[tuple[list[dt.date], Future[ChunkFlow]]] = [
                (
                    chunk,
                    pool.submit(_run_chunk, store_dir, chunk, archetype_of, cfg, indices, tz.key),
                )
                for chunk in chunks
            ]
            for chunk, future in futures:
                results.append(future.result())
                log(f"flow: {chunk[0]:%Y-%m} ({len(chunk)} days)")

    def stack(name: str) -> pl.DataFrame:
        frames: list[pl.DataFrame] = [getattr(r, name) for r in results]
        return pl.concat(frames, how="vertical_relaxed")

    agents = (
        stack("agents")
        .group_by("archetype", "agent", "side", "bucket", "hour")
        .agg(pl.col("energy_mwh").sum())
    )
    return FlowData(
        cube=stack("cube"),
        agents=agents,
        pairs=stack("pairs"),
        path=stack("path"),
        self_trades=stack("self_trades"),
        coverage=stack("coverage"),
    )
