"""Phase 2 analytics: unit tests per module, the no-look-ahead property, and an end-to-end run.

The no-look-ahead rule (the first ground rule) is enforced by truncation invariance: features at
decision time t must not change when every trade at or after t is deleted, altered or added.
"""

import datetime as dt
import json
import shutil
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import plotly.graph_objects as go
import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from polars.testing import assert_frame_equal
from typer.testing import CliRunner

from gateclosure.analytics import auctions, concentration, coupling, efficiency, indices
from gateclosure.analytics import term_structure as ts
from gateclosure.analytics.collect import EFFICIENCY_COLUMNS
from gateclosure.analytics.config import load_analytics_config
from gateclosure.analytics.prepare import contract_calendar, halt_events
from gateclosure.analytics.report import build_charts, gate_closure_lead
from gateclosure.analytics.splits import monthly_splits
from gateclosure.analytics.summary import DayWindow, ratio, skill, slope
from gateclosure.cli import app
from gateclosure.report.results import load_results
from gateclosure.spec import load_market_spec
from gateclosure.stats.bootstrap import (
    BootstrapConfig,
    UndefinedStatisticError,
    bootstrap,
    mean_of_days,
    pooled_quantile,
    std_from_moments,
)
from gateclosure.timeutil import TS_DTYPE
from synthetic_analytics import AGENTS, build_analytics_store, periods, write_imbalance_prices
from synthetic_store import START as SMALL_START
from synthetic_store import build_store

CONFIG = Path(__file__).resolve().parents[1] / "config"
SPEC = load_market_spec("ES", CONFIG)
CFG = load_analytics_config(CONFIG)
MADRID = ZoneInfo("Europe/Madrid")
BOOT = BootstrapConfig(n_resamples=200, level=0.95, seed=11)
MIN = dt.timedelta(minutes=1)
DAY = dt.date(2026, 2, 10)

TRADE_SCHEMA = {
    "delivery_date": pl.Date(),
    "delivery_start_utc": TS_DTYPE,
    "gate_closure_utc": TS_DTYPE,
    "trade_ts_utc": TS_DTYPE,
    "price_eur_mwh": pl.Float64(),
    "energy_mwh": pl.Float64(),
    "buy_area": pl.String(),
    "sell_area": pl.String(),
    "buy_agent": pl.String(),
    "sell_agent": pl.String(),
    "is_cross_border": pl.Boolean(),
    "xb_direction": pl.String(),
}


def local(day: dt.date, hour: int, minute: int = 0) -> dt.datetime:
    """A Madrid wall time as a UTC datetime."""
    return dt.datetime.combine(day, dt.time(hour, minute), MADRID).astimezone(dt.UTC)


def gate_closure(start: dt.datetime) -> dt.datetime:
    """24 hourly rounds: one hour before the start of the delivery hour."""
    return start.replace(minute=0) - dt.timedelta(hours=1)


def trade(start: dt.datetime, at: dt.datetime, price: float, **fields: Any) -> dict[str, Any]:
    return {
        "delivery_date": start.astimezone(MADRID).date(),
        "delivery_start_utc": start,
        "gate_closure_utc": gate_closure(start),
        "trade_ts_utc": at,
        "price_eur_mwh": price,
        "energy_mwh": 1.0,
        "buy_area": "ES",
        "sell_area": "ES",
        "buy_agent": "A",
        "sell_agent": "B",
        "is_cross_border": False,
        "xb_direction": None,
        **fields,
    }


def frame(rows: list[dict[str, Any]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=TRADE_SCHEMA)


def calendar_for(starts: list[dt.datetime], da: float = 50.0) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "delivery_date": [s.astimezone(MADRID).date() for s in starts],
            "delivery_start_utc": starts,
            "gate_closure_utc": [gate_closure(s) for s in starts],
            "hour_local": [s.astimezone(MADRID).hour for s in starts],
            "month": [s.astimezone(MADRID).date().replace(day=1) for s in starts],
            "da_price_eur_mwh": [da] * len(starts),
        },
        schema={
            "delivery_date": pl.Date(),
            "delivery_start_utc": TS_DTYPE,
            "gate_closure_utc": TS_DTYPE,
            "hour_local": pl.Int8(),
            "month": pl.Date(),
            "da_price_eur_mwh": pl.Float64(),
        },
    )


# Shared inputs -------------------------------------------------------------------------------


def test_calendar_takes_gate_closure_from_the_spec_and_the_containing_day_ahead_period() -> None:
    day = dt.date(2025, 6, 15)  # hourly day-ahead regime, summer time
    starts = periods(day)
    cont = pl.DataFrame(
        {"delivery_date": [day] * len(starts), "delivery_start_utc": starts, "period_minutes": 15},
        schema={
            "delivery_date": pl.Date(),
            "delivery_start_utc": TS_DTYPE,
            "period_minutes": pl.Int16(),
        },
    )
    hours = [local(day, h) for h in range(23)]  # the last hour has no day-ahead price
    da = pl.DataFrame(
        {
            "zone": "ES",
            "delivery_start_utc": hours,
            "delivery_end_utc": [h + dt.timedelta(hours=1) for h in hours],
            "price_eur_mwh": [float(h) for h in range(23)],
            "period_minutes": 60,
        },
        schema={
            "zone": pl.String(),
            "delivery_start_utc": TS_DTYPE,
            "delivery_end_utc": TS_DTYPE,
            "price_eur_mwh": pl.Float64(),
            "period_minutes": pl.Int16(),
        },
    )
    cal = contract_calendar(cont, da, [day], SPEC)
    assert cal.height == 96
    row = cal.filter(pl.col("delivery_start_utc") == local(day, 10, 45)).row(0, named=True)
    assert row["gate_closure_utc"] == local(day, 9)
    assert row["hour_local"] == 10
    assert (row["da_price_eur_mwh"], row["da_period_minutes"]) == (10.0, 60)
    lead = (cal["delivery_start_utc"] - cal["gate_closure_utc"]).dt.total_minutes()
    assert (lead.min(), lead.max()) == (60, 105) == gate_closure_lead(SPEC, day)
    assert cal.filter(pl.col("hour_local") == 23)["da_price_eur_mwh"].null_count() == 4


def test_halts_come_from_the_spec_with_the_auction_held_the_day_before_for_ida2() -> None:
    summer, winter = dt.date(2025, 6, 15), dt.date(2026, 1, 15)
    halts = halt_events(SPEC, ("IDA2", "IDA3"), [summer, winter]).sort("delivery_date", "auction")

    def at(*args: int) -> dt.datetime:
        return dt.datetime(*args, tzinfo=dt.UTC)  # type: ignore[misc]

    expected = [
        ("IDA2", summer, at(2025, 6, 14, 20, 0), at(2025, 6, 14, 20, 20)),
        ("IDA3", summer, at(2025, 6, 15, 8, 0), at(2025, 6, 15, 8, 20)),
        ("IDA2", winter, at(2026, 1, 14, 21, 0), at(2026, 1, 14, 21, 20)),
        ("IDA3", winter, at(2026, 1, 15, 9, 0), at(2026, 1, 15, 9, 20)),
    ]
    got = halts.select("auction", "delivery_date", "halt_start_utc", "halt_end_utc").rows()
    assert got == expected


# A. Term structure ---------------------------------------------------------------------------


def test_vwap_changes_pair_only_adjacent_traded_buckets_on_both_clocks() -> None:
    start = local(DAY, 12, 15)  # gate closure 75 minutes before delivery
    gct = gate_closure(start)
    trades = frame(
        [
            trade(start, gct - 1 * MIN, 50.0),
            trade(start, gct - 6 * MIN, 40.0),
            trade(start, gct - 7 * MIN, 44.0, energy_mwh=3.0),
            trade(start, gct - 17 * MIN, 30.0),
        ]
    )
    volume = ts.volume_by_bucket(trades, 5).filter(pl.col("axis") == "gct").sort("bucket")
    assert volume.select("bucket", "trades").rows() == [(0, 1), (1, 2), (3, 1)]
    changes = ts.bucket_vwap_changes(trades, 5).sort("axis")
    # VWAP of bucket 1 is (40 + 3 x 44) / 4 = 43. Bucket 3 has no traded neighbour.
    assert changes.select("axis", "bucket", "change_eur_mwh").rows() == [
        ("delivery", 15, 7.0),
        ("gct", 0, 7.0),
    ]
    moments = ts.change_moments(changes, ["axis"]).sort("axis")
    assert moments.select("n", "sum", "sum_sq", "sum_abs").rows() == [(1, 7.0, 49.0, 7.0)] * 2


# B. Indices ----------------------------------------------------------------------------------


def test_gate_closure_indices_are_defined_where_delivery_relative_id1_is_not() -> None:
    start = local(DAY, 12, 15)
    gct = gate_closure(start)
    trades = frame(
        [
            trade(start, gct - 200 * MIN, 10.0),
            trade(start, gct - 100 * MIN, 20.0),
            trade(start, gct - 30 * MIN, 30.0),
            trade(start, gct, 40.0),  # gate-closure windows include GC itself
        ]
    )
    row = indices.contract_indices(trades, CFG.indices).row(0, named=True)
    assert row["idfull_eur_mwh"] == 25.0
    assert row["id3_gct_eur_mwh"] == 30.0
    assert row["id1_gct_eur_mwh"] == 35.0
    assert row["id3_del_eur_mwh"] == 30.0  # [start - 3 h, start) starts 105 min before GC
    assert row["id1_del_eur_mwh"] is None
    assert row["id1_del_energy_mwh"] == 0.0
    contracts = indices.with_calendar(
        indices.contract_indices(trades, CFG.indices), calendar_for([start], da=26.0)
    )
    assert contracts["id3_gct_minus_da_eur_mwh"].to_list() == [4.0]


# C. Efficiency: no look-ahead ----------------------------------------------------------------

CONTRACTS = [local(DAY, h, 15) for h in range(8, 14)]
HALTS = halt_events(SPEC, ("IDA2", "IDA3"), [DAY])


def random_trades(seed: int) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    rows = []
    for start in CONTRACTS:
        gct = gate_closure(start)
        for left in rng.uniform(0, 420, size=30):
            rows.append(
                trade(
                    start,
                    gct - dt.timedelta(minutes=float(left)),
                    float(rng.normal(60, 15)),
                    energy_mwh=float(rng.choice([0.25, 1.0, 2.5])),
                )
            )
    return frame(rows)


def features(trades: pl.DataFrame, tau: int, *, prefilter: bool = True) -> pl.DataFrame:
    decisions = efficiency.decision_times(calendar_for(CONTRACTS), tau)
    if prefilter:
        past = efficiency.trades_before(trades, decisions)
    else:  # hand every trade over. The function must ignore the future itself
        past = trades.join(
            decisions.select("delivery_start_utc", "decision_utc"), on="delivery_start_utc"
        )
    return efficiency.decision_features(past, decisions, HALTS, CFG.efficiency)


def rewrite_future(trades: pl.DataFrame, tau: int) -> pl.DataFrame:
    """Alter every trade at or after t = GC - tau, and add more of them."""
    t = pl.col("gate_closure_utc") - pl.duration(minutes=tau)
    future = pl.col("trade_ts_utc") >= t
    altered = trades.with_columns(
        pl.when(future)
        .then(500.0 - 3 * pl.col("price_eur_mwh"))
        .otherwise("price_eur_mwh")
        .alias("price_eur_mwh"),
        pl.when(future).then(7 * pl.col("energy_mwh")).otherwise("energy_mwh").alias("energy_mwh"),
    )
    extra = trades.with_columns(
        t.alias("trade_ts_utc"), pl.lit(-400.0).alias("price_eur_mwh")
    )  # exactly at t: still unseen
    return pl.concat([altered, extra])


@settings(max_examples=25)
@given(seed=st.integers(0, 10_000), tau=st.sampled_from(CFG.efficiency.taus_minutes))
def test_features_are_invariant_to_trades_at_or_after_the_decision_time(
    seed: int, tau: int
) -> None:
    trades = random_trades(seed)
    seen = features(trades, tau)
    assert seen.height > 0
    rewritten = rewrite_future(trades, tau)
    assert_frame_equal(features(rewritten, tau), seen)
    assert_frame_equal(features(rewritten, tau, prefilter=False), seen)
    truncated = trades.filter(
        pl.col("trade_ts_utc") < pl.col("gate_closure_utc") - pl.duration(minutes=tau)
    )
    assert_frame_equal(features(truncated, tau), seen)


def test_a_trade_one_microsecond_before_t_is_seen_and_one_at_t_is_not() -> None:
    start = CONTRACTS[0]
    t = gate_closure(start) - 60 * MIN
    base = [trade(start, t - 5 * MIN, 50.0)]
    at_t = features(frame([*base, trade(start, t, 90.0)]), 60)
    before_t = features(frame([*base, trade(start, t - dt.timedelta(microseconds=1), 90.0)]), 60)
    assert at_t["vwap_tau_eur_mwh"].to_list() == [50.0]
    assert before_t["vwap_tau_eur_mwh"].to_list() == [70.0]


def test_target_uses_only_the_unseen_part_of_the_id1_window() -> None:
    start = CONTRACTS[0]
    gct = gate_closure(start)
    trades = frame([trade(start, gct - 45 * MIN, 10.0), trade(start, gct - 10 * MIN, 30.0)])
    for tau, expected in ((30, 30.0), (120, 20.0)):
        decisions = efficiency.decision_times(calendar_for([start]), tau)
        target = efficiency.targets(trades, decisions, CFG.indices.id1_minutes)
        assert target["target_vwap_eur_mwh"].to_list() == [expected]


def monthly_observations(months: int) -> pl.DataFrame:
    rng = np.random.default_rng(5)
    rows = []
    for m in range(months):
        for i in range(60):
            day = dt.date(2026, 1 + m, 1 + i % 28)
            drift = float(rng.normal())
            start = dt.datetime.combine(day, dt.time(i % 24), tzinfo=dt.UTC)
            rows.append(
                {
                    "delivery_date": day,
                    "gate_closure_utc": start - dt.timedelta(hours=1),
                    "decision_utc": start - dt.timedelta(hours=7),
                    "month": day.replace(day=1),
                    "hour_local": i % 24,
                    "drift_eur_mwh": drift,
                    "has_prior": 1.0,
                    "da_gap_eur_mwh": float(rng.normal()),
                    "log_energy_so_far": float(rng.uniform(0, 3)),
                    "halt_ahead": float(i % 2),
                    "y_eur_mwh": -0.3 * drift + float(rng.normal(0, 0.1)),
                }
            )
    return pl.DataFrame(rows)


def test_walk_forward_predicts_each_month_from_earlier_months_only() -> None:
    obs = monthly_observations(4)
    predicted = efficiency.walk_forward(obs, min_train_months=2)
    months = sorted(predicted["month"].unique().to_list())
    assert months == [dt.date(2026, 3, 1), dt.date(2026, 4, 1)]
    # Scrambling April must leave March's forecasts untouched.
    scrambled = obs.with_columns(
        pl.when(pl.col("month") == dt.date(2026, 4, 1))
        .then(pl.col("y_eur_mwh") * -50 + 1_000)
        .otherwise("y_eur_mwh")
    )
    march = pl.col("month") == dt.date(2026, 3, 1)
    assert_frame_equal(efficiency.walk_forward(scrambled, 2).filter(march), predicted.filter(march))
    mean_only = efficiency.walk_forward(obs, 2, intercept_only=True).filter(march)
    jan_feb = obs.filter(pl.col("month") < dt.date(2026, 3, 1))["y_eur_mwh"].mean()
    assert mean_only["y_hat_eur_mwh"].to_numpy() == pytest.approx(jan_feb)
    scores = efficiency.daily_scores(predicted)
    assert scores["sse_model"].sum() < scores["sse_zero"].sum()


def test_walk_forward_with_too_few_months_predicts_nothing() -> None:
    predicted = efficiency.walk_forward(monthly_observations(2), min_train_months=2)
    assert predicted.is_empty()
    assert "y_hat_eur_mwh" in predicted.columns


# D. Auctions ---------------------------------------------------------------------------------


def test_auction_windows_jump_gaps_and_placebo() -> None:
    halt = halt_events(SPEC, ("IDA3",), [DAY])
    s, e = halt.row(0, named=True)["halt_start_utc"], halt.row(0, named=True)["halt_end_utc"]
    start = local(DAY, 14)
    ida = pl.DataFrame(
        {
            "auction": "IDA3",
            "delivery_date": DAY,
            "delivery_start_utc": start,
            "zone": "ES",
            "price_eur_mwh": 80.0,
        },
        schema={
            "auction": pl.String(),
            "delivery_date": pl.Date(),
            "delivery_start_utc": TS_DTYPE,
            "zone": pl.String(),
            "price_eur_mwh": pl.Float64(),
        },
    )
    covered = auctions.covered_contracts(halt, ida, "ES")
    xb_import = {"is_cross_border": True, "xb_direction": "import", "sell_area": None}
    trades = frame(
        [
            trade(start, s - 5 * MIN, 60.0),
            trade(start, s - 15 * MIN, 55.0, **xb_import),
            trade(start, e + 2 * MIN, 78.0, energy_mwh=2.0),
            trade(start, e + 12 * MIN, 90.0),
            trade(start, s - 65 * MIN, 50.0),  # placebo "before"
            trade(start, e - 57 * MIN, 52.0),  # placebo "after"
        ]
    )
    row = auctions.contract_windows(trades, covered, CFG.auctions).row(0, named=True)
    assert (row["vwap_before_eur_mwh"], row["vwap_after_eur_mwh"]) == (60.0, 78.0)
    assert row["jump_eur_mwh"] == 18.0
    assert (row["gap_before_eur_mwh"], row["gap_after_eur_mwh"]) == (20.0, 2.0)
    assert (row["energy_before_mwh"], row["xb_energy_before_mwh"]) == (2.0, 1.0)
    assert row["energy_after_mwh"] == 3.0
    assert (row["placebo_jump_eur_mwh"], row["placebo_energy_before_mwh"]) == (2.0, 1.0)
    assert row["trades_in_halt"] == 0
    profile = auctions.minute_profile(trades, covered, CFG.auctions).sort("minute")
    assert profile.select("side", "minute", "xb_energy_mwh").rows() == [
        ("before", -15, 1.0),
        ("before", -5, 0.0),
        ("after", 2, 0.0),
        ("after", 12, 0.0),
    ]


def test_convergence_slope_is_recovered_out_of_sample() -> None:
    rng = np.random.default_rng(9)
    gap = rng.normal(0, 20, size=400)
    months = [dt.date(2026, 1 + i % 4, 1) for i in range(400)]
    contracts = pl.DataFrame(
        {
            "auction": "IDA2",
            "delivery_date": months,
            "month": months,
            "gap_before_eur_mwh": gap,
            "jump_eur_mwh": 0.8 * gap + rng.normal(0, 2, size=400),
        }
    )
    predicted = auctions.convergence_walk_forward(contracts, min_train_months=2)
    assert sorted(predicted["delivery_date"].unique().to_list()) == months[2:4]
    assert predicted["slope"].to_numpy() == pytest.approx(0.8, abs=0.05)


# E. Coupling and F. Concentration ------------------------------------------------------------


def test_regimes_and_net_direction() -> None:
    a, b, c = (local(DAY, h) for h in (10, 11, 12))
    export = {"is_cross_border": True, "xb_direction": "export", "buy_area": None}
    imp = {"is_cross_border": True, "xb_direction": "import", "sell_area": None}
    trades = frame(
        [
            trade(a, a - 2 * MIN, 50.0),
            trade(a, a - 3 * MIN, 50.0, **imp),
            trade(a, a - 4 * MIN, 50.0, energy_mwh=2.0, **export),
            trade(b, b - 2 * MIN, 50.0, energy_mwh=19.0),
            trade(b, b - 3 * MIN, 50.0, **imp),
            trade(c, c - 2 * MIN, 50.0, energy_mwh=4.0),
        ]
    )
    flows = coupling.contract_flows(trades)
    classified = coupling.classify(flows, calendar_for([a, b, c]), CFG.coupling)
    rows = classified.sort("delivery_start_utc").select("xb_share", "regime", "net_import_mwh")
    assert rows.rows() == [(0.75, "coupled", -1.0), (0.05, "mixed", 1.0), (0.0, "isolated", 0.0)]


def test_hhi_credits_each_iberian_leg_and_skips_the_foreign_one() -> None:
    start = local(DAY, 14)
    gct = gate_closure(start)
    trades = frame(
        [
            trade(start, gct - 5 * MIN, 50.0, buy_agent="A", sell_agent="A"),
            trade(start, gct - 20 * MIN, 50.0, buy_agent="A", sell_agent="B"),
            trade(start, gct - 40 * MIN, 50.0, buy_agent=None, buy_area=None, sell_agent="A"),
            trade(start, gct - 45 * MIN, 50.0, buy_agent="B", sell_agent="C"),
            trade(start, gct - 600 * MIN, 50.0, buy_agent="A", sell_agent="B"),
        ]
    )
    edges = CFG.concentration.bucket_edges_minutes
    assert concentration.bucket_labels(edges)[-1] == "480+"
    hhi = {r["bucket"]: r for r in concentration.daily_hhi(trades, edges).iter_rows(named=True)}
    assert hhi["0-15"]["hhi"] == pytest.approx(10_000)
    assert hhi["15-30"]["hhi"] == pytest.approx(5_000)
    assert (hhi["30-60"]["hhi"], hhi["30-60"]["agents"]) == (pytest.approx(10_000 / 3), 3)
    assert hhi["480+"]["hhi"] == pytest.approx(5_000)
    assert "agent" not in concentration.daily_hhi(trades, edges).columns


# Statistics ----------------------------------------------------------------------------------


def test_pooled_helpers_match_numpy_on_unit_weights() -> None:
    rng = np.random.default_rng(1)
    values = rng.normal(size=500)
    days = rng.integers(0, 20, size=500)
    ones = np.ones((1, 20))
    for q in (0.01, 0.5, 0.99):
        got = pooled_quantile(values, days, q)(ones)[0]
        assert got == np.quantile(values, q, method="inverted_cdf")
    count = np.bincount(days, minlength=20).astype(float)
    total = np.bincount(days, weights=values, minlength=20)
    total_sq = np.bincount(days, weights=values**2, minlength=20)
    assert std_from_moments(count, total, total_sq)(ones)[0] == pytest.approx(values.std())


def test_skill_slope_and_ratio_statistics() -> None:
    w = np.ones((1, 3))
    loss = np.array([1.0, 2.0, 3.0])
    assert skill(loss, loss)(w)[0] == 0.0
    assert skill(loss / 2, loss)(w)[0] == pytest.approx(0.5)
    x = np.array([1.0, 2.0, 3.0])
    y = 2 * x + 1
    n = np.ones(3)
    assert slope(n, x, y, x * y, x * x)(w)[0] == pytest.approx(2.0)
    assert ratio(mean_of_days(y), mean_of_days(x))(w)[0] == pytest.approx(15 / 6)


def test_day_window_metrics_carry_n_window_and_a_day_block_interval() -> None:
    days = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(30)]
    d = DayWindow(days, BOOT)
    per_day = pl.DataFrame({"delivery_date": days[::2], "energy_mwh": [2.0] * 15})
    (energy,) = d.sums(per_day, "energy_mwh")
    assert energy.sum() == 30.0
    assert energy.shape == (30,)
    metric = d.metric(mean_of_days(energy), unit="MWh per day")
    assert metric.value == pytest.approx(1.0)
    assert (metric.n, metric.window.start, metric.window.end) == (30, days[0], days[-1])
    assert metric.ci is not None
    assert metric.ci.low < 1.0 < metric.ci.high
    assert metric.ci.method == "block_bootstrap_by_delivery_day"


def test_undefined_statistics_are_refused_not_published() -> None:
    zeros = np.zeros(10)
    with pytest.raises(UndefinedStatisticError):
        bootstrap(lambda w: (w @ zeros) / (w @ zeros), 10, BOOT)
    with pytest.raises(UndefinedStatisticError):
        DayWindow([], BOOT)


# End to end ----------------------------------------------------------------------------------

FIRST, LAST = dt.date(2026, 1, 1), dt.date(2026, 3, 31)  # includes the March DST change


def _config(tmp: Path, store: Path, start: dt.date) -> Path:
    config = tmp / "config"
    shutil.copytree(CONFIG, config)
    (config / "data.yaml").write_text(
        f"store_start: {start}\nbacktest_start: {start}\n"
        f"raw_dir: '{tmp / 'raw'}'\nstore_dir: '{store}'\n",
        encoding="utf-8",
    )
    (config / "stats.yaml").write_text(
        "bootstrap:\n  n_resamples: 200\n  level: 0.95\n  seed: 3\n", encoding="utf-8"
    )
    return config


def _seed_results(reports: Path) -> None:
    stale = {
        "value": 1.0,
        "unit": "x",
        "n": 1,
        "n_counts": "days",
        "window": {"start": "2026-01-01", "end": "2026-01-01"},
    }
    reports.mkdir(parents=True)
    (reports / "results.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "phases": {},
                "metrics": {"market.kept": stale, "analytics.stale": stale},
            }
        ),
        encoding="utf-8",
    )


# Constant published imbalance prices far outside the synthetic price range, so every cost of
# the outside option has a known sign and the two costs add up to exactly their gap.
IMBALANCE_LONG, IMBALANCE_SHORT = -1000.0, 1000.0


@pytest.fixture(scope="module")
def analytics_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("analytics")
    build_analytics_store(root / "store", SPEC, FIRST, LAST)
    write_imbalance_prices(root / "store", FIRST, LAST, IMBALANCE_LONG, IMBALANCE_SHORT)
    config = _config(root, root / "store", FIRST)
    reports = root / "reports"
    _seed_results(reports)
    outcome = CliRunner().invoke(
        app,
        ["analytics", "--config-dir", str(config), "--reports-dir", str(reports), "--no-images"],
    )
    assert outcome.exit_code == 0, outcome.output
    return reports


def test_cli_writes_the_report_tables_and_metrics(analytics_run: Path) -> None:
    md = (analytics_run / "analytics.md").read_text(encoding="utf-8")
    # Eight sections plus H (imbalance prices in the store). G needs forecasts, absent here.
    assert md.count("![") == 9
    assert md.count("**Trading implication.**") == 9
    assert md.count("· N = ") == 9
    assert "## H. The outside option" in md
    assert "## G." not in md
    assert md.endswith("\n")
    assert not md.endswith("\n\n")
    assert "nan" not in md.lower().replace("financ", "")
    tables = sorted(p.stem for p in (analytics_run / "analytics").glob("*.csv"))
    assert "efficiency" in tables
    assert "concentration" in tables
    metrics = json.loads((analytics_run / "results.json").read_text(encoding="utf-8"))["metrics"]
    assert "market.kept" in metrics
    assert "analytics.stale" not in metrics
    published = {k: m for k, m in metrics.items() if k.startswith("analytics.")}
    assert len(published) > 80
    for key, m in published.items():
        assert m["n"] >= 1, key
        assert m["window"]["start"] <= m["window"]["end"], key
        if m.get("ci") is not None:
            assert m["ci"]["method"] == "block_bootstrap_by_delivery_day", key


def test_no_agent_code_leaves_the_store(analytics_run: Path) -> None:
    outputs = [analytics_run / "analytics.md", analytics_run / "results.json"]
    outputs += sorted((analytics_run / "analytics").glob("*.csv"))
    for path in outputs:
        text = path.read_text(encoding="utf-8")
        assert not any(code in text for code in AGENTS), path.name


def test_the_pipeline_sees_the_halts_where_the_synthetic_market_put_them(
    analytics_run: Path,
) -> None:
    m = json.loads((analytics_run / "results.json").read_text(encoding="utf-8"))["metrics"]
    for auction in ("ida2", "ida3"):
        assert m[f"analytics.auctions.{auction}.xb_share_before"]["value"] == 0.0
        assert m[f"analytics.auctions.{auction}.xb_share_after"]["value"] > 0.2
    assert m["analytics.indices.coverage_id1_del"]["value"] == 0.0
    assert m["analytics.indices.coverage_id3_gct"]["value"] > 0.9
    assert m["analytics.term.share_volume_last_60min_before_delivery"]["value"] == 0.0
    assert m["analytics.efficiency.oos_r2_tau_60min"]["window"]["start"] == "2026-03-01"


def test_the_outside_option_reads_published_prices_with_the_right_signs(
    analytics_run: Path,
) -> None:
    m = json.loads((analytics_run / "results.json").read_text(encoding="utf-8"))["metrics"]
    p = "analytics.outside."
    gap = IMBALANCE_SHORT - IMBALANCE_LONG
    assert m[p + "mean_dual_spread_eur_mwh"]["value"] == pytest.approx(gap)
    assert m[p + "share_single_price"]["value"] == 0.0
    # Late prices sit far inside (-1000, 1000): staying open never beats closing late.
    assert m[p + "share_short_cheaper"]["value"] == 0.0
    assert m[p + "share_long_better"]["value"] == 0.0
    short, long_ = m[p + "mean_short_cost_eur_mwh"], m[p + "mean_long_cost_eur_mwh"]
    assert short["value"] + long_["value"] == pytest.approx(gap)
    assert m[p + "p05_short_cost_eur_mwh"]["value"] <= m[p + "p95_short_cost_eur_mwh"]["value"]
    assert short["n"] == (LAST - FIRST).days + 1
    assert short["ci"]["method"] == "block_bootstrap_by_delivery_day"
    table = pl.read_csv(analytics_run / "analytics" / "outside_option.csv")
    assert sorted(table.get_column("hour_local").to_list()) == list(range(24))
    assert (table.get_column("contracts") > 0).all()


def test_every_chart_builds_a_figure_without_a_browser(analytics_run: Path) -> None:
    tables = {
        p.stem: pl.read_csv(p, try_parse_dates=True)
        for p in (analytics_run / "analytics").glob("*.csv")
    }
    charts = build_charts(load_results(analytics_run / "results.json"), tables, CFG, SPEC)
    assert len(charts) == 9
    for chart in charts:
        figure = chart.build(chart.title, chart.subtitle)
        assert isinstance(figure, go.Figure), chart.name
        assert figure.data, chart.name
        assert chart.implication.endswith(".")


def test_a_store_too_small_for_the_statistics_fails_with_a_message(tmp_path: Path) -> None:
    store = build_store(tmp_path)
    config = _config(tmp_path, store, SMALL_START)
    reports = tmp_path / "reports"
    _seed_results(reports)
    before = (reports / "results.json").read_bytes()
    outcome = CliRunner().invoke(
        app,
        ["analytics", "--config-dir", str(config), "--reports-dir", str(reports), "--no-images"],
    )
    assert outcome.exit_code == 1
    assert "not enough data" in outcome.output
    assert (reports / "results.json").read_bytes() == before
    assert not (reports / "analytics.md").exists()


# Walk-forward splits -------------------------------------------------------------------------


def _late_trade_forecast(late_price: float) -> float:
    """Forecast at 17:00 local on April 30 for May 1 00:00, with one April 30 23:00 trade at
    21:30 priced `late_price`. That contract is still open when the May forecast is made."""
    cfg = load_analytics_config(CONFIG)
    tz = ZoneInfo("Europe/Madrid")
    minute = dt.timedelta(minutes=1)
    contracts, trades = [], []
    for date, hour, da, target in [
        ("2026-03-14", 0, 40.0, 40.0),
        ("2026-03-15", 23, 40.0, 40.0),
        ("2026-04-30", 23, 50.0, late_price),
        ("2026-05-01", 0, 50.0, 40.0),
    ]:
        day = dt.date.fromisoformat(date)
        start = dt.datetime.combine(day, dt.time(hour), tzinfo=tz).astimezone(dt.UTC)
        gate = start - 60 * minute
        contracts.append((day, start, gate, hour, day.replace(day=1), da))
        trades += [(start, gate, gate - 361 * minute, 40.0, 1.0)]
        trades += [(start, gate, gate - 30 * minute, target, 1.0)]
    cal = pl.DataFrame(
        contracts,
        orient="row",
        schema=[
            "delivery_date",
            "delivery_start_utc",
            "gate_closure_utc",
            "hour_local",
            "month",
            "da_price_eur_mwh",
        ],
    )
    frame = pl.DataFrame(
        trades,
        orient="row",
        schema=[
            "delivery_start_utc",
            "gate_closure_utc",
            "trade_ts_utc",
            "price_eur_mwh",
            "energy_mwh",
        ],
    )
    times = efficiency.decision_times(cal, 360)
    halts = halt_events(SPEC, cfg.auctions.halts, cal["delivery_date"].to_list())
    features = efficiency.decision_features(
        efficiency.trades_before(frame, times), times, halts, cfg.efficiency
    )
    labels = efficiency.targets(frame, times, cfg.indices.id1_minutes)
    obs = efficiency.observations(features, labels).select(EFFICIENCY_COLUMNS)
    out = efficiency.walk_forward(obs, cfg.efficiency.min_train_months)
    return float(out["y_hat_eur_mwh"].item())


def test_a_forecast_ignores_contracts_still_open_when_it_is_made() -> None:
    assert _late_trade_forecast(40.0) == pytest.approx(_late_trade_forecast(60.0))


def test_monthly_splits_leave_out_rows_known_after_the_first_test_decision() -> None:
    def at(month: int, day: int, hour: int) -> dt.datetime:
        return dt.datetime(2026, month, day, hour, tzinfo=dt.UTC)

    # Row 2 (April) is still open when May's first decision is made, so May never trains on it.
    # Row 4 is May's first decision. It has no target, but it still sets the cutoff: whether
    # it gets one depends on trades after the decision.
    obs = pl.DataFrame(
        {
            "month": [dt.date(2026, m, 1) for m in (3, 4, 4, 5, 5)],
            "decided": [at(3, 1, 0), at(4, 1, 0), at(4, 30, 15), at(4, 30, 16), at(4, 30, 14)],
            "known": [at(3, 1, 5), at(4, 1, 5), at(4, 30, 15), at(5, 1, 0), at(4, 30, 23)],
            "y": [1.0, 2.0, 3.0, 4.0, None],
            "row": [0, 1, 2, 3, 4],
        }
    )
    splits = {
        month: (train.get_column("row").to_list(), test.get_column("row").to_list())
        for month, train, test in monthly_splits(
            obs, 1, decided="decided", known="known", scored="y"
        )
    }
    assert splits == {dt.date(2026, 4, 1): ([0], [1, 2]), dt.date(2026, 5, 1): ([0, 1], [3])}


def _forecast_with_unscored_neighbour(*, late_print: bool) -> float:
    """Forecast at 18:00 Madrid on 30 April for delivery at 01:00 on 1 May. Only the
    midnight contract's 22:30 print, after that decision, differs between the two runs."""
    spec = load_market_spec("ES")
    cfg = load_analytics_config()
    madrid = ZoneInfo("Europe/Madrid")
    minute = dt.timedelta(minutes=1)
    contracts, tape = [], []
    for date, hour, da, target in [
        ("2026-03-14", 1, 40.0, 40.0),
        ("2026-03-15", 18, 40.0, 40.0),
        ("2026-04-02", 18, 40.0, 40.0),
        ("2026-04-30", 18, 50.0, 60.0),
        ("2026-05-01", 0, 50.0, 40.0),
        ("2026-05-01", 1, 50.0, 40.0),
    ]:
        day = dt.date.fromisoformat(date)
        start = dt.datetime.combine(day, dt.time(hour), tzinfo=madrid).astimezone(dt.UTC)
        gate = start - 60 * minute
        contracts.append((day, start, gate, hour, day.replace(day=1), da))
        tape.append((start, gate, gate - 361 * minute, 40.0, 1.0))
        if hour != 0 or late_print:
            tape.append((start, gate, gate - 30 * minute, target, 1.0))
    cal = pl.DataFrame(
        contracts,
        orient="row",
        schema=[
            "delivery_date",
            "delivery_start_utc",
            "gate_closure_utc",
            "hour_local",
            "month",
            "da_price_eur_mwh",
        ],
    )
    trades = pl.DataFrame(
        tape,
        orient="row",
        schema=[
            "delivery_start_utc",
            "gate_closure_utc",
            "trade_ts_utc",
            "price_eur_mwh",
            "energy_mwh",
        ],
    )
    times = efficiency.decision_times(cal, 360)
    halts = halt_events(spec, cfg.auctions.halts, cal["delivery_date"].to_list())
    features = efficiency.decision_features(
        efficiency.trades_before(trades, times), times, halts, cfg.efficiency
    )
    targets = efficiency.targets(trades, times, cfg.indices.id1_minutes)
    obs = efficiency.observations(features, targets).select(EFFICIENCY_COLUMNS)
    forecasts = efficiency.walk_forward(obs, cfg.efficiency.min_train_months)
    return float(forecasts.filter(pl.col("hour_local") == 1)["y_hat_eur_mwh"].item())


def test_a_later_trade_cannot_move_the_monthly_training_cutoff() -> None:
    assert _forecast_with_unscored_neighbour(late_print=False) == pytest.approx(
        _forecast_with_unscored_neighbour(late_print=True), abs=1e-8
    )
