"""Phase 2 entry point: window selection, aggregation and statistics."""

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from gateclosure.analytics.collect import Aggregates, collect_aggregates
from gateclosure.analytics.config import AnalyticsConfig
from gateclosure.analytics.summary import Summary, summarize
from gateclosure.spec import MarketSpec
from gateclosure.stats.bootstrap import BootstrapConfig
from gateclosure.store import complete_delivery_dates


@dataclass(frozen=True)
class AnalyticsRun:
    days: list[dt.date]
    excluded: list[dt.date]
    aggregates: Aggregates
    summary: Summary


def analytics_days(store_dir: Path, start: dt.date, config: AnalyticsConfig) -> list[dt.date]:
    """Complete delivery days from `start`, minus the configured exclusions."""
    excluded = set(config.exclude_days)
    return [d for d in complete_delivery_dates(store_dir, start=start) if d not in excluded]


def run_analytics(
    store_dir: Path,
    start: dt.date,
    spec: MarketSpec,
    config: AnalyticsConfig,
    boot: BootstrapConfig,
    *,
    log: Callable[[str], None] = lambda _: None,
) -> AnalyticsRun:
    days = analytics_days(store_dir, start, config)
    if not days:
        raise ValueError(f"no complete delivery days from {start} in {store_dir}")
    aggregates = collect_aggregates(store_dir, spec, config, days, log=log)
    return AnalyticsRun(
        days=days,
        excluded=sorted(config.exclude_days),
        aggregates=aggregates,
        summary=summarize(aggregates, config, boot),
    )
