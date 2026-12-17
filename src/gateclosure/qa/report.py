"""Collect every QA check over the store and render reports/qa.md.

Only aggregates leave this module: no agent or unit code is written to any report.
"""

import datetime as dt
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import polars as pl

from gateclosure.analytics.market_facts import (
    active_agents_in_window,
    daily_aggregates,
    market_fact_metrics,
    size_histogram,
)
from gateclosure.ingest.esios import EsiosSpec
from gateclosure.qa import checks
from gateclosure.qa.esios import esios_coverage
from gateclosure.qa.published import QaReferences, zone_volumes
from gateclosure.qa.unit import UnitEvidence, unit_evidence
from gateclosure.report.citations import (
    ACER_GCT_URL,
    EIC_URL,
    EPEX_ORDERS_SPEC_URL,
    EPEX_SPEC_URL,
    GERMAN_SOURCES_READ_ON,
    NEMO_IDA_PACKAGE_URL,
    ORDER_2025_URL,
    ORDER_2026_URL,
    REBAP_URL,
)
from gateclosure.report.markdown import date_list, fmt, frame_table, pct, table
from gateclosure.report.results import Metric, Window
from gateclosure.spec import MarketSpec
from gateclosure.stats.bootstrap import BootstrapConfig, resampling_text
from gateclosure.store import (
    AUCTION_FILES,
    CONT_PRICES,
    DAY_AHEAD,
    ESIOS,
    INTRADAY_AUCTIONS,
    PIBCIC_TOT,
    complete_delivery_dates,
    load_sessions_index,
    read_table,
    scan_trades,
)


@dataclass
class QaResult:
    markdown: str
    daily: pl.DataFrame
    metrics: dict[str, Metric]


def _count_metric(
    value: float, unit: str, n: int, n_counts: str, window: Window, note: str = ""
) -> Metric:
    return Metric(value=value, unit=unit, n=n, n_counts=n_counts, window=window, note=note)


def run_qa(
    store_dir: Path,
    specs: dict[str, MarketSpec],
    *,
    start: dt.date,
    bootstrap_config: BootstrapConfig,
    generated_on: dt.date,
    references: QaReferences | None = None,
    esios_spec: EsiosSpec | None = None,
) -> QaResult:
    es = specs["ES"]
    tz = es.tz
    index = load_sessions_index(store_dir)
    days = complete_delivery_dates(store_dir, start=start)
    trades = scan_trades(store_dir, start=start).filter(pl.col("delivery_date").is_in(days))
    window = Window(start=days[0], end=days[-1])
    months = sorted({d.replace(day=1) for d in days})

    coverage = checks.coverage(index, days, start)
    session_gaps = checks.missing_session_context(
        scan_trades(store_dir, start=start), coverage["missing_sessions"], tz
    )
    integrity = checks.trade_integrity(trades)
    identical = checks.identical_rows(trades, months)
    resolutions = checks.ts_resolution_counts(trades)
    ambiguous_days = checks.ambiguous_by_day(trades)
    products = checks.products_by_month(trades, es)
    halts, halt_days = checks.detect_halts(trades, tz)
    halt_exceptions = checks.trades_in_halts(trades, es)
    regime = checks.gate_closure_regime(trades)
    opening = checks.contract_opening(trades, tz)
    # Session files reach back one day before the first complete delivery day.
    session_months = sorted({*months, (days[0] - dt.timedelta(days=1)).replace(day=1)})
    sessions = checks.session_structure(scan_trades(store_dir, start=start), tz, session_months)
    calendar = checks.contracts_per_day(trades, tz)

    day_ahead = read_table(store_dir, DAY_AHEAD).filter(pl.col("delivery_date").is_in(days))
    auctions = read_table(store_dir, INTRADAY_AUCTIONS)
    auction_files = read_table(store_dir, AUCTION_FILES)
    cont = read_table(store_dir, CONT_PRICES).filter(pl.col("delivery_date").is_in(days))
    da = checks.day_ahead_checks(day_ahead, specs, days)
    order = checks.column_order_evidence(day_ahead, cont)
    ida = checks.auction_checks(
        auctions.filter(pl.col("delivery_date").is_in(days)), auction_files, specs
    )
    halt_exceptions = checks.halt_exceptions_with_auctions(halt_exceptions, auction_files, es)
    reconciled = [checks.reconcile_published(trades, cont, zone) for zone in ("ES", "PT")]
    reconcile = [summary for summary, _ in reconciled]
    reconcile_failures = pl.concat([by_day for _, by_day in reconciled])
    cont_missing = sorted(set(days) - set(cont.get_column("delivery_date").unique().to_list()))

    tot_path = store_dir / PIBCIC_TOT
    units: UnitEvidence | None = None
    if tot_path.exists():
        units = unit_evidence(
            trades,
            read_table(store_dir, PIBCIC_TOT).filter(pl.col("delivery_date").is_in(days)),
            checks.DUPLICATE_KEY,
        )

    daily = daily_aggregates(trades, days)
    counts, bins = size_histogram(trades, days)
    metrics = market_fact_metrics(
        daily, counts, bins, active_agents_in_window(trades, days), bootstrap_config
    )
    n_days = len(days)
    metrics |= {
        "qa.trades_after_gate_closure": _count_metric(
            float(integrity["after_gate_closure"]),
            "trades",
            n_days,
            "delivery days",
            window,
            "Trades with trade_ts_utc > gate_closure_utc. Must be 0.",
        ),
        "qa.trades_in_window": _count_metric(
            float(integrity["rows"]), "trades", n_days, "delivery days", window
        ),
        "qa.ambiguous_timestamps": _count_metric(
            float(
                resolutions.filter(pl.col("ts_resolution") == "ambiguous")
                .get_column("trades")
                .sum()
            ),
            "trades",
            n_days,
            "delivery days",
            window,
            "DST-fold stamps with two feasible folds. Excluded from time-sensitive analytics.",
        ),
    }
    if units is not None:
        unit_window = Window(start=units.first_day, end=units.last_day)
        metrics["qa.cantidad_unit_pooled_ratio"] = _count_metric(
            units.pooled_ratio,
            "OMIE MW total / sum of Cantidad",
            units.periods,
            "quarter-hours",
            unit_window,
            "PIBCIC_TOT summed over rounds vs trades. 1 means Cantidad is MW, 4 would mean MWh.",
        )
        metrics["qa.cantidad_unit_pooled_ratio_without_identical_rows"] = _count_metric(
            units.pooled_ratio_without_identical_rows,
            "OMIE MW total / sum of Cantidad",
            units.periods,
            "quarter-hours",
            unit_window,
            "Same, with rows identical to an earlier row dropped.",
        )
    for result in reconcile:
        if not result["traded_periods"]:
            continue
        z = result["zone"].lower()
        zone = result["zone"]
        metrics[f"qa.reconciliation_{z}_share_periods_reproduced"] = _count_metric(
            1.0 - result["failing_periods"] / result["traded_periods"],
            "share of traded quarter-hours",
            result["traded_periods"],
            "traded quarter-hours",
            window,
            f"Trades with a {zone} leg reproduce precios_pibcic Medio{zone} within "
            f"{checks.VWAP_TOLERANCE_EUR_MWH} EUR/MWh and Máximo/Mínimo{zone} exactly.",
        )
        metrics[f"qa.reconciliation_{z}_failing_days"] = _count_metric(
            float(result["failing_days"]),
            "delivery days",
            n_days,
            "delivery days",
            window,
            f"Days with at least one {zone} quarter-hour that does not reproduce precios_pibcic.",
        )

    refs = references or QaReferences(zone_volume_tolerance_gwh=0.1)
    published = zone_volumes(trades, refs.published_zone_volumes, days)
    if published.height:
        checked = published.get_column("month").unique().sort().to_list()
        metrics["qa.cross_border_published_max_abs_diff_gwh"] = _count_metric(
            max(map(abs, published.get_column("diff_gwh").to_list()), default=0.0),
            "GWh",
            len(checked),
            "months",
            Window(start=checked[0], end=checked[-1]),
            "Largest gap between the store's export, import and internal energy and "
            "OMIE's published figures (config/qa.yaml).",
        )

    esios: pl.DataFrame | None = None
    if esios_spec is not None and (store_dir / ESIOS).exists():
        esios = esios_coverage(read_table(store_dir, ESIOS), esios_spec, days, tz)
        metrics["qa.esios_missing_values"] = _count_metric(
            float(esios.get_column("missing").sum()),
            "values",
            n_days,
            "delivery days",
            window,
            "e·sios values (imbalance prices, forecasts) missing on their grid over the window. "
            "Section 18.",
        )

    markdown = _render(
        esios=esios,
        esios_spec=esios_spec,
        published=published,
        references=refs,
        generated_on=generated_on,
        window=window,
        coverage=coverage,
        integrity=integrity,
        identical=identical,
        resolutions=resolutions,
        ambiguous_days=ambiguous_days,
        products=products,
        halts=halts,
        halt_days=halt_days,
        halt_exceptions=halt_exceptions,
        regime=regime,
        opening=opening,
        sessions=sessions,
        calendar=calendar,
        es=es,
        da=da,
        order=order,
        ida=ida,
        reconcile=reconcile,
        session_gaps=session_gaps,
        auction_files_missing=checks.missing_auction_files(auction_files, days),
        reconcile_failures=reconcile_failures,
        cont_missing=cont_missing,
        units=units,
        daily=daily,
        metrics=metrics,
    )
    return QaResult(markdown=markdown, daily=daily, metrics=metrics)


def _monthly(daily: pl.DataFrame) -> pl.DataFrame:
    return (
        daily.group_by(pl.col("delivery_date").dt.truncate("1mo").alias("month"))
        .agg(
            pl.len().alias("days"),
            pl.col("trades").mean().round(0).alias("trades_per_day"),
            pl.col("energy_mwh").mean().round(0).alias("energy_mwh_per_day"),
            pl.col("price_min_eur_mwh").min().alias("price_min_eur_mwh"),
            pl.col("price_max_eur_mwh").max().alias("price_max_eur_mwh"),
            pl.col("trades_ts_ambiguous").sum().alias("ambiguous_stamps"),
            (pl.col("trades_cross_border").sum() / pl.col("trades").sum()).alias(
                "one_side_blank_share_trades"
            ),
            (pl.col("trades_self_trade").sum() / pl.col("trades").sum()).alias(
                "self_trade_share_trades"
            ),
            (pl.col("energy_self_trade_mwh").sum() / pl.col("energy_mwh").sum()).alias(
                "self_trade_share_volume"
            ),
        )
        .sort("month")
        .with_columns(
            pl.col("trades_per_day", "energy_mwh_per_day").cast(pl.Int64),
            (pl.col("^.*_share_.*$") * 100).round(1).name.suffix("_pct"),
        )
        .select(pl.exclude("^.*_share_(trades|volume)$"))
    )


def _metric_row(
    metrics: dict[str, Metric], key: str, label: str, scale: float = 1.0, share: bool = False
) -> list[Any]:
    m = metrics[key]
    if share:
        value = pct(m.value)
        ci = f"{pct(m.ci.low)} to {pct(m.ci.high)}" if m.ci else "n/a"
    else:
        value = fmt(m.value * scale)
        ci = f"{fmt(m.ci.low * scale)} to {fmt(m.ci.high * scale)}" if m.ci else "n/a"
    return [
        label,
        value,
        m.unit if not share else "share",
        ci,
        m.n,
        f"{m.window.start} to {m.window.end}",
    ]


def _render(**ctx: Any) -> str:
    window: Window = ctx["window"]
    cov = ctx["coverage"]
    integ = ctx["integrity"]
    metrics: dict[str, Metric] = ctx["metrics"]
    es: MarketSpec = ctx["es"]
    da = ctx["da"]
    units: UnitEvidence | None = ctx["units"]
    rows = integ["rows"]
    out: list[str] = []
    add = out.append

    add("# Data QA report\n")
    add(
        f"Generated by `gateclosure qa` on {ctx['generated_on']} from the Parquet store. "
        f"Window: complete delivery days {window.start} to {window.end} "
        f"(N = {cov['complete_days']} days, Europe/Madrid market time, all timestamps UTC "
        "internally). "
        "A delivery day is complete when both session files that trade it (D-1 and D) are built. "
        "Only aggregates appear here. Agent and unit codes never leave `data/`.\n"
    )

    add("## Market facts (Phase 1 checkpoint)\n")
    interval = metrics["market.volume_per_day"].ci
    resamples = interval.n_resamples if interval else 0
    blocks = interval.block_days if interval else 1
    add(f"95% confidence intervals from {resampling_text(blocks)} ({resamples} resamples).\n")
    add(
        table(
            ["Statistic", "Value", "Unit", "95% CI", "N (days)", "Window"],
            [
                _metric_row(metrics, "market.volume_per_day", "Continuous volume per day"),
                _metric_row(metrics, "market.trades_per_day", "Trades per day"),
                _metric_row(metrics, "market.median_trade_size", "Median trade size"),
                _metric_row(
                    metrics,
                    "market.share_volume_last_60min_before_gct",
                    "Volume in the last 60 min before gate closure",
                    share=True,
                ),
                _metric_row(
                    metrics,
                    "market.share_volume_last_120min_before_gct",
                    "Volume in the last 120 min before gate closure",
                    share=True,
                ),
                _metric_row(
                    metrics,
                    "market.cross_border_share_volume",
                    "Cross-border volume (one side outside MIBEL)",
                    share=True,
                ),
                _metric_row(
                    metrics,
                    "market.cross_border_share_trades",
                    "Cross-border trades (one side outside MIBEL)",
                    share=True,
                ),
                _metric_row(metrics, "market.es_pt_share_volume", "ES-PT volume", share=True),
                _metric_row(
                    metrics, "market.self_trade_share_volume", "Self-trade volume", share=True
                ),
                _metric_row(metrics, "market.self_trade_share_trades", "Self-trades", share=True),
                _metric_row(
                    metrics, "market.active_agents_per_day", "Active agents per day (median)"
                ),
                _metric_row(
                    metrics, "market.active_agents_in_window", "Active agents in the window"
                ),
            ],
        )
    )
    add("")

    add("## 1. Coverage and missing days\n")
    add(
        table(
            ["Check", "Result"],
            [
                [
                    "Sessions built",
                    f"{cov['sessions']} ({cov['first_session']} to {cov['last_session']})",
                ],
                ["Sessions missing inside that range", date_list(cov["missing_sessions"])],
                [
                    "Complete delivery days",
                    f"{cov['complete_days']} "
                    f"({cov['first_complete_day']} to {cov['last_complete_day']})",
                ],
                [
                    "Delivery days in the window that are incomplete",
                    date_list(cov["missing_delivery_days"]),
                ],
                ["All session files CRLF", cov["all_crlf"]],
                ["File titles", " / ".join(cov["titles"])],
                ["Day-ahead days missing", date_list(da["missing_days"])],
                ["precios_pibcic days missing", date_list(ctx["cont_missing"])],
                [
                    "Intraday auction files missing (HTTP 404)",
                    ", ".join(ctx["auction_files_missing"]) or "none",
                ],
            ],
        )
    )
    if not ctx["session_gaps"].is_empty():
        add(
            "\nWhat the store holds around each missing session (a missing session "
            "leaves its two delivery days incomplete):\n"
        )
        add(frame_table(ctx["session_gaps"]))
    add("\nPer-day rows, volume, prices and flags: `reports/qa_daily.csv`.\n")
    add("### Rows and volume per day, by month\n")
    add(frame_table(_monthly(ctx["daily"])))
    add("")

    add("## 2. Trade integrity\n")
    add(
        table(
            ["Check", "Trades", "Share"],
            [
                ["Trades in the window", rows, ""],
                [
                    "Rows identical to an earlier row in every field (kept: can be genuine split "
                    "fills)",
                    ctx["identical"],
                    pct(ctx["identical"] / rows, 3),
                ],
                [
                    "**Trades after gate closure (must be 0)**",
                    integ["after_gate_closure"],
                    pct(integ["after_gate_closure"] / rows, 3),
                ],
                ["Trades without a gate closure", integ["no_gate_closure"], ""],
                [
                    "Buy side blank (agent, unit and zone)",
                    integ["buy_side_blank"],
                    pct(integ["buy_side_blank"] / rows),
                ],
                ["Sell side blank", integ["sell_side_blank"], pct(integ["sell_side_blank"] / rows)],
                ["Both sides blank", integ["both_sides_blank"], ""],
                ["A side only partly blank", integ["side_partially_blank"], ""],
                [
                    "Same agent on both sides (different units)",
                    integ["self_trades"],
                    pct(integ["self_trades"] / rows),
                ],
                ["ES-PT trades", integ["es_pt_trades"], pct(integ["es_pt_trades"] / rows)],
                [
                    "Negative prices",
                    integ["negative_price_trades"],
                    pct(integ["negative_price_trades"] / rows),
                ],
                ["Prices >= 1,000 EUR/MWh", integ["price_at_least_1000_trades"], ""],
                ["Non-positive quantities", integ["non_positive_qty"], ""],
            ],
        )
    )
    add(
        f"\nPrice range: {fmt(integ['price_min_eur_mwh'])} to "
        f"{fmt(integ['price_max_eur_mwh'])} EUR/MWh. "
        f"Quantity range: {fmt(integ['qty_min_mw'], 1)} to {fmt(integ['qty_max_mw'], 1)} MW.\n"
    )

    ses = ctx["sessions"]
    add("### Session files\n")
    add(
        "`Fecha` is the session date. Delivery date minus session date, over all trades "
        "(0 = same day, 1 = next day):\n"
    )
    add(frame_table(ses["delivery_offsets"]))
    add("")
    add(
        table(
            ["Check", "Result"],
            [
                [
                    "Earliest trade (wall-clock hours from local midnight of the session date)",
                    ses["earliest_trade_h_from_session_midnight"],
                ],
                [
                    "Latest trade (wall-clock hours from local midnight of the session date)",
                    ses["latest_trade_h_from_session_midnight"],
                ],
                ["Median first trade of a session (h)", ses["median_first_trade_h"]],
                ["Median last trade of a session (h)", ses["median_last_trade_h"]],
                [
                    "Rows stamped earlier than the previous row of the same file",
                    f"{fmt(ses['rows_earlier_than_previous_row'])} of "
                    f"{fmt(ses['rows_checked_for_order'])}",
                ],
                [
                    "Largest backward jump between consecutive rows (h)",
                    ses["largest_backward_jump_h"],
                ],
                [
                    "Timestamps at midnight written without a time part",
                    ses["midnight_stamps_without_time"],
                ],
            ],
            3,
        )
    )
    add("")

    add("## 3. Timestamps and DST\n")
    add(
        "Trade timestamps carry no fold marker in the repeated autumn hour. A fold is feasible if "
        "contract opening <= ts <= gate closure (SPEC 3.3).\n"
    )
    add(frame_table(ctx["resolutions"]))
    add("\nBy delivery day (only days with non-trivial resolutions):\n")
    add(frame_table(ctx["ambiguous_days"]))
    add("")

    add("## 4. Products and delivery calendar\n")
    add(frame_table(ctx["products"]))
    add(
        "\nDistinct 15-minute contracts traded per delivery day against the number of "
        "quarter-hours in the local day (92 spring DST, 96, 100 autumn DST):\n"
    )
    add(frame_table(ctx["calendar"]))
    add("")

    add("## 5. Gate-closure regime per month (detected)\n")
    add(
        "For each 15-minute contract, the lead from its last trade to delivery start, grouped by "
        "quarter position in the hour. 24 hourly rounds: minimum leads of 60/75/90/105 min for "
        "Q1..Q4. "
        "96 quarter-hourly rounds: about 60 min for every quarter.\n"
    )
    regime: pl.DataFrame = ctx["regime"]
    pivot = regime.pivot(on="quarter", index=["month", "regime"], values="min_lead_min").sort(
        "month"
    )
    pivot = pivot.rename(
        {c: f"min lead Q{c} (min)" for c in pivot.columns if c not in ("month", "regime")}
    )
    add(frame_table(pivot))
    configured = ". ".join(
        f"{r.name}: {r.kind.value}, {r.offset_minutes} min, from {r.effective_from}"
        for r in es.gate_closure
    )
    add(f"\nConfigured rules (config/markets/es.yaml): {configured}.\n")

    add("## 6. Contract opening\n")
    op = ctx["opening"]
    add(
        table(
            ["Check", "Result"],
            [
                ["15-minute contracts", op["contracts"]],
                ["First trade on D-1", op["first_trade_on_eve"]],
                ["First trade only on the delivery day", op["first_trade_on_delivery_day"]],
                ["Earliest first trade on D-1 (local)", op["earliest_local_time_on_eve"]],
                ["Median first trade on D-1 (local)", op["median_local_time_on_eve"]],
                [
                    "Configured opening",
                    f"D{es.opening().day_offset} {es.opening().local_time}",
                ],
            ],
        )
    )
    add("")

    add("## 7. Detected halts\n")
    add(
        "Minute-of-day windows (local) in which trades occur on fewer than "
        f"{pct(checks.HALT_SHARE_OF_DAYS, 0)} of the {ctx['halt_days']} trading days:\n"
    )
    add(frame_table(ctx["halts"], 4))
    add("\nDays with trades inside a configured halt window:\n")
    add(frame_table(ctx["halt_exceptions"]))
    add(
        "\nWhen the auction file for that slot holds no result, continuous trading was "
        "not halted. `auction_file_empty = no` marks an exception without that explanation.\n"
    )
    configured_halts = ", ".join(
        f"{h.name} {h.start_local:%H:%M}-{h.end_local:%H:%M} halts={h.halts_continuous}"
        for h in es.auction_halts
    )
    add(f"\nConfigured: {configured_halts}.\n")
    add(
        "\nPrimary source for the halt timing: NEMO Committee, *Information Package About "
        f"Intraday Auction - IDA*, p. 4 (<{NEMO_IDA_PACKAGE_URL}>). From 20 minutes before each "
        "IDA gate closure, SIDC halts cross-border allocation in continuous trading for 40 "
        "minutes. Final results are published, and cross-border continuous trading reopens, no "
        "later than 20 minutes after gate closure. OMIE's files show no trade at all in the 20 "
        "minutes after gate closure, the halt window configured above. The 20 minutes before "
        "it stay open to domestic trades only (reports/analytics.md, section D).\n"
    )

    add("## 8. Day-ahead prices (marginalpdbc)\n")
    add(frame_table(da["periods_per_day"]))
    add(
        "\nPeriod-count mismatches against 92/96/100 (or 23/24/25 before "
        f"{da['first_quarter_hour_day']}): {len(da['period_count_mismatches'])}. "
        f"Periods where ES and PT differ: {da['split_periods']} on {da['split_days']} days. "
        "Files read from a later OMIE version because version 1 answers 404: "
        f"{', '.join(da['later_versions']) or 'none'} (config/sources/omie.yaml).\n"
    )
    add(
        "**PT/ES column order.** Primary source: OMIE's file model (v1.37, 30/09/2025, "
        "section 5.1.1.1) defines field 5 as `MarginalPT` (Portuguese zone) and field 6 as "
        "`MarginalES` (Spanish zone). The parser maps them so. Internal cross-check on "
        "quarter-hours where the two day-ahead columns differ: OMIE's own continuous ES and PT "
        "averages (precios_pibcic, a different file) split in the same direction more often "
        "than not, and their spread correlates positively with the day-ahead spread. Swapped "
        "columns would make the share fall below one half and the correlation negative. "
        "ENTSO-E was not queried (it needs an API token).\n"
    )
    add(frame_table(ctx["order"]))
    add("")

    add("## 9. Intraday auctions (marginalpibc)\n")
    add(
        "OMIE's file model (5.2.1.1) calls the date in the file name the session date. In "
        "practice it equals the delivery date of every row (`rows_dated_off_file_name` counts "
        "the exceptions). A file holding only `MARGINALPIBC;` and `*` means the auction "
        "produced no result. Coverage is shown in local time, so DST days compare directly.\n"
    )
    add(frame_table(ctx["ida"]))
    add("")

    add("## 10. Validation anchor: trades vs OMIE's published continuous prices\n")
    add(
        f"Per delivery quarter-hour, the VWAP of trades with at least one leg in the zone against "
        f"`Medio<zone>` in precios_pibcic (tolerance {checks.VWAP_TOLERANCE_EUR_MWH} EUR/MWh), "
        "and the "
        "maximum and minimum trade price against `Máximo`/`Mínimo`. The precios_pibcic file "
        "publishes 0 for a "
        "period without trades, so a genuine 0.00 average cannot be told apart from no trading.\n"
    )
    rec = pl.DataFrame(ctx["reconcile"])
    add(frame_table(rec, 6))
    add(
        "\n`traded_published_zero` counts quarter-hours whose trades all printed at (or "
        "within half a cent of) 0.00 EUR/MWh: OMIE then publishes zeros as for an untraded "
        "period.\n"
    )
    add("Quarter-hours that do not reproduce, by delivery day:\n")
    failures: pl.DataFrame = ctx["reconcile_failures"]
    add(frame_table(failures.select("zone", pl.exclude("zone")), 4))
    add(
        "\n`high_above_published` / `low_below_published`: the trades file holds a "
        "price above OMIE's published maximum (below its minimum), i.e. trades that OMIE's "
        "statistics leave out. These trades are kept in the store unchanged. The days are "
        "listed so that later phases can decide whether to exclude them.\n"
    )

    add("## 11. Unit of `Cantidad`\n")
    add(_unit_section(units))

    add("## 12. Cross-border interpretation\n")
    add(
        "A side whose agent, unit and zone are all blank is read as a counterparty outside MIBEL, "
        "matched through SIDC: a blank buyer is a MIBEL export, a blank seller an import. Both "
        "sides are never blank and no side is ever partly blank. Section 17 checks the reading "
        "against the export, import and internal energy OMIE publishes.\n"
    )

    add("## 13. OMIE terms of use\n")
    add(
        "OMIE's legal notice (https://www.omie.es/en/legal-warning, Spanish original "
        'https://www.omie.es/es/aviso-legal) says public, free information "can be used freely, '
        "provided "
        'that its original content is fully respected", and "in the event that the information in '
        "the "
        'OMIE website is used in its original format, you must cite the source". It contains no '
        "redistribution licence and no clause on derived statistics. OMIE disclaims liability for "
        "any "
        "use, manipulation or alteration. This repository therefore publishes only aggregated "
        "derived "
        "statistics with OMIE cited as the source, and never redistributes raw files.\n"
    )

    add("## 14. Backtest inputs without a primary source\n")
    add(
        "- **Exchange fee.** OMIE charges no fee per MWh traded. Its regulated remuneration, "
        "including the costs of the day-ahead and intraday couplings (SDAC, SIDC), is financed "
        "by a fixed monthly payment per MW of available power from producers and a price per "
        "MWh of final hourly programme from retailers and direct consumers. For the available "
        "power, batteries count as pumped storage (availability coefficient 73%). Orden "
        "TED/1487/2024 of 26 December 2024 (BOE-A-2024-27289, in force from 1 January 2025), "
        "eighth provision, BOE pp. 184868-184869: 13.31 EUR/MW per month for producers, 0.04096 "
        f"EUR/MWh for retailers (<{ORDER_2025_URL}>). Orden TED/1524/2025 of 23 December 2025 "
        "(BOE-A-2025-26705, in force from 1 January 2026), eighth provision, BOE pp. "
        "176256-176258: 14.36 EUR/MW per month and 0.04070 EUR/MWh "
        f"(<{ORDER_2026_URL}>, OMIE's copy). Both are provisional until the remuneration "
        "methodology of Article 14.11 of Law 24/2013 is approved. The backtest charges the "
        "battery as a producer (`operator_fees` in `config/assets/`) and no fee per MWh. A "
        "per-MWh fee, as a representative or clearing member might charge, is a sensitivity "
        "(reports/backtest.md). The system operator's own charges (REE) are not modelled.\n"
        + _imbalance_source(ctx["esios"])
        + "- **Spread fallback.** Most consecutive trades of a contract print at the same price, "
        "so the SPEC's fallback (median |price change| of trades under 60 s apart) is zero. "
        "The section *Spread estimates and the fallback* in reports/backtest.md gives the numbers "
        "and the statistic used instead.\n"
    )

    add("## 15. Unit register for participant archetypes\n")
    add(
        "SPEC Phase 4 asks for official unit master data first. OMIE publishes it on "
        "<https://www.omie.es/en/list-agents> (read 2026-12-09), section *List of units*, as "
        "<https://www.omie.es/sites/default/files/dados/listados/LISTA_UNIDADES.XLS>, with the "
        "agents in LISTA_AGENTES.XLS beside it. The downloader stores each fetch as a "
        "dated copy under `data/raw/` (datasets `lista_unidades` and `lista_agentes` in "
        "`config/sources/omie.yaml`).\n\n"
        "- **Fields used:** unit code (to join the trades' unit columns), unit type, zone and "
        "technology. Owner names and descriptions are never read into the pipeline.\n"
        "- **Snapshot, not history.** The page does not say how often the list is updated or "
        "whether it keeps units that have left, and the file carries only its issue date. "
        "Units retired before the snapshot therefore count as unregistered. "
        "The volume coverage by month is in reports/flow.md (metric "
        "`flow.register.registered_share`).\n"
        "- **Mapping:** each technology value maps to exactly one archetype in "
        "`config/flow.yaml`. Values in no list fall into the fallback and are counted "
        "(`flow.register.unmapped_share`). Behavioural clustering was not needed.\n"
        "- **Disclosure:** groups and cells with fewer than the configured number of agents, "
        "or with one agent above the configured share, are merged or left empty "
        "(`disclosure` in `config/flow.yaml`).\n"
    )

    add("## 16. Sources for the German market spec and the EPEX adapter\n")
    add(
        f"Read on {GERMAN_SOURCES_READ_ON} for `config/markets/de_lu.yaml` and "
        "`src/gateclosure/adapters/epex.py` (SPEC Phase 5). No German trade data was "
        "used. The adapter runs on a synthetic fixture.\n\n"
        f"- **EPEX trade file and German gate closures.** EPEX SPOT, *sFTP server file "
        f"specifications*, March 2026 release, section 2.4.3, Continuous_Trades file "
        f"(<{EPEX_SPEC_URL}>). One row per trade leg. All timestamps UTC. All volumes MWh. "
        "DeliveryArea DE1-DE4 are the four German TSO control areas. Column TradePhase: "
        "continuous trading across Germany until 30 minutes before delivery, then only "
        "within one control area until 5 minutes before (phase SDAT). The codes of the "
        "SelfTrade flag are not given, only its three states (self-trade, not, not "
        "determinable). Y/N are read as yes/no and anything else as unknown. "
        "UserDefinedBlock takes the values Y and N in EPEX's specification of the same "
        f"column in its historical continuous-orders file (<{EPEX_ORDERS_SPEC_URL}>). The "
        "adapter rejects any other value.\n"
        f"- **Cross-zonal gate closure.** ACER Decision 11/2025 of 19 December 2025 "
        f"(<{ACER_GCT_URL}>): 30 minutes from 1 January 2026 under Article 8(1) of "
        "Regulation (EU) 2019/943 as amended by Regulation (EU) 2024/1747, subject to "
        "derogations per border (Articles 8(1a), 8(1b)). The spec keeps 60 minutes as "
        "the SPEC's parameter. The status of each German border was not found.\n"
        f"- **IDA halts.** NEMO Committee IDA information package, p. 4 "
        f"(<{NEMO_IDA_PACKAGE_URL}>), as in section 7: cross-border allocation stops for "
        "40 minutes around each IDA gate closure. With several NEMOs, intrazonal "
        "continuous trading goes on (SPEC Phase 5).\n"
        f'- **Imbalance price.** reBAP, "a symmetrical quarter-hourly price" '
        f"(<{REBAP_URL}>).\n"
        f"- **Bidding-zone EIC.** DE-LU, ENTSO-E Transparency Platform (<{EIC_URL}>).\n"
        "- **Not found:** when German next-day contracts open. It is left out of the "
        "spec, which needs it only to resolve local timestamps. EPEX's are UTC.\n"
    )
    add("## 17. Cross-border reading against OMIE's published volumes\n")
    published: pl.DataFrame = ctx["published"]
    refs: QaReferences = ctx["references"]
    if published.height == 0:
        add(
            "No month in `config/qa.yaml` is complete in the store, so the reading of blank "
            "sides is not checked in this run.\n"
        )
    else:
        tol = refs.zone_volume_tolerance_gwh
        worst = max(map(abs, published.get_column("diff_gwh").to_list()), default=0.0)
        verdict = "within" if worst <= tol + 1e-9 else "**outside**"
        add(
            "OMIE publishes the continuous-market energy of each month by trading zone: sold "
            "from MIBEL to a buyer outside it (export), bought from outside (import) and traded "
            "inside MIBEL (internal). Rebuilt from the store with a blank buyer as an export, a "
            "blank seller as an import and no blank side as internal, energy = quantity (MW) x "
            f"product hours, every figure lies {verdict} {tol:g} GWh of OMIE's, which it "
            f"prints to one decimal (largest gap {worst:.3f} GWh). This confirms the reading "
            "of blank sides as counterparties outside MIBEL, the direction of each, and "
            "`Cantidad` in MW.\n"
        )
        add(
            frame_table(
                published.with_columns(
                    pl.col("month").dt.strftime("%Y-%m"),
                    pl.col("store_gwh").round(2),
                    pl.col("diff_gwh").round(3),
                ).rename(
                    {
                        "month": "Delivery month",
                        "zone": "Zone",
                        "published_gwh": "OMIE (GWh)",
                        "store_gwh": "Store (GWh)",
                        "diff_gwh": "Store - OMIE (GWh)",
                    }
                ),
                digits=3,
            )
            + "\n"
        )
        add(
            "Sources: "
            + " and ".join(f"{ref.source} (<{ref.url}>)" for ref in refs.published_zone_volumes)
            + ".\n"
        )

    add(_esios_section(ctx["esios"], ctx["esios_spec"]))

    # One trailing newline, as the end-of-file hook expects of committed reports.
    return "\n".join(out).rstrip() + "\n"


def _imbalance_source(coverage: pl.DataFrame | None) -> str:
    """Section 14's imbalance-price line, from what this run's store holds."""
    rows = (
        coverage.filter(pl.col("indicator").str.starts_with("imbalance"))
        if coverage is not None
        else None
    )
    if rows is None or rows.is_empty() or int(rows.get_column("present").sum()) == 0:
        return (
            "- **Imbalance prices.** Not in the store: REE's e·sios API needs a token (section "
            "18). Residual imbalance is settled at the proxy in `config/backtest/default.yaml` "
            "(`settlement`), not at real imbalance prices.\n"
        )
    present = int(rows.get_column("present").sum())
    missing = int(rows.get_column("missing").sum())
    return (
        "- **Imbalance prices.** REE's published peninsular imbalance prices (e·sios, section "
        f"18): {present:,} values over the window, {missing:,} missing. The backtest settles "
        "residual imbalance at them and falls back to the proxy in "
        "`config/backtest/default.yaml` (`settlement`) only where none is published. "
        "reports/backtest.md gives each benchmark's share settled at published prices.\n"
    )


def _esios_section(coverage: pl.DataFrame | None, spec: EsiosSpec | None) -> str:
    head = "## 18. REE e·sios inputs: imbalance prices and forecasts\n\n"
    if coverage is None or spec is None:
        return (
            head + "Not in the store: `gateclosure esios` needs `ESIOS_TOKEN` (environment or "
            "the gitignored `.env`). Without it the backtest settles residual imbalance at a "
            "proxy and the forecast-revision analysis is not run.\n"
        )
    missing = int(coverage.get_column("missing").sum())
    lines = [
        head,
        "Fetched from REE's e·sios API (<https://api.esios.ree.es/>, `GET /indicators/{id}` "
        "by calendar month, token in the `x-api-key` header, at most one request per second, "
        "cached with the OMIE files' manifest). Peninsular Spain only (geo_id 8741). "
        f"Over the window, {missing:,} values are missing on their grid.\n\n",
        frame_table(
            coverage.select(
                pl.col("indicator").alias("Series"),
                pl.col("id").cast(pl.String).alias("e·sios id"),
                pl.col("period_minutes").alias("Step (min)"),
                pl.col("unit").alias("Unit"),
                pl.col("expected").alias("Expected"),
                pl.col("present").alias("Present"),
                pl.col("missing").alias("Missing"),
                pl.col("duplicates").alias("Duplicates"),
            )
        )
        + "\n\n",
        "**What the series mean**, from REE's own indicator descriptions (e·sios catalogue) and "
        "the system operator's procedure P.O. 14.4 in the version of CNMC's resolution of 30 "
        "July 2026 (BOE-A-2026-17285, <https://www.boe.es/buscar/doc.php?id=BOE-A-2026-17285>, "
        "its sections 11 and 12.4 are quoted for definitions only, the prices themselves come "
        "from REE):\n",
        '- **Imbalance settlement period: 15 minutes** (P.O. 14.4, section 11: "El periodo de '
        'liquidación de los desvíos (ISP) es de quince minutos". In force since 1 December '
        "2024 according to the resolution's recitals). The series are quarter-hourly over the "
        "whole window.\n",
        '- **Direction** (section 12.4): a "desvío a subir" is "de mayor generación o menor '
        'consumo" (a long position), a "desvío a bajar" "de menor generación o mayor consumo" '
        "(a short one). Section 11.1: a long imbalance is paid the up price (PDESVS). 11.2: a "
        "short imbalance pays the down price (PDESVB). The backtest uses e·sios 686 "
        '"Precio de cobro desvíos a subir" for a long position and 687 "Precio de pago '
        'desvíos a bajar" for a short one (config/markets/es.yaml).\n',
        "- **Single or dual price** per settlement period, depending on the balancing energy "
        "activated in it (section 13). The published series already carry the result. REE "
        "publishes a provisional price on the day and revises it at each settlement, so a "
        f"month is fetched again until {spec.indicators['imbalance_long'].settle_days} days "
        "after its end.\n"
        if "imbalance_long" in spec.indicators
        else "",
        "- **Forecasts** (CNMC Circular 4/2019 incentives): D+1 is published before 11:00 the "
        "day before, one hour before the day-ahead auction closes. H+3 is made three hours "
        "before each hour. Both are hourly energy (mean MW over the hour). REE keeps one value "
        "per hour and horizon, not earlier versions. The two horizons are what makes the "
        "revision point-in-time (reports/analytics.md, section G).\n",
    ]
    return "".join(lines)


def _unit_section(units: UnitEvidence | None) -> str:
    decided = units is not None and units.confirmed_mw
    lines = [
        "**Decision: `Cantidad` is power in MW** (column `qty_mw`, energy is "
        "`energy_mwh = qty_mw x product length in hours`). "
        + ("Confirmed empirically below." if decided else "Not yet confirmed empirically.")
        + "\n\n",
        "Sources:\n\n",
        "- OMIE, *Modelo de Ficheros para la distribución pública de información del mercado "
        "de electricidad*, v1.37 (30/09/2025), section 5.3.2.7 (trades file): `Cantidad` is "
        '"Cantidad casada" with valid values 0.1 to 999.0, **no unit stated**.\n',
        "- Same document, section 5.3.3.1 (orders file of the same continuous market): "
        '`Cantidad` is "Potencia insertada MW".\n',
        "- Same document, sections 5.3.2.5 and 5.3.2.6 (PIBCIC_STOT, PIBCIC_TOT): "
        'continuous-market totals per period are "Total, potencia en el periodo ... (MW)". '
        "section 3.1: power in MW, energy in MWh.\n",
    ]
    if units is None:
        lines.append("\nEmpirical check against PIBCIC_TOT: not run (files not in the store).\n")
        return "".join(lines)
    lines.append(
        "\nEmpirical check: per delivery quarter-hour, the sum of `Cantidad` over trades with "
        'a buy leg in the zone against PIBCIC_TOT "Total Compras" (MW), and with a sell leg '
        f'against "Total Ventas", over {units.periods} quarter-hours on {units.days} validation '
        "days (`config/data.yaml`):\n\n"
    )
    lines.append(frame_table(units.summary, 4))
    lines.append(f"\n\n{units.verdict}\n")
    return "".join(lines)
