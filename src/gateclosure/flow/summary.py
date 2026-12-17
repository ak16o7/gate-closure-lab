"""Phase 4 statistics: archetype profiles, markouts and liquidity provision, with intervals.

Every interval is a block bootstrap over the window's delivery days (SPEC 6). Archetypes
that fail the disclosure rule are merged first. Table cells that fail it are left empty.
"""

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import polars as pl

from gateclosure.analytics.concentration import bucket_labels
from gateclosure.analytics.summary import DayWindow, Statistic
from gateclosure.flow.collect import FlowData
from gateclosure.flow.config import FOREIGN, FlowConfig
from gateclosure.flow.disclosure import (
    allowed_cells,
    blank_cells,
    complementary_cells,
    dominance,
    keep_allowed,
    merge_archetypes,
    relabel,
)
from gateclosure.report.results import Metric
from gateclosure.stats.bootstrap import (
    BootstrapConfig,
    FloatArray,
    UndefinedStatisticError,
    mean_of_days,
    ratio_of_sums,
)

PREFIX = "flow."
EUR_MWH = "EUR/MWh"


@dataclass(frozen=True)
class FlowSummary:
    metrics: dict[str, Metric]
    tables: dict[str, pl.DataFrame]
    archetypes: list[str]  # published, in display order
    merged: dict[str, str]  # configured archetype -> archetype it was published under
    agents: dict[str, int]  # published archetype -> number of agents (foreign: 0)
    suppressed_cells: int


def last_hour_buckets(cfg: FlowConfig) -> list[str]:
    edges = cfg.markouts.bucket_edges_minutes
    labels = bucket_labels(edges)
    return [
        label
        for label, hi in zip(labels, edges[1:], strict=False)
        if hi <= cfg.liquidity.last_hour_minutes
    ]


class _Builder:
    def __init__(self, days: Sequence[dt.date], boot: BootstrapConfig) -> None:
        self.win = DayWindow(days, boot)
        self.metrics: dict[str, Metric] = {}

    def sum(self, frame: pl.DataFrame, column: str) -> FloatArray:
        return self.win.sums(frame, column)[0]

    def put(self, key: str, statistic: Statistic, unit: str, note: str) -> bool:
        try:
            self.metrics[PREFIX + key] = self.win.metric(statistic, unit=unit, note=note)
        except UndefinedStatisticError:
            return False
        return True

    def plain(self, key: str, value: float, unit: str, note: str) -> None:
        self.metrics[PREFIX + key] = Metric(
            value=value,
            unit=unit,
            n=self.win.n,
            n_counts="delivery days",
            window=self.win.window,
            note=note,
        )

    def band(self, statistic: Statistic) -> tuple[float | None, float | None, float | None]:
        return self.win.interval(statistic)


def _relabelled(data: FlowData, mapping: dict[str, str]) -> FlowData:
    def regroup(frame: pl.DataFrame, keys: Sequence[str]) -> pl.DataFrame:
        values = [c for c in frame.columns if c not in keys]
        return relabel(frame, mapping).group_by(*keys).agg(pl.col(v).sum() for v in values)

    return FlowData(
        cube=regroup(data.cube, ["delivery_date", "archetype", "side", "bucket", "hour", "xb"]),
        agents=regroup(data.agents, ["archetype", "agent", "side", "bucket", "hour"]),
        pairs=regroup(data.pairs, ["delivery_date", "archetype"]),
        path=regroup(data.path, ["delivery_date", "archetype", "bin"]),
        self_trades=regroup(data.self_trades, ["delivery_date", "archetype"]),
        coverage=data.coverage,
    )


@dataclass(frozen=True)
class _Shown:
    """Which of an archetype's partial figures pass disclosure control."""

    sides: set[int]
    last_hour: bool
    late: bool


def _archetype_metrics(
    b: _Builder, d: FlowData, cfg: FlowConfig, a: str, label: str, shown: _Shown
) -> None:
    cube = d.cube.filter(pl.col("archetype") == a)
    energy = b.sum(cube, "energy_mwh")
    total = b.sum(d.cube, "energy_mwh")
    last = pl.col("bucket").is_in(last_hour_buckets(cfg))
    lo, hi = cfg.liquidity.solar_hours
    solar_hours = pl.col("hour").is_between(lo, hi)
    buy = pl.col("side") == 1
    b.put(
        f"{a}.share_of_volume",
        ratio_of_sums(energy, total),
        "share",
        f"{label}: share of all traded leg volume (each trade counts its buy and its sell leg).",
    )
    if shown.last_hour:
        b.put(
            f"{a}.share_of_last_hour_volume",
            ratio_of_sums(
                b.sum(cube.filter(last), "energy_mwh"), b.sum(d.cube.filter(last), "energy_mwh")
            ),
            "share",
            f"{label}: share of leg volume traded in the last "
            f"{cfg.liquidity.last_hour_minutes} min before gate closure.",
        )
        b.put(
            f"{a}.own_last_hour_share",
            ratio_of_sums(b.sum(cube.filter(last), "energy_mwh"), energy),
            "share",
            f"{label}: share of its own volume traded in the last "
            f"{cfg.liquidity.last_hour_minutes} min before gate closure.",
        )
    b.put(
        f"{a}.buy_share",
        ratio_of_sums(b.sum(cube.filter(buy), "energy_mwh"), energy),
        "share",
        f"{label}: bought volume / traded volume.",
    )
    b.put(
        f"{a}.legs_per_day",
        mean_of_days(b.sum(cube, "legs")),
        "legs/day",
        f"{label}: trade legs per delivery day.",
    )
    b.put(
        f"{a}.mean_leg_mwh",
        ratio_of_sums(energy, b.sum(cube, "legs")),
        "MWh",
        f"{label}: mean energy per trade leg.",
    )
    b.put(
        f"{a}.solar_hours_share",
        ratio_of_sums(b.sum(cube.filter(solar_hours), "energy_mwh"), energy),
        "share",
        f"{label}: share of volume for delivery in local hours {lo}-{hi}.",
    )
    b.put(
        f"{a}.cross_border_share",
        ratio_of_sums(b.sum(cube.filter(pl.col("xb")), "energy_mwh"), energy),
        "share",
        f"{label}: share of volume traded with a counterparty outside MIBEL.",
    )
    net = cube.with_columns((pl.col("energy_mwh") * pl.col("side")).alias("net_mwh"))
    b.put(
        f"{a}.net_mwh_per_day_solar_hours",
        mean_of_days(b.sum(net.filter(solar_hours), "net_mwh")),
        "MWh/day",
        f"{label}: net bought energy (buy - sell) per day for delivery in local hours {lo}-{hi}.",
    )
    selfs = b.sum(d.self_trades.filter(pl.col("archetype") == a), "self_energy_mwh")
    base = energy + selfs if cfg.exclude_self_trades else energy
    b.put(
        f"{a}.self_trade_share",
        ratio_of_sums(selfs, base),
        "share",
        f"{label}: share of its volume in trades with the same agent on both sides.",
    )
    if a != FOREIGN:
        pairs = d.pairs.filter(pl.col("archetype") == a)
        b.put(
            f"{a}.two_sided_share",
            ratio_of_sums(b.sum(pairs, "two_sided_pairs"), b.sum(pairs, "pairs")),
            "share",
            f"{label}: share of unit-contract pairs traded in both directions.",
        )
        b.put(
            f"{a}.turnover",
            ratio_of_sums(b.sum(pairs, "gross_mwh"), b.sum(pairs, "abs_net_mwh")),
            "ratio",
            f"{label}: traded volume / |net position|, summed over unit-contract pairs.",
        )
    for h in cfg.markouts.horizons_minutes:
        defined = b.sum(cube, f"defined_energy_mwh_{h}")
        b.put(
            f"{a}.markout_h{h}_eur_mwh",
            ratio_of_sums(b.sum(cube, f"markout_energy_eur_{h}"), defined),
            EUR_MWH,
            f"{label}: volume-weighted markout {h} min after the trade, both sides "
            "(positive: the price moved in the leg's favour).",
        )
        b.put(
            f"{a}.markout_defined_share_h{h}",
            ratio_of_sums(defined, energy),
            "share",
            f"{label}: share of volume with a defined {h}-min markout (t + {h} min at or "
            "before gate closure and a trade in the reference window).",
        )
    h = cfg.markouts.headline_horizon_minutes
    late = b.sum(cube, f"late_defined_energy_mwh_{h}")
    if shown.late and late.sum() > 0:
        b.put(
            f"{a}.late_share_h{h}",
            ratio_of_sums(late, energy),
            "share",
            f"{label}: share of volume less than {h} min before gate closure, where the "
            "SPEC compares the price with ID1_gct instead of a later price.",
        )
        b.put(
            f"{a}.markout_vs_id1_h{h}_eur_mwh",
            ratio_of_sums(b.sum(cube, f"late_markout_energy_eur_{h}"), late),
            EUR_MWH,
            f"{label}: side x (ID1_gct - price) for that volume. ID1_gct averages the last "
            "hour, which can include the trade itself, so this is not a later move and is "
            "kept apart from the markout.",
        )
    for side, name in ((1, "buy"), (-1, "sell")):
        if side not in shown.sides:
            continue
        part = cube.filter(pl.col("side") == side)
        b.put(
            f"{a}.{name}_markout_h{h}_eur_mwh",
            ratio_of_sums(
                b.sum(part, f"markout_energy_eur_{h}"), b.sum(part, f"defined_energy_mwh_{h}")
            ),
            EUR_MWH,
            f"{label}: volume-weighted {h}-min markout of its {name} legs.",
        )


def _markout_table(b: _Builder, d: FlowData, cfg: FlowConfig, published: list[str]) -> pl.DataFrame:
    rows: list[dict[str, object]] = []
    for a in published:
        cube = d.cube.filter(pl.col("archetype") == a)
        for bucket in bucket_labels(cfg.markouts.bucket_edges_minutes):
            cell = cube.filter(pl.col("bucket") == bucket)
            energy = b.sum(cell, "energy_mwh")
            for h in cfg.markouts.horizons_minutes:
                defined = b.sum(cell, f"defined_energy_mwh_{h}")
                value, low, high = b.band(
                    ratio_of_sums(b.sum(cell, f"markout_energy_eur_{h}"), defined)
                )
                rows.append(
                    {
                        "archetype": a,
                        "bucket": bucket,
                        "horizon_minutes": h,
                        "markout_eur_mwh": value,
                        "low": low,
                        "high": high,
                        "defined_share": float(defined.sum() / energy.sum())
                        if energy.sum() > 0
                        else None,
                        "energy_mwh": float(energy.sum()),
                    }
                )
    return pl.DataFrame(rows, schema_overrides={"defined_share": pl.Float64})


def _protect(
    raw: pl.DataFrame,
    kept: pl.DataFrame,
    keys: tuple[str, str],
    value: str,
    values: list[str],
    constraints: Sequence[Sequence[tuple[object, ...]]],
) -> tuple[pl.DataFrame, int]:
    """Blank the further cells needed so that no blanked cell follows from `constraints`.
    Returns the table and the number of cells added."""
    cells = raw.select(*keys, value).unique(subset=list(keys), keep="first", maintain_order=True)
    after = kept.select(*keys, pl.col(value).alias("_kept")).unique(
        subset=list(keys), keep="first", maintain_order=True
    )
    joined = cells.join(after, on=list(keys), how="left", maintain_order="left")
    known: dict[tuple[object, ...], float | None] = {(r[0], r[1]): r[2] for r in joined.iter_rows()}
    blank: set[tuple[object, ...]] = {
        (r[0], r[1]) for r in joined.iter_rows() if r[2] is not None and r[3] is None
    }
    if not blank:
        return kept, 0
    extra = complementary_cells(known, blank, constraints) - blank
    return blank_cells(kept, keys, values, extra), len(extra)


def _net_by_hour(b: _Builder, d: FlowData, published: list[str]) -> pl.DataFrame:
    net = d.cube.with_columns((pl.col("energy_mwh") * pl.col("side")).alias("net_mwh"))
    rows: list[dict[str, object]] = []
    for a in published:
        part = net.filter(pl.col("archetype") == a)
        for hour in range(24):
            value, low, high = b.band(
                mean_of_days(b.sum(part.filter(pl.col("hour") == hour), "net_mwh"))
            )
            rows.append(
                {"archetype": a, "hour": hour, "net_mwh_per_day": value, "low": low, "high": high}
            )
    return pl.DataFrame(rows)


def _path(b: _Builder, d: FlowData, cfg: FlowConfig, archetype: str) -> pl.DataFrame:
    liq = cfg.liquidity
    part = d.path.filter(pl.col("archetype") == archetype)
    cumulative = np.cumsum(b.win.matrix(part, "net_mwh", "bin", liq.path_bins), axis=1)
    rows = []
    for k in range(liq.path_bins):
        value, low, high = b.band(mean_of_days(cumulative[:, k]))
        rows.append(
            {
                "hours_from_midnight": liq.path_start_hours + (k + 1) * liq.path_bin_minutes / 60,
                "cumulative_net_mwh": value,
                "low": low,
                "high": high,
            }
        )
    return pl.DataFrame(rows)


def _coverage(d: FlowData) -> pl.DataFrame:
    return (
        d.coverage.with_columns(pl.col("delivery_date").dt.truncate("1mo").alias("month"))
        .group_by("month")
        .agg(
            pl.len().alias("days"),
            (pl.col("registered_energy_mwh").sum() / pl.col("identified_energy_mwh").sum()).alias(
                "registered_share"
            ),
            (pl.col("unmapped_energy_mwh").sum() / pl.col("identified_energy_mwh").sum()).alias(
                "unmapped_share"
            ),
        )
        .sort("month")
    )


def summarize_flow(
    raw: FlowData, days: Sequence[dt.date], cfg: FlowConfig, boot: BootstrapConfig
) -> FlowSummary:
    present = set(raw.cube.get_column("archetype").unique().to_list())
    configured = [a for a in cfg.order() if a in present]
    mapping = merge_archetypes(raw.agents, cfg.disclosure, [a for a in configured if a != FOREIGN])
    mapping[FOREIGN] = FOREIGN
    d = _relabelled(raw, mapping)
    shown = set(d.cube.get_column("archetype").unique().to_list())
    published = [a for a in cfg.order() if a in shown]
    labels = cfg.labels()
    b = _Builder(days, boot)
    rule = cfg.disclosure

    agent_counts = {
        str(r["archetype"]): int(r["agents"])
        for r in dominance(d.agents, ["archetype"]).iter_rows(named=True)
    }
    raw_markouts = _markout_table(b, d, cfg, published)
    markout_values = ["markout_eur_mwh", "low", "high", "defined_share", "energy_mwh"]
    markouts, s1 = keep_allowed(
        raw_markouts,
        allowed_cells(d.agents, ["archetype", "bucket"], rule),
        ["archetype", "bucket"],
        markout_values,
    )
    # Each archetype's buckets add up to its published totals, and each bucket's archetypes
    # to the market's volume by minutes to gate closure.
    buckets = bucket_labels(cfg.markouts.bucket_edges_minutes)
    markouts, s1b = _protect(
        raw_markouts,
        markouts,
        ("archetype", "bucket"),
        "energy_mwh",
        markout_values,
        [[(a, k) for k in buckets] for a in published]
        + [[(a, k) for a in published] for k in buckets],
    )
    # A figure over part of an archetype's buckets (the last hour, or the trades too late for
    # a markout) is published only if every cell it adds up is. Each published cell passes
    # the rule, so their union does, and its total follows from the table anyway.
    withheld = {
        (str(r[0]), str(r[1]))
        for r in markouts.filter(pl.col("energy_mwh").is_null())
        .select("archetype", "bucket")
        .iter_rows()
    }
    late_buckets = [
        label
        for label, hi in zip(buckets, cfg.markouts.bucket_edges_minutes[1:], strict=False)
        if hi <= cfg.markouts.headline_horizon_minutes
    ]
    sides = allowed_cells(d.agents, ["archetype", "side"], rule)
    for a in published:
        allowed_sides = (
            {1, -1}
            if a == FOREIGN
            else set(sides.filter(pl.col("archetype") == a).get_column("side").to_list())
        )
        partial = _Shown(
            sides=allowed_sides,
            last_hour=not any((a, k) in withheld for k in last_hour_buckets(cfg)),
            late=not any((a, k) in withheld for k in late_buckets),
        )
        _archetype_metrics(b, d, cfg, a, labels[a], partial)

    cov = d.coverage.select(pl.exclude("delivery_date")).sum().row(0, named=True)
    identified = float(cov["identified_energy_mwh"])
    b.plain(
        "register.registered_share",
        float(cov["registered_energy_mwh"]) / identified,
        "share",
        "Share of identified leg volume (legs with an Iberian agent) whose unit is in OMIE's "
        "register snapshot.",
    )
    b.plain(
        "register.unmapped_share",
        float(cov["unmapped_energy_mwh"]) / identified,
        "share",
        "Share of identified leg volume whose register technology is in no configured "
        "archetype list (counted as the fallback archetype).",
    )
    b.plain(
        "archetypes_published",
        float(len(published)),
        "count",
        "Archetypes published after disclosure control.",
    )

    raw_net = _net_by_hour(b, d, published)
    by_hour, s2 = keep_allowed(
        raw_net,
        allowed_cells(d.agents, ["archetype", "hour"], rule).with_columns(
            pl.col("hour").cast(pl.Int64)
        ),
        ["archetype", "hour"],
        ["net_mwh_per_day", "low", "high"],
    )
    # Every hour's net positions sum to zero across archetypes. Each archetype's net over the
    # solar hours is a published metric, and its net over the whole day follows from the solar
    # path's last point or from its volume and buy share.
    lo, hi = cfg.liquidity.solar_hours
    by_hour, s2b = _protect(
        raw_net,
        by_hour,
        ("archetype", "hour"),
        "net_mwh_per_day",
        ["net_mwh_per_day", "low", "high"],
        [[(a, h) for a in published] for h in range(24)]
        + [[(a, h) for h in range(lo, hi + 1)] for a in published]
        + [[(a, h) for h in range(24)] for a in published],
    )
    solar = mapping.get(cfg.solar_archetype, cfg.solar_archetype)
    tables = {
        "markouts_by_bucket": markouts,
        "net_by_hour": by_hour,
        "solar_path": _path(b, d, cfg, solar) if solar in published else pl.DataFrame(),
        "coverage_by_month": _coverage(d),
    }
    return FlowSummary(
        metrics=b.metrics,
        tables=tables,
        archetypes=published,
        merged={a: t for a, t in mapping.items() if a != t},
        agents={a: agent_counts.get(a, 0) for a in published},
        suppressed_cells=s1 + s1b + s2 + s2b,
    )
