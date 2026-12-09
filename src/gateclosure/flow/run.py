"""Phase 4 entry point: register -> archetypes -> per-day flow -> summary."""

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from gateclosure.analytics.config import IndicesConfig
from gateclosure.flow.collect import collect_flow
from gateclosure.flow.config import FlowConfig
from gateclosure.flow.daily import archetype_table
from gateclosure.flow.register import UnitRegister, load_register
from gateclosure.flow.report import RegisterInfo
from gateclosure.flow.summary import FlowSummary, summarize_flow
from gateclosure.spec import MarketSpec
from gateclosure.stats.bootstrap import BootstrapConfig
from gateclosure.store import complete_delivery_dates


@dataclass(frozen=True)
class FlowRun:
    days: list[dt.date]
    register: RegisterInfo
    summary: FlowSummary


def flow_days(store_dir: Path, start: dt.date, cfg: FlowConfig) -> list[dt.date]:
    excluded = set(cfg.exclude_days)
    return [d for d in complete_delivery_dates(store_dir, start=start) if d not in excluded]


def run_flow(
    store_dir: Path,
    raw_dir: Path,
    start: dt.date,
    spec: MarketSpec,
    cfg: FlowConfig,
    indices: IndicesConfig,
    boot: BootstrapConfig,
    *,
    workers: int = 1,
    register: UnitRegister | None = None,
    log: Callable[[str], None] = lambda _: None,
) -> FlowRun:
    days = flow_days(store_dir, start, cfg)
    if not days:
        raise ValueError(f"no complete delivery days from {start} in {store_dir}")
    reg = register or load_register(raw_dir, cfg.register_dataset)
    data = collect_flow(
        store_dir,
        days,
        archetype_table(reg.units, cfg),
        cfg,
        indices,
        ZoneInfo(spec.timezone),
        workers=workers,
        log=log,
    )
    return FlowRun(
        days=days,
        register=RegisterInfo(
            issued_on=reg.issued_on, fetched_on=reg.fetched_on, units=reg.units.height
        ),
        summary=summarize_flow(data, days, cfg, boot),
    )
