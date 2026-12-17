"""reports/analytics.md: eight charts (ten with the e·sios series), each with a finding-style
title, the window and N in its subtitle, and a one-sentence trading implication.

Every number in the text is read from results.json (`Results`). Chart data come from the
aggregate tables written next to it (reports/analytics/*.csv). Wording that depends on a
sign or on whether an interval excludes zero is chosen from the numbers, so a re-run on new
data cannot leave a stale claim behind.
"""

import datetime as dt
import itertools
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import plotly.graph_objects as go
import polars as pl

from gateclosure.analytics.config import AnalyticsConfig
from gateclosure.report import charts
from gateclosure.report.markdown import date_list, fmt, metric_cells, pct, table
from gateclosure.report.results import Metric, Results
from gateclosure.spec import GateClosureKind, MarketSpec, Scope
from gateclosure.stats.bootstrap import resampling_text

FIGURES_DIR = "figures"


@dataclass(frozen=True)
class Chart:
    name: str
    section: str
    title: str
    subtitle: str
    implication: str
    build: Callable[[str, str], go.Figure]
    rows: list[tuple[str, str, bool]]  # (metric key, label, is share)
    notes: list[str]


class _Numbers:
    """Formatted access to results.json metrics."""

    def __init__(self, results: Results) -> None:
        self.metrics = results.metrics

    def m(self, key: str) -> Metric:
        return self.metrics[key]

    def v(self, key: str) -> float:
        return self.metrics[key].value

    def pct(self, key: str, digits: int = 1) -> str:
        return pct(self.v(key), digits)

    def eur(self, key: str, digits: int = 1) -> str:
        return f"{fmt(self.v(key), digits)} €/MWh"

    def num(self, key: str, digits: int = 0) -> str:
        return fmt(self.v(key), digits)

    def positive(self, key: str) -> bool:
        ci = self.m(key).ci
        return ci is not None and ci.low > 0

    def negative(self, key: str) -> bool:
        ci = self.m(key).ci
        return ci is not None and ci.high < 0


def _and_list(items: list[str]) -> str:
    """'a', 'a and b', 'a, b and c'."""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _subtitle(n: _Numbers, key: str, extra: str = "") -> str:
    m = n.m(key)
    text = f"{m.window.start} to {m.window.end} · N = {m.n:,} {m.n_counts}"
    return text + (f" · {extra}" if extra else "")


INDEX_LABELS = {
    "idfull": "IDFull",
    "id3_gct": "ID3_gct",
    "id1_gct": "ID1_gct",
    "id3_del": "ID3 before delivery",
    "id1_del": "ID1 before delivery",
}


def _coverage_from_results(n: _Numbers, tables: dict[str, pl.DataFrame]) -> pl.DataFrame:
    """Coverage table with its shares read from results.json, so the bar labels match the
    figures quoted in the text (the CSV copy is rounded)."""
    table = tables["index_coverage"]
    names = table["index"].to_list()
    return table.with_columns(
        pl.Series(
            "share_contracts_defined", [n.v(f"analytics.indices.coverage_{i}") for i in names]
        ),
        pl.Series(
            "share_volume_in_window",
            [n.v(f"analytics.indices.share_volume_in_{i}_window") for i in names],
        ),
    )


def gate_closure_lead(spec: MarketSpec, day: dt.date) -> tuple[int, int]:
    """Shortest and longest time from gate closure to delivery start, in minutes."""
    rule = spec.gate_closure_rule(day, Scope.INTRAZONAL)
    if rule.kind == GateClosureKind.PER_PRODUCT:
        return rule.offset_minutes, rule.offset_minutes
    product = min(spec.product_minutes(day))
    return rule.offset_minutes, rule.offset_minutes + 60 - product


def _outside_chart(n: _Numbers, tables: dict[str, pl.DataFrame], cfg: AnalyticsConfig) -> Chart:
    p = "analytics.outside."
    o_cfg = cfg.outside_option
    ref = o_cfg.reference_index.upper().replace("_GCT", "_gct") if o_cfg else "ID1_gct"
    short, long_ = p + "mean_short_cost_eur_mwh", p + "mean_long_cost_eur_mwh"
    cheaper, better = p + "share_short_cheaper", p + "share_long_better"
    both_costly = n.positive(short) and n.positive(long_)
    if both_costly:
        title = (
            f"Staying open into imbalance settlement cost {n.eur(short)} short and "
            f"{n.eur(long_)} long against closing at {ref}, yet it was the cheaper choice in "
            f"{n.pct(cheaper, 0)} and {n.pct(better, 0)} of quarter-hours"
        )
    else:
        title = (
            f"Against closing at {ref}, staying short cost {n.eur(short)} and staying long "
            f"{n.eur(long_)} on average"
        )
    table = tables["outside_option"]
    worst_short = table.sort("short_cost_eur_mwh").row(-1, named=True)
    worst_long = table.sort("long_cost_eur_mwh").row(-1, named=True)
    return Chart(
        name="outside_option",
        section="H. The outside option: imbalance settlement against closing late",
        title=title,
        subtitle=_subtitle(n, short, f"quarter-hours with {ref} and REE imbalance prices"),
        implication=(
            (
                "Close the position before gate closure: on average the imbalance price is "
                "worse than the late continuous price in both directions"
                if both_costly
                else "The imbalance price is not worse than the late price in both directions"
            )
            + f", most for a short position at {worst_short['hour_local']}:00 "
            f"({fmt(worst_short['short_cost_eur_mwh'], 1)} €/MWh) and for a long one at "
            f"{worst_long['hour_local']}:00 ({fmt(worst_long['long_cost_eur_mwh'], 1)} €/MWh). "
            "The tail, not the mean, is the risk of being caught open."
        ),
        build=lambda t, s: charts.outside_option(table, t, s, ref),
        rows=[
            (short, f"Mean short imbalance price - {ref}, €/MWh", False),
            (p + "p50_short_cost_eur_mwh", "Median of the same, €/MWh", False),
            (p + "p95_short_cost_eur_mwh", "95th percentile, €/MWh", False),
            (p + "p05_short_cost_eur_mwh", "5th percentile, €/MWh", False),
            (cheaper, "Share of quarter-hours where staying short was cheaper", True),
            (long_, f"Mean {ref} - long imbalance price, €/MWh", False),
            (p + "p50_long_cost_eur_mwh", "Median of the same, €/MWh", False),
            (p + "p95_long_cost_eur_mwh", "95th percentile, €/MWh", False),
            (p + "p05_long_cost_eur_mwh", "5th percentile, €/MWh", False),
            (better, "Share of quarter-hours where staying long paid more", True),
            (p + "mean_dual_spread_eur_mwh", "Mean short price - long price, €/MWh", False),
            (p + "share_single_price", "Share of quarter-hours with one single price", True),
            (p + "late_price_defined_share", f"Share of priced quarter-hours with {ref}", True),
        ],
        notes=[
            f"A position still open at gate closure is settled at REE's imbalance price for its "
            f"15-minute settlement period (e·sios 686 for a long position, 687 for a short one, "
            f"QA report, section 18). Closing it instead in the last hour before gate closure "
            f"is priced at {ref}, the VWAP of that hour.",
            f"Staying short costs short price - {ref} per MWh. Staying long costs {ref} - long "
            "price. The two add up to the gap between the short and the long price, zero when "
            "a single price applies. Quarter-hour contracts only, one per settlement period.",
            "Both are ex post: at gate closure the imbalance price is not yet known. Closing "
            "late also pays the half-spread and any fee, left out here. The backtest's "
            "execution cost is in reports/backtest.md.",
        ],
    )


def _fundamentals_chart(
    n: _Numbers, tables: dict[str, pl.DataFrame], cfg: AnalyticsConfig
) -> Chart:
    slope = "analytics.fundamentals.slope_residual_rev"
    r2 = "analytics.fundamentals.oos_r2_components"
    r2_mean = "analytics.fundamentals.oos_r2_vs_mean_components"
    ci = n.m(slope).ci
    direction = "lifts" if n.v(slope) > 0 else "lowers"
    title = (
        f"Each GW of residual load above the day-ahead forecast {direction} the late price "
        f"by {fmt(abs(n.v(slope)), 1)} €/MWh, but forecast news explains only "
        f"{n.pct(r2)} of its spread to day-ahead"
    )
    wind, solar, demand = (
        f"analytics.fundamentals.slope_{s}_rev" for s in ("wind", "solar", "demand")
    )
    k = cfg.fundamentals.min_train_months if cfg.fundamentals else 0
    return Chart(
        name="fundamentals",
        section="G. Fundamentals: does forecast news explain the late price?",
        title=title,
        subtitle=_subtitle(n, slope, "REE forecasts H+3 - D+1, peninsular Spain"),
        implication=(
            "Forecast news moves the late price in the expected direction "
            + (
                "(the slope's interval excludes zero)"
                if ci is not None and (ci.low > 0 or ci.high < 0)
                else "(but the slope's interval includes zero)"
            )
            + ", yet most of the spread to day-ahead is something else: a desk that tracks "
            "REE's revisions knows which way to lean, not how far the price will go."
        ),
        build=lambda t, s: charts.fundamentals(tables["fundamentals"], t, s),
        rows=[
            (slope, "Slope on residual-load revision, €/MWh per GW", False),
            (wind, "Slope on wind revision alone, €/MWh per GW", False),
            (solar, "Slope on solar PV revision alone, €/MWh per GW", False),
            (demand, "Slope on demand revision alone, €/MWh per GW", False),
            (r2, "Out-of-sample R² vs zero forecast (demand, wind, solar)", True),
            (r2_mean, "Out-of-sample R² vs training mean (demand, wind, solar)", True),
            (
                "analytics.fundamentals.oos_r2_residual",
                "Out-of-sample R² vs zero forecast (residual load only)",
                True,
            ),
            (
                "analytics.fundamentals.mean_id3_gct_minus_da_eur_mwh",
                "Mean ID3_gct - DA, €/MWh",
                False,
            ),
            (
                "analytics.fundamentals.mean_abs_residual_revision_gw",
                "Mean |residual-load revision|, GW",
                False,
            ),
        ],
        notes=[
            "REE's forecasts for peninsular Spain (e·sios 1775 to 1780): D+1 is published "
            "before 11:00 the day before, one hour before the day-ahead auction closes. H+3 is "
            "made three hours before each hour. Revision = H+3 - D+1 of the contract's delivery "
            "hour, in GW. Residual load = demand - wind - solar PV.",
            "Timing: an hour's H+3 forecast is made while the ID3 window (the three hours "
            "before gate closure) is open, so the revisions explain the late price. They are "
            "not a signal available when the window opens.",
            f"Slopes: OLS of ID3_gct - DA on one revision at a time over the whole window. "
            f"R²: OLS on demand, wind and solar revisions, refitted for each month on all "
            f"earlier months (first test month after {k} training months), scored against a "
            "zero forecast (ID3_gct = DA) and against the training mean.",
            "Bins in the chart group contracts by residual-load revision. Each point is the "
            "bin's mean revision and mean ID3_gct - DA, with a block bootstrap interval.",
        ],
    )


def build_charts(
    results: Results,
    tables: dict[str, pl.DataFrame],
    cfg: AnalyticsConfig,
    spec: MarketSpec,
) -> list[Chart]:
    n = _Numbers(results)
    days_key = "analytics.term.share_volume_last_15min_before_gct"
    window_end = n.m(days_key).window.end
    trades = fmt(int(n.v("analytics.term.trades_in_window")))
    lo_l, hi_l = cfg.term_structure.late_window_minutes
    lo_e, hi_e = cfg.term_structure.early_window_minutes
    std_l = f"analytics.term.std_5min_change_{lo_l}_{hi_l}min_before_gct"
    std_e = f"analytics.term.std_5min_change_{lo_e}_{hi_e}min_before_gct"
    mae_l = f"analytics.term.mean_abs_5min_change_{lo_l}_{hi_l}min_before_gct"
    mae_e = f"analytics.term.mean_abs_5min_change_{lo_e}_{hi_e}min_before_gct"
    ratio_key = "analytics.term.std_5min_change_late_to_early_ratio"
    horizon = cfg.term_structure.horizon_minutes
    out: list[Chart] = []

    # A. Term structure
    out.append(
        Chart(
            name="term_structure",
            section="A. Term structure: liquidity and price variability before gate closure",
            title=(
                f"{n.pct('analytics.term.share_volume_last_60min_before_gct')} of volume "
                "trades in the last hour before gate closure, against "
                f"{n.pct('analytics.term.share_volume_last_60min_before_delivery')} in the last "
                "hour before delivery"
            ),
            subtitle=_subtitle(
                n, days_key, f"{trades} trades · 5-minute buckets · 95% block bootstrap band"
            ),
            implication=(
                "Liquidity and price risk peak together: in the last "
                f"{hi_l - lo_l} minutes before gate closure the 5-minute VWAP moves with a "
                f"standard deviation of {n.eur(std_l)}, {fmt(n.v(ratio_key), 1)} times the "
                f"{n.eur(std_e)} seen {lo_e // 60}-{hi_e // 60} hours out (mean absolute change "
                f"{n.eur(mae_l)} against {n.eur(mae_e)}), so leaving size to the final minutes "
                "buys volume at the cost of the session's largest moves."
            ),
            build=lambda t, s: charts.term_structure(tables["term_structure"], t, s, horizon),
            rows=[
                (
                    "analytics.term.share_volume_last_60min_before_gct",
                    "Share of volume, last 60 min before gate closure",
                    True,
                ),
                (
                    "analytics.term.share_volume_last_30min_before_gct",
                    "Share of volume, last 30 min before gate closure",
                    True,
                ),
                (
                    "analytics.term.share_volume_last_15min_before_gct",
                    "Share of volume, last 15 min before gate closure",
                    True,
                ),
                (
                    "analytics.term.share_trades_last_60min_before_gct",
                    "Share of trades, last 60 min before gate closure",
                    True,
                ),
                (
                    "analytics.term.share_volume_last_60min_before_delivery",
                    "Share of volume, last 60 min before delivery",
                    True,
                ),
                (
                    "analytics.term.share_volume_last_120min_before_delivery",
                    "Share of volume, last 120 min before delivery",
                    True,
                ),
                (
                    std_l,
                    f"Std of 5-min VWAP change, {lo_l}-{hi_l} min before gate closure (EUR/MWh)",
                    False,
                ),
                (
                    std_e,
                    f"Std of 5-min VWAP change, {lo_e}-{hi_e} min before gate closure (EUR/MWh)",
                    False,
                ),
                (ratio_key, "Ratio of the two", False),
                (mae_l, f"Mean absolute 5-min VWAP change, {lo_l}-{hi_l} min (EUR/MWh)", False),
                (mae_e, f"Mean absolute 5-min VWAP change, {lo_e}-{hi_e} min (EUR/MWh)", False),
            ],
            notes=[
                "Volume and trade counts use every trade with a known timestamp, each counted "
                "once. Trades with an ambiguous DST timestamp are left out.",
                "Price changes use trades with an ES leg: per contract, the VWAP of each "
                "5-minute bucket minus the VWAP of the bucket before it, where both traded. "
                "Changes are in EUR/MWh (never log returns: prices go negative).",
                "The standard deviation near gate closure is driven by a few extreme prints "
                "(hence its wide interval). The mean absolute change is much less sensitive to "
                "them. Values above the chart's range are written at the top of the panel.",
            ],
        )
    )

    # B. Indices
    lead_min, lead_max = gate_closure_lead(spec, window_end)
    out.append(
        Chart(
            name="index_coverage",
            section="B. Indices: gate-closure-relative, and why delivery-relative ones break",
            title=(
                f"The EPEX-style ID1 has a price for {n.pct('analytics.indices.coverage_id1_del')} "
                f"of Iberian contracts: gate closure comes {lead_min}-{lead_max} minutes before "
                "delivery"
            ),
            subtitle=_subtitle(
                n, "analytics.indices.coverage_id1_del", "ES contracts (trades with an ES leg)"
            ),
            implication=(
                "Benchmark and settle Iberian continuous trades against gate-closure-relative "
                f"indices: ID3_gct covers {n.pct('analytics.indices.coverage_id3_gct')} of "
                f"contracts and {n.pct('analytics.indices.share_volume_in_id3_gct_window')} of "
                "volume, while a delivery-relative ID1 never prints and a delivery-relative ID3 "
                f"holds only {n.pct('analytics.indices.share_volume_in_id3_del_window')} of volume."
            ),
            build=lambda t, s: charts.index_coverage(_coverage_from_results(n, tables), t, s),
            rows=[
                (f"analytics.indices.coverage_{i}", f"Contracts with a price for {label}", True)
                for i, label in INDEX_LABELS.items()
            ]
            + [
                (
                    f"analytics.indices.share_volume_in_{i}_window",
                    f"Volume inside the {INDEX_LABELS[i]} window",
                    True,
                )
                for i in ("id3_gct", "id1_gct", "id3_del", "id1_del")
            ],
            notes=[
                "ID3_gct = VWAP over [GC - 3 h, GC]. ID1_gct = VWAP over [GC - 1 h, GC]. "
                "ID3 and ID1 before delivery = VWAP over [start - 3 h, start) and "
                "[start - 1 h, start), as EPEX defines them.",
                "Gate closure follows the 24 hourly rounds in "
                f"config/markets/{spec.zone.lower()}.yaml: "
                "every quarter-hour of a delivery hour closes together, before the hour starts.",
            ],
        )
    )
    thr = cfg.indices.spread_threshold_eur_mwh
    above = f"analytics.indices.share_abs_id3_gct_minus_da_above_{thr:g}"
    mean_key = "analytics.indices.mean_id3_gct_minus_da"
    if n.negative(mean_key):
        drift = f"the continuous market has cleared below day-ahead on average ({n.eur(mean_key)})"
    elif n.positive(mean_key):
        drift = f"the continuous market has cleared above day-ahead on average ({n.eur(mean_key)})"
    else:
        drift = f"the average spread is not distinguishable from zero ({n.eur(mean_key)})"
    median_abs = "analytics.indices.median_abs_id3_gct_minus_da"
    has_hourly = f"{median_abs}_hourly_da" in results.metrics
    out.append(
        Chart(
            name="spread_to_day_ahead",
            section="",
            title=(
                "ID3_gct settles a median "
                f"{n.eur('analytics.indices.median_abs_id3_gct_minus_da')} "
                f"away from the day-ahead price, and {n.pct(above)} of quarter-hours are more "
                f"than {thr:g} €/MWh away"
            ),
            subtitle=_subtitle(
                n,
                "analytics.indices.median_abs_id3_gct_minus_da",
                "15-minute day-ahead regime"
                + (", months before it shown in grey" if has_hourly else ""),
            ),
            implication=(
                "Day-ahead positions carried into the continuous market are re-priced routinely "
                "and with fat tails (1st and 99th percentiles "
                f"{n.eur('analytics.indices.p01_id3_gct_minus_da')} "
                f"and {n.eur('analytics.indices.p99_id3_gct_minus_da')}), and {drift}."
            ),
            build=lambda t, s: charts.spread(
                tables["spread_by_hour"], tables["spread_by_month"], t, s
            ),
            rows=[
                (
                    "analytics.indices.median_abs_id3_gct_minus_da",
                    "Median abs(ID3_gct - DA), EUR/MWh",
                    False,
                ),
                (mean_key, "Mean ID3_gct - DA, EUR/MWh", False),
                (above, f"Share with abs(ID3_gct - DA) > {thr:g} EUR/MWh", True),
                ("analytics.indices.p01_id3_gct_minus_da", "1st percentile, EUR/MWh", False),
                ("analytics.indices.p05_id3_gct_minus_da", "5th percentile, EUR/MWh", False),
                ("analytics.indices.p95_id3_gct_minus_da", "95th percentile, EUR/MWh", False),
                ("analytics.indices.p99_id3_gct_minus_da", "99th percentile, EUR/MWh", False),
            ]
            + (
                [
                    (
                        f"{median_abs}_hourly_da",
                        "Median abs spread, hourly day-ahead regime, EUR/MWh",
                        False,
                    ),
                    (
                        f"{above}_hourly_da",
                        f"Share > {thr:g} EUR/MWh, hourly day-ahead regime",
                        True,
                    ),
                ]
                if has_hourly
                else []
            ),
            notes=[
                "Headline spreads use the 15-minute day-ahead regime "
                f"(from {cfg.da_quarter_hour_start}), "
                "where both prices are quarter-hourly. Before it, each quarter-hour is compared "
                "with its hour's day-ahead price, which adds the intra-hour shape to the spread"
                + (". Those months are reported separately." if has_hourly else "."),
                "Quantile intervals resample whole delivery days and recompute the pooled "
                "quantile over all their contracts.",
            ],
        )
    )

    # C. Efficiency
    taus = cfg.efficiency.taus_minutes
    r2_keys = [f"analytics.efficiency.oos_r2_tau_{t}min" for t in taus]
    best = max(r2_keys, key=n.v)
    any_sig = [k for k in r2_keys if n.positive(k)]
    if n.v(best) < 0.05:
        eff_title = (
            "Price history barely predicts the late price: out-of-sample R² is at most "
            f"{n.pct(best)} at any decision time"
        )
    else:
        eff_title = (
            f"Price history predicts part of the late price: out-of-sample R² up to {n.pct(best)}"
        )
    hit_keys = [f"analytics.efficiency.hit_rate_tau_{t}min" for t in taus]
    bench_keys = [f"analytics.efficiency.hit_rate_mean_only_tau_{t}min" for t in taus]
    beats = [
        t
        for t, h, b in zip(taus, hit_keys, bench_keys, strict=True)
        if (n.m(h).ci is not None and n.m(b).ci is not None and n.m(h).ci.low > n.m(b).ci.high)  # type: ignore[union-attr]
    ]
    hit_lo = min(n.v(k) for k in hit_keys)
    hit_hi = max(n.v(k) for k in hit_keys)
    out.append(
        Chart(
            name="efficiency",
            section="C. Efficiency: does the price path predict the late price?",
            title=eff_title,
            subtitle=_subtitle(n, r2_keys[0], "walk-forward by month, out of sample only"),
            implication=(
                "The price path on its own is a poor forecaster: the model calls the direction "
                f"of the late move right {pct(hit_lo)} to {pct(hit_hi)} of the time "
                + (
                    "(better than a constant-drift forecast at "
                    f"{', '.join(f'{t} min' for t in beats)} before gate closure) "
                    if beats
                    else "(no better than a constant-drift forecast) "
                )
                + "but does not reduce the forecast error. A weak signal can still pay when it is "
                "traded often and cheaply (the backtest's fills are measured against ID1_gct in "
                "reports/backtest.md), but a desk should look to fundamentals, flow information "
                "and execution before charting the continuous price."
            ),
            build=lambda t, s: charts.efficiency(tables["efficiency"], t, s),
            rows=[
                row
                for tau in taus
                for row in (
                    (
                        f"analytics.efficiency.oos_r2_tau_{tau}min",
                        f"Out-of-sample R², GC - {tau} min",
                        True,
                    ),
                    (
                        f"analytics.efficiency.hit_rate_tau_{tau}min",
                        f"Hit rate, GC - {tau} min",
                        True,
                    ),
                    (
                        f"analytics.efficiency.hit_rate_mean_only_tau_{tau}min",
                        f"Hit rate of the constant-drift benchmark, GC - {tau} min",
                        True,
                    ),
                    (
                        f"analytics.efficiency.mae_skill_tau_{tau}min",
                        f"1 - MAE / MAE(zero), GC - {tau} min",
                        True,
                    ),
                )
            ],
            notes=[
                f"Decision time t = GC - tau. Features use only trades before t: VWAP over the "
                f"last {cfg.efficiency.vwap_window_minutes} min (VWAP_tau, contracts without "
                "such trades drop out), its drift against the "
                f"{cfg.efficiency.drift_window_minutes} "
                "min before, the day-ahead price minus VWAP_tau, log volume traded so far, the "
                "delivery hour and whether a scheduled auction halt lies between t and gate "
                "closure.",
                "Target: ID1_gct - VWAP_tau. When tau is under an hour, part of the ID1 window "
                "is already known at t, so the target uses only the part at or after t. A zero "
                "forecast is then the martingale benchmark at every tau.",
                f"Ordinary least squares, refitted for each month on all earlier months (first "
                f"test month after {cfg.efficiency.min_train_months} training months). R² = 1 - "
                "SSE(model) / SSE(zero forecast). The constant-drift benchmark forecasts the "
                "training mean."
                + (
                    " R² intervals exclude zero at "
                    f"{', '.join(k.rsplit('_', 1)[1] for k in any_sig)}."
                    if any_sig
                    else " No R² interval excludes zero."
                ),
                "A no-look-ahead test (tests/test_analytics.py) checks that the features are "
                "unchanged when every trade at or after t is deleted.",
            ],
        )
    )

    # D. Auctions
    names = [h.lower() for h in cfg.auctions.halts]
    liq = cfg.auctions.liquidity_window_minutes
    profile = tables["auction_profile"]
    after_halt = profile.filter(pl.col("minute_from_halt_start") >= 0)
    halt_minutes = int(after_halt.select(pl.col("minute_from_halt_start").min()).item())
    first = names[0]
    out.append(
        Chart(
            name="auction_halts",
            section="D. Auctions: the continuous market around the IDA halts",
            title=(
                f"Cross-border trading stops in the {liq} minutes before each auction, and "
                "volume falls to "
                + " and ".join(
                    f"{n.pct(f'analytics.auctions.{a}.energy_before_to_placebo_ratio', 0)} "
                    f"({a.upper()})"
                    for a in names
                )
                + " of its level an hour earlier"
            ),
            subtitle=_subtitle(
                n,
                f"analytics.auctions.{first}.energy_before_mwh",
                "covered contracts of each halt, trades with an ES leg",
            ),
            implication=(
                f"Do not plan execution in the {liq} minutes before IDA gate closure: foreign "
                "counterparties are gone ("
                + ", ".join(
                    f"{a.upper()} cross-border share "
                    f"{n.pct(f'analytics.auctions.{a}.xb_share_before')} against "
                    f"{n.pct(f'analytics.auctions.{a}.placebo_xb_share_before')} an hour earlier"
                    for a in names
                )
                + "), and volume comes back at the reopening ("
                + ", ".join(
                    f"{a.upper()} {n.num(f'analytics.auctions.{a}.energy_after_mwh')} MWh "
                    f"in the first {liq} min"
                    for a in names
                )
                + ")."
            ),
            build=lambda t, s: charts.auction_profile(profile, halt_minutes, liq, t, s),
            rows=[
                row
                for a in names
                for row in (
                    (
                        f"analytics.auctions.{a}.energy_before_mwh",
                        f"{a.upper()}: volume in the {liq} min before the halt, MWh",
                        False,
                    ),
                    (
                        f"analytics.auctions.{a}.placebo_energy_before_mwh",
                        f"{a.upper()}: same window an hour earlier, MWh",
                        False,
                    ),
                    (
                        f"analytics.auctions.{a}.energy_before_to_placebo_ratio",
                        f"{a.upper()}: ratio of the two",
                        True,
                    ),
                    (
                        f"analytics.auctions.{a}.energy_after_mwh",
                        f"{a.upper()}: volume in the {liq} min after the halt, MWh",
                        False,
                    ),
                    (
                        f"analytics.auctions.{a}.xb_share_before",
                        f"{a.upper()}: cross-border share before the halt",
                        True,
                    ),
                    (
                        f"analytics.auctions.{a}.placebo_xb_share_before",
                        f"{a.upper()}: cross-border share an hour earlier",
                        True,
                    ),
                    (
                        f"analytics.auctions.{a}.xb_share_after",
                        f"{a.upper()}: cross-border share after the halt",
                        True,
                    ),
                )
            ],
            notes=[
                "Timing (NEMO Committee, Information Package About Intraday Auction - IDA, "
                "p. 4): SIDC halts cross-border allocation in continuous trading from 20 minutes "
                "before each IDA gate closure for 40 minutes. Final results are published, and "
                "cross-border continuous trading reopens, 20 minutes after gate closure. OMIE's "
                "files show no trade at all in those last 20 minutes (the halt in "
                f"config/markets/{spec.zone.lower()}.yaml).",
                "The cross-border share falls to exactly zero while SIDC has suspended "
                "cross-border allocation, as it must if a blank side is a counterparty outside "
                "MIBEL (reports/qa.md, section 17, checks that reading against OMIE's "
                "published volumes).",
                "Covered contracts: those with a clearing price for the auction. A cancelled "
                "auction publishes none and is left out. The placebo moves both windows "
                f"{cfg.auctions.placebo_offset_minutes} min earlier.",
            ],
        )
    )
    out.append(
        Chart(
            name="auction_convergence",
            section="",
            title=(
                "After the halt the continuous price moves to the auction price: slope "
                + " and ".join(
                    f"{fmt(n.v(f'analytics.auctions.{a}.convergence_slope'), 2)} ({a.upper()})"
                    for a in names
                )
            ),
            subtitle=_subtitle(
                n,
                f"analytics.auctions.{first}.convergence_slope",
                f"contracts traded in the {cfg.auctions.jump_window_minutes} min before and after "
                "the halt. Binned means",
            ),
            implication=(
                "Mark continuous positions to the auction price at the reopening: the clearing "
                "price, public when trading resumes, explains "
                + " and ".join(
                    f"{n.pct(f'analytics.auctions.{a}.convergence_oos_r2', 0)} ({a.upper()})"
                    for a in names
                )
                + " of the jump out of sample, but the pre-halt price can no longer be traded "
                "by then, so this is a valuation rule rather than a free trade."
            ),
            build=lambda t, s: charts.auction_convergence(tables["auction_convergence"], t, s),
            rows=[
                row
                for a in names
                for row in (
                    (
                        f"analytics.auctions.{a}.std_jump_eur_mwh",
                        f"{a.upper()}: std of the jump across the halt, EUR/MWh",
                        False,
                    ),
                    (
                        f"analytics.auctions.{a}.std_placebo_jump_eur_mwh",
                        f"{a.upper()}: std of the placebo jump, EUR/MWh",
                        False,
                    ),
                    (
                        f"analytics.auctions.{a}.jump_std_ratio_to_placebo",
                        f"{a.upper()}: ratio of the two",
                        False,
                    ),
                    (
                        f"analytics.auctions.{a}.mean_abs_gap_before_eur_mwh",
                        f"{a.upper()}: mean abs(IDA - VWAP before), EUR/MWh",
                        False,
                    ),
                    (
                        f"analytics.auctions.{a}.mean_abs_gap_after_eur_mwh",
                        f"{a.upper()}: mean abs(IDA - VWAP after), EUR/MWh",
                        False,
                    ),
                    (
                        f"analytics.auctions.{a}.convergence_slope",
                        f"{a.upper()}: slope of the jump on (IDA - VWAP before)",
                        False,
                    ),
                    (
                        f"analytics.auctions.{a}.convergence_oos_r2",
                        f"{a.upper()}: out-of-sample R² of that forecast",
                        True,
                    ),
                    (
                        f"analytics.auctions.{a}.convergence_hit_rate",
                        f"{a.upper()}: its hit rate",
                        True,
                    ),
                )
            ],
            notes=[
                f"Jump = VWAP in the {cfg.auctions.jump_window_minutes} min after the halt minus "
                f"VWAP in the {cfg.auctions.jump_window_minutes} min before it, "
                "per covered contract "
                "that traded in both windows. Few contracts trade right before the halt, so N "
                "is small (see the notes in results.json).",
                "The slope is descriptive (all data). The forecast is scored out of sample, "
                "walk-forward by month.",
            ],
        )
    )

    # E. Coupling
    iso = "analytics.coupling.share_contracts_isolated"
    blocks = cfg.coupling.hour_blocks

    def direction(label: str) -> str:
        key = f"analytics.coupling.net_import_{label}_mwh_per_hour"
        h0, h1 = blocks[label]
        size = f"{label} hours ({h0:02d}-{h1:02d} h, {fmt(abs(n.v(key)), 0)} MWh per hour)"
        if n.positive(key):
            return f"a net import in {size}"
        if n.negative(key):
            return f"a net export in {size}"
        return f"balanced in {size[:-1]}, interval spans zero)"

    flow_keys = [f"analytics.coupling.net_import_{b}_mwh_per_hour" for b in blocks]
    reverses = any(n.positive(k) for k in flow_keys) and any(n.negative(k) for k in flow_keys)

    out.append(
        Chart(
            name="coupling",
            section="E. Coupling: cross-border share and direction",
            title=(
                f"{n.pct(iso, 0)} of contracts trade almost only inside Iberia and "
                f"{n.pct('analytics.coupling.share_contracts_coupled', 0)} mostly abroad, and "
                + (
                    "the cross-border flow reverses over the day"
                    if reverses
                    else "the cross-border flow shows no reversal over the day"
                )
            ),
            subtitle=_subtitle(
                n, iso, "blank side = counterparty outside MIBEL (reports/qa.md, section 17)"
            ),
            implication=(
                "Continuous cross-border flow is "
                + _and_list([direction(b) for b in blocks])
                + ". This fits leftover cross-border capacity running against the day-ahead "
                "flow, so a desk should expect foreign liquidity only in the direction the "
                "day-ahead left open. Flows are not checked against ENTSO-E data."
            ),
            build=lambda t, s: charts.coupling(
                tables["coupling_histogram"],
                tables["coupling_net_by_hour"],
                (cfg.coupling.isolated_below, cfg.coupling.coupled_from),
                t,
                s,
            ),
            rows=[
                (
                    iso,
                    f"Contracts with cross-border share below {cfg.coupling.isolated_below:g} "
                    "(isolated)",
                    True,
                ),
                ("analytics.coupling.share_contracts_mixed", "Contracts in between (mixed)", True),
                (
                    "analytics.coupling.share_contracts_coupled",
                    f"Contracts with cross-border share {cfg.coupling.coupled_from:g} or more "
                    "(coupled)",
                    True,
                ),
            ]
            + [
                (
                    f"analytics.coupling.net_import_{b}_mwh_per_hour",
                    f"Net import, {b} hours {blocks[b][0]:02d}-{blocks[b][1]:02d}, "
                    "MWh per delivery hour",
                    False,
                )
                for b in blocks
            ]
            + [
                row
                for r in ("isolated", "mixed", "coupled")
                for row in (
                    (
                        f"analytics.coupling.median_abs_id3_gct_minus_da_{r}",
                        f"{r.capitalize()}: median abs(ID3_gct - DA), EUR/MWh",
                        False,
                    ),
                    (
                        f"analytics.coupling.std_5min_change_{r}",
                        f"{r.capitalize()}: std of 5-min VWAP change in the last 3 h, EUR/MWh",
                        False,
                    ),
                )
            ],
            notes=[
                "A trade with one blank side is cross-border: OMIE does not name a "
                "counterparty outside MIBEL. Direction is seen from Iberia: a blank buyer is an "
                "export, a blank seller an import. The reading reproduces OMIE's published "
                "export, import and internal volumes (reports/qa.md, section 17).",
                "The regime of a contract uses its whole session, so it describes the market "
                "after the fact and is not a trading signal. Price behaviour by regime is in "
                "the table below.",
            ],
        )
    )

    # F. Concentration
    edges = cfg.concentration.bucket_edges_minutes
    first_b = f"analytics.concentration.hhi_{edges[0]}_{edges[1]}min"
    last_b = f"analytics.concentration.hhi_{edges[-1]}_plusmin"
    out.append(
        Chart(
            name="concentration",
            section="F. Concentration of agent volume",
            title=(
                f"Volume is least concentrated in the last {edges[1]} minutes before gate closure "
                f"(HHI {n.num(first_b)}) and most concentrated more than "
                f"{edges[-1] // 60} hours out "
                f"(HHI {n.num(last_b)})"
            ),
            subtitle=_subtitle(n, first_b, "Iberian legs only, aggregate index, no agent named"),
            implication=(
                "Early prints come from a narrower set of agents, so they say more about those "
                "agents' positions than about the market's view. Near gate closure volume is "
                "spread widely enough that no single agent sets the price."
            ),
            build=lambda t, s: charts.concentration(tables["concentration"], t, s),
            rows=[
                (
                    f"analytics.concentration.hhi_{lo}_{hi}min",
                    f"HHI, {lo}-{hi} min before gate closure",
                    False,
                )
                for lo, hi in itertools.pairwise(edges)
            ]
            + [(last_b, f"HHI, {edges[-1]}+ min before gate closure", False)],
            notes=[
                "Each Iberian leg credits its energy to its agent. The foreign leg of a "
                "cross-border trade has no agent and is left out. HHI = 10,000 x the sum of "
                "squared agent shares, per delivery day and bucket, then averaged over days.",
            ],
        )
    )
    # G. Fundamentals (only with e·sios forecasts in the store)
    if "analytics.fundamentals.slope_residual_rev" in n.metrics and "fundamentals" in tables:
        out.append(_fundamentals_chart(n, tables, cfg))

    # H. Outside option (only with e·sios imbalance prices in the store)
    if "analytics.outside.mean_short_cost_eur_mwh" in n.metrics and "outside_option" in tables:
        out.append(_outside_chart(n, tables, cfg))
    return out


def render(
    results: Results,
    chart_list: list[Chart],
    cfg: AnalyticsConfig,
    *,
    excluded: list[dt.date],
    generated_on: dt.date,
) -> str:
    n = _Numbers(results)
    w = n.m("analytics.term.share_volume_last_15min_before_gct")
    boot = w.ci
    lines = [
        "# Microstructure analytics (Phase 2)",
        "",
        f"Produced by `gateclosure analytics` on {generated_on}. Every number below is read "
        "from `reports/results.json`. Chart data are in `reports/analytics/*.csv`.",
        "",
        f"- **Window:** complete delivery days {w.window.start} to {w.window.end} "
        f"(N = {w.n:,} days). Days left out by config: {date_list(excluded)}.",
        f"- **Market:** Iberian continuous intraday (SIDC, local NEMO OMIE). Price statistics "
        f"use trades with an {cfg.reference_zone} leg, as OMIE's published {cfg.reference_zone} "
        "prices do. Volume and flow statistics use every trade once.",
        "- **Intervals:** 95% percentile intervals from "
        f"{resampling_text(boot.block_days) if boot else 'a block bootstrap over delivery days'} "
        f"({boot.n_resamples if boot else 'n/a'} resamples, seed "
        f"{boot.seed if boot else 'n/a'}). Fitted models are scored out of sample only, "
        "walk-forward by month.",
        "- **What this cannot show:** OMIE publishes trades, not orders, so nothing here "
        "describes the order book, bid-ask spreads or depth.",
        "",
    ]
    current = ""
    for i, chart in enumerate(chart_list, start=1):
        if chart.section and chart.section != current:
            current = chart.section
            lines += [f"## {chart.section}", ""]
        lines += [
            f"### {i}. {chart.title}",
            "",
            f"![{chart.title}]({FIGURES_DIR}/{chart.name}.png)",
            "",
            f"*{chart.subtitle}*",
            "",
            f"**Trading implication.** {chart.implication}",
            "",
        ]
        rows = [[label, *metric_cells(n.m(key), share=share)] for key, label, share in chart.rows]
        lines += [table(["Statistic", "Value", "95% CI", "N", "Window"], rows), ""]
        lines += [f"- {note}" for note in chart.notes]
        lines.append("")
    lines += [
        "## Settings",
        "",
        "From `config/analytics.yaml`:",
        "",
        table(
            ["Setting", "Value"],
            [
                ["Reference zone for prices", cfg.reference_zone],
                ["15-minute day-ahead from", cfg.da_quarter_hour_start],
                ["Term-structure bucket (min)", cfg.term_structure.bucket_minutes],
                [
                    "ID3 / ID1 windows (min)",
                    f"{cfg.indices.id3_minutes} / {cfg.indices.id1_minutes}",
                ],
                ["Spread threshold (EUR/MWh)", f"{cfg.indices.spread_threshold_eur_mwh:g}"],
                [
                    "Decision times (min before GC)",
                    ", ".join(str(t) for t in cfg.efficiency.taus_minutes),
                ],
                [
                    "VWAP_tau / drift windows (min)",
                    f"{cfg.efficiency.vwap_window_minutes} / {cfg.efficiency.drift_window_minutes}",
                ],
                ["Training months before the first test month", cfg.efficiency.min_train_months],
                ["Halts studied", ", ".join(cfg.auctions.halts)],
                [
                    "Liquidity / jump / placebo windows (min)",
                    f"{cfg.auctions.liquidity_window_minutes} / "
                    f"{cfg.auctions.jump_window_minutes} / "
                    f"{cfg.auctions.placebo_offset_minutes}",
                ],
                [
                    "Coupling regimes (cross-border share)",
                    f"isolated < {cfg.coupling.isolated_below:g} <= mixed < "
                    f"{cfg.coupling.coupled_from:g} <= coupled",
                ],
                [
                    "HHI buckets (min before GC)",
                    ", ".join(str(e) for e in cfg.concentration.bucket_edges_minutes) + "+",
                ],
            ],
        ),
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


def write_report(
    results: Results,
    tables: dict[str, pl.DataFrame],
    cfg: AnalyticsConfig,
    spec: MarketSpec,
    reports_dir: Path,
    *,
    excluded: list[dt.date],
    generated_on: dt.date,
    render_images: bool = True,
) -> list[Chart]:
    chart_list = build_charts(results, tables, cfg, spec)
    if render_images:
        for chart in chart_list:
            fig = chart.build(chart.title, chart.subtitle)
            charts.save_png(
                fig,
                reports_dir / FIGURES_DIR / f"{chart.name}.png",
                width=cfg.charts.width_px,
                height=cfg.charts.height_px,
                scale=cfg.charts.scale,
            )
    markdown = render(results, chart_list, cfg, excluded=excluded, generated_on=generated_on)
    (reports_dir / "analytics.md").write_bytes(markdown.encode("utf-8"))
    return chart_list
