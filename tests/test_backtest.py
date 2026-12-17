"""Phase 3: battery LP, fill models, replay state, no look-ahead, accounting, end to end."""

import dataclasses
import datetime as dt
import json
import re
import shutil
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError
from typer.testing import CliRunner

from gateclosure.cli import app
from gateclosure.execution.estimators import ALL_BUCKETS, daily_cost_stats, fallback_tables
from gateclosure.execution.fills import BUY, SELL, Order, execute, fill_m0, fill_m1, fill_m2
from gateclosure.replay.day import US_PER_MINUTE, DayInput
from gateclosure.replay.state import MarketState, bucket_index, decision_steps, market_state
from gateclosure.spec import load_market_spec
from gateclosure.store import AUCTION_FILES
from gateclosure.strategy.bess_lp import BessLp
from gateclosure.strategy.config import (
    AssetConfig,
    BacktestConfig,
    CostConfig,
    load_asset_config,
    load_backtest_config,
)
from gateclosure.strategy.report import (
    README_BEGIN,
    README_END,
    assumptions_table,
    auction_gap_text,
    inject_readme,
)
from gateclosure.strategy.rolling import DayResult, decide, new_lp, run_variant
from gateclosure.strategy.run import auction_gaps
from gateclosure.strategy.runner import (
    BENCHMARKS,
    benchmarks,
    run_days,
    select_benchmarks,
    sensitivity_variants,
)
from synthetic_analytics import AGENTS, build_analytics_store, write_imbalance_prices
from synthetic_day import EDGES, synthetic_day

CONFIG = Path(__file__).resolve().parents[1] / "config"
CFG = load_backtest_config(CONFIG)
ASSET = load_asset_config(CONFIG, CFG.asset)
SPEC = load_market_spec("ES", CONFIG)
TOL = 1e-6


def state_of(day: DayInput, cfg: BacktestConfig = CFG, step: int = 15) -> MarketState:
    return market_state(
        day,
        decision_steps(day, step),
        step_minutes=step,
        vwap_window_minutes=cfg.mark.vwap_window_minutes,
        roll_window_minutes=cfg.costs.roll_window_minutes,
        roll_min_pairs=cfg.costs.roll_min_pairs,
        sigma_min_changes=cfg.costs.sigma_min_changes,
    )


@pytest.fixture(scope="module")
def day() -> DayInput:
    return synthetic_day()


@pytest.fixture(scope="module")
def runs(day: DayInput) -> dict[str, DayResult]:
    state = state_of(day)
    out = {}
    for name, variant in benchmarks(ASSET, CFG).items():
        out[name] = run_variant(
            day, variant, CFG, state if variant.kind == "continuous" else None, keep_records=True
        )
    return out


# Battery LP ----------------------------------------------------------------------------------

K = 16
prices = st.lists(st.floats(-150, 400, allow_nan=False), min_size=K, max_size=K)


def lp_of(asset: AssetConfig, degradation: float = 4.0) -> BessLp:
    return BessLp(
        asset,
        K,
        0.25,
        degradation_eur_per_mwh=degradation,
        imbalance_penalty_eur_mwh=1e4,
        terminal_penalty_eur_mwh=1e3,
    )


def check_physics(asset: AssetConfig, plan: Any, position: np.ndarray, dt_h: float) -> None:
    eta = asset.one_way_efficiency
    e = asset.energy_mwh
    soc = np.concatenate([[asset.initial_soc_share * e], plan.soc_mwh])
    assert (plan.soc_mwh >= asset.soc_min_share * e - TOL).all()
    assert (plan.soc_mwh <= asset.soc_max_share * e + TOL).all()
    # Within a quarter-hour the battery may switch direction, never exceed its power in total.
    assert (plan.charge_mw + plan.discharge_mw <= asset.power_mw + TOL).all()
    assert (plan.charge_mw >= -TOL).all()
    assert (plan.charge_mw <= asset.power_mw + TOL).all()
    assert (plan.discharge_mw >= -TOL).all()
    assert (plan.discharge_mw <= asset.power_mw + TOL).all()
    drawn = (plan.discharge_mw * dt_h / eta).sum()
    assert drawn <= asset.max_cycles_per_day * e + TOL
    np.testing.assert_allclose(
        np.diff(soc), eta * dt_h * plan.charge_mw - dt_h * plan.discharge_mw / eta, atol=TOL
    )
    delivered = dt_h * (plan.discharge_mw - plan.charge_mw)
    traded = position + plan.sell_mwh - plan.buy_mwh
    np.testing.assert_allclose(delivered - traded, plan.long_mwh - plan.short_mwh, atol=TOL)


@settings(max_examples=60, deadline=None)
@given(
    da=prices,
    position=st.lists(st.floats(-6, 6, allow_nan=False), min_size=K, max_size=K),
    open_mask=st.lists(st.booleans(), min_size=K, max_size=K),
    cycles=st.sampled_from([0.5, 1.0, 2.0]),
)
def test_plans_keep_soc_power_and_cycle_limits(
    da: list[float], position: list[float], open_mask: list[bool], cycles: float
) -> None:
    asset = ASSET.model_copy(update={"max_cycles_per_day": cycles})
    lp = lp_of(asset)
    pos = np.asarray(position)
    limit = np.where(np.asarray(open_mask), 10.0, 0.0)
    p = np.asarray(da)
    plan = lp.solve(position_mwh=pos, buy_price=p + 1, sell_price=p - 1, trade_limit_mwh=limit)
    check_physics(asset, plan, pos, 0.25)
    assert (plan.buy_mwh <= limit + TOL).all()
    assert (plan.sell_mwh <= limit + TOL).all()


@settings(max_examples=30, deadline=None)
@given(da=prices)
def test_a_schedule_the_battery_planned_dispatches_without_imbalance(da: list[float]) -> None:
    lp = lp_of(ASSET)
    p = np.asarray(da)
    plan = lp.solve(
        position_mwh=np.zeros(K), buy_price=p, sell_price=p, trade_limit_mwh=np.full(K, 10.0)
    )
    assert plan.soc_mwh[-1] == pytest.approx(ASSET.terminal_soc_share * ASSET.energy_mwh, abs=TOL)
    dispatch = lp.dispatch(plan.sell_mwh - plan.buy_mwh)
    assert dispatch.long_mwh.sum() + dispatch.short_mwh.sum() == pytest.approx(0.0, abs=1e-6)


def test_an_impossible_position_is_absorbed_as_imbalance_not_a_soc_breach() -> None:
    lp = lp_of(ASSET)
    position = np.full(K, 5.0)  # sell 20 MW for four hours: far beyond the battery
    plan = lp.dispatch(position)
    check_physics(ASSET, plan, position, 0.25)
    assert plan.short_mwh.sum() > 50


# Fill models ---------------------------------------------------------------------------------

fill_windows = st.lists(
    st.tuples(st.floats(-50, 300, allow_nan=False), st.floats(0.05, 5, allow_nan=False)),
    min_size=0,
    max_size=40,
)
orders = st.builds(
    Order,
    contract=st.just(0),
    side=st.sampled_from([BUY, SELL]),
    qty_mwh=st.floats(0.025, 20, allow_nan=False),
    mark=st.floats(-50, 300, allow_nan=False),
    half_spread=st.floats(0, 5, allow_nan=False),
    sigma=st.floats(0, 10, allow_nan=False),
    minutes_to_gct=st.floats(0, 600, allow_nan=False),
)


def split(window: list[tuple[float, float]]) -> tuple[np.ndarray, np.ndarray]:
    if not window:
        return np.zeros(0), np.zeros(0)
    p, e = zip(*window, strict=True)
    return np.asarray(p), np.asarray(e)


@settings(max_examples=200, deadline=None)
@given(order=orders, window=fill_windows, cap=st.sampled_from([0.05, 0.1, 0.25]))
def test_m2_fills_only_against_prints_through_the_limit(
    order: Order, window: list[tuple[float, float]], cap: float
) -> None:
    p, e = split(window)
    fill = fill_m2(order, p, e, cap)
    limit = order.mark - order.side * order.half_spread
    through = p < limit if order.side == BUY else p > limit
    if not through.any():
        assert fill.qty_mwh == 0
    else:
        assert fill.qty_mwh <= cap * e[through].sum() + 1e-12
        assert fill.qty_mwh <= order.qty_mwh
        assert fill.price == limit


@settings(max_examples=200, deadline=None)
@given(order=orders, window=fill_windows, cap=st.sampled_from([0.05, 0.1, 0.25]))
def test_m1_fills_at_most_the_participation_cap_and_pays_the_spread(
    order: Order, window: list[tuple[float, float]], cap: float
) -> None:
    _p, e = split(window)
    fill = fill_m1(order, e, cap, kappa=1.0)
    volume = e.sum()
    assert fill.qty_mwh <= cap * volume + 1e-12
    if volume == 0:
        assert fill.qty_mwh == 0
    else:
        worse = order.side * (fill.price - order.mark)
        assert worse >= order.half_spread - 1e-9


@settings(max_examples=200, deadline=None)
@given(order=orders, energies=st.lists(st.floats(0.05, 5), min_size=1, max_size=30))
def test_m0_beats_m1_on_the_same_order_in_a_flat_market(
    order: Order, energies: list[float]
) -> None:
    e = np.asarray(energies)
    p = np.full(e.size, order.mark)  # every print at the mark
    m0, m1 = fill_m0(order, p, e), fill_m1(order, e, 0.1, kappa=1.0)

    def value(fill: Any) -> float:  # marked at the mark, before fees
        return 0.0 if fill.qty_mwh == 0 else order.side * (order.mark - fill.price) * fill.qty_mwh

    assert value(m0) >= value(m1) - 1e-9
    assert m0.qty_mwh == order.qty_mwh


def test_m3_is_passive_until_the_switch_then_aggressive() -> None:
    p, e = np.array([49.0, 51.0]), np.array([1.0, 1.0])
    base = Order(0, BUY, 1.0, mark=50.0, half_spread=0.5, sigma=1.0, minutes_to_gct=45.0)
    kw = {"cap": 0.1, "kappa": 1.0, "switch_minutes": 30.0}
    assert execute("M3", base, p, e, **kw).model == "M2"
    late = dataclasses.replace(base, minutes_to_gct=20.0)
    assert execute("M3", late, p, e, **kw).model == "M1"
    with pytest.raises(ValueError, match="unknown fill model"):
        execute("M9", base, p, e, **kw)


# Market state --------------------------------------------------------------------------------


def test_the_mark_falls_back_from_vwap_to_last_trade_to_day_ahead(day: DayInput) -> None:
    state = state_of(day)
    j = 5
    ts = day.trade_ts_us[day.contract_trades(j)]
    p = day.trade_price[day.contract_trades(j)]
    e = day.trade_energy[day.contract_trades(j)]
    for s, t in enumerate(state.steps_us):
        recent = (ts >= t - 15 * US_PER_MINUTE) & (ts < t)
        before = ts < t
        if recent.any():
            expected = (p[recent] * e[recent]).sum() / e[recent].sum()
        elif before.any():
            expected = p[before][-1]
        else:
            expected = day.da_price[j]
            assert state.mark_age_min[s, j] == np.inf
        assert state.mark[s, j] == pytest.approx(expected)


def test_roll_recovers_the_half_spread_of_a_bouncing_tape() -> None:
    bouncy = synthetic_day(seed=3, n_contracts=4, trades_per_contract=2000, half_spread=1.5)
    state = state_of(bouncy)
    live = state.roll_defined & (state.minutes_to_gct > 0)
    assert live.sum() > 20
    # The mid also moves, so Roll is biased but must land near the true 1.5.
    assert np.median(state.half_spread[live]) == pytest.approx(1.5, rel=0.35)


def test_fill_windows_run_from_the_decision_to_just_before_the_next(day: DayInput) -> None:
    tied = _with_trades_at_steps(day)
    state = state_of(tied)
    for s in range(0, state.n_steps, 9):
        for j in range(tied.n_contracts):
            window = slice(int(state.win_lo[s, j]), int(state.win_hi[s, j]))
            ts = tied.trade_ts_us[window]
            assert (ts >= state.steps_us[s]).all()
            assert (ts < min(state.steps_us[s] + 15 * US_PER_MINUTE, tied.gct_us[j])).all()


def test_fills_count_in_the_bucket_of_when_the_order_was_sent_upper_edge_included() -> None:
    edges = (0, 15, 30, 60, 120)
    minutes = np.array([15.0, 30.0, 45.0, 60.0, 75.0])
    # Orders sent 15, 30, 45 and 60 min before gate closure all fill in the last hour.
    assert bucket_index(minutes, edges, upper_closed=True).tolist() == [0, 1, 2, 2, 3]
    assert bucket_index(minutes, edges).tolist() == [1, 2, 2, 3, 3]


def test_cost_fallbacks_use_only_earlier_days() -> None:
    days = [dt.date(2026, 3, d) for d in (1, 2, 3)]
    rows = []
    for i, d in enumerate(days):
        for k in range(4):
            ts = dt.datetime(2026, 3, d.day, 10, tzinfo=dt.UTC) + dt.timedelta(seconds=10 * k)
            rows.append(
                {
                    "delivery_date": d,
                    "delivery_start_utc": dt.datetime(2026, 3, d.day, 13, tzinfo=dt.UTC),
                    "gate_closure_utc": dt.datetime(2026, 3, d.day, 12, tzinfo=dt.UTC),
                    "trade_ts_utc": ts,
                    "price_eur_mwh": 50.0 + (k % 2) * (1.0 + 100 * i) + (k == 3) * 0.0,
                }
            )
    stats = daily_cost_stats(pl.DataFrame(rows), EDGES, 60)
    assert ALL_BUCKETS in stats.get_column("bucket").to_list()
    bucket = 3  # pairs 119.5-119.8 minutes before gate closure fall in 60-120
    # Day 3 is traded from day 2, while day 2's contracts still trade: only day 1 is seen.
    half, _ = fallback_tables(stats, dt.date(2026, 3, 3), 14, len(EDGES), lag_days=2)
    assert half[bucket] == pytest.approx(1.0)
    later, _ = fallback_tables(stats, dt.date(2026, 3, 4), 14, len(EDGES), lag_days=2)
    assert later[bucket] == pytest.approx(np.median([1.0, 101.0]))  # day 3's 201 is unseen
    literal, _ = fallback_tables(
        stats, dt.date(2026, 3, 3), 14, len(EDGES), "median_abs_change", lag_days=2
    )
    assert literal[bucket] == pytest.approx(1.0)
    with pytest.raises(ValueError, match="at least 2"):
        fallback_tables(stats, dt.date(2026, 3, 3), 14, len(EDGES), lag_days=1)


def _cost_history(day: dt.date, last_change: float) -> pl.DataFrame:
    """Nineteen delivery days of trades 300 min before gate closure. Day D-1 moves by
    `last_change`. Of the thirteen days before it six move by 0.5 and seven by 2.0, so over
    D-14..D-1 the median of daily medians is decided by D-1 alone."""
    rows = []
    for lag in range(1, 20):
        d = day - dt.timedelta(days=lag)
        change = last_change if lag == 1 else (0.5 if lag < 8 else 2.0)
        gate = dt.datetime.combine(d, dt.time(21), tzinfo=dt.UTC)
        for k in range(6):
            rows.append(
                {
                    "delivery_date": d,
                    "delivery_start_utc": gate + dt.timedelta(hours=1),
                    "gate_closure_utc": gate,
                    "trade_ts_utc": gate - dt.timedelta(minutes=300) + dt.timedelta(seconds=10 * k),
                    "price_eur_mwh": 50.0 + (k % 2) * change,
                }
            )
    return pl.DataFrame(rows)


def test_the_previous_delivery_day_never_reaches_the_fallback() -> None:
    # Contracts for D open on D-1 while D-1's own contracts still trade. Whatever D-1's
    # trades do later that day must not change the fallback a decision for D uses.
    day = dt.date(2026, 3, 20)
    edges, lookback = CFG.costs.fallback_bucket_edges_minutes, CFG.costs.fallback_lookback_days
    stats = [daily_cost_stats(_cost_history(day, c), edges, 60) for c in (0.5, 2.0)]
    old = [  # the window before the fix ended at D-1
        s.filter(pl.col("delivery_date") >= day - dt.timedelta(days=lookback))
        .filter(pl.col("bucket") == ALL_BUCKETS)
        .get_column("median_nonzero_abs_change_eur_mwh")
        .median()
        for s in stats
    ]
    assert old[0] != old[1]  # so the data would catch a window that reaches D-1
    lag = CFG.costs.fallback_lag_days
    tables = [fallback_tables(s, day, lookback, len(edges), lag_days=lag) for s in stats]
    np.testing.assert_array_equal(tables[0][0], tables[1][0])
    np.testing.assert_array_equal(tables[0][1], tables[1][1])
    with pytest.raises(ValidationError, match="fallback_lag_days"):
        CostConfig.model_validate({**CFG.costs.model_dump(), "fallback_lag_days": 1})


# No look-ahead -------------------------------------------------------------------------------


def _with_trades_at_steps(day: DayInput, energy_mwh: float = 25.0) -> DayInput:
    """The same day with one large trade stamped exactly at every decision step of every
    contract it can trade at, 3 EUR/MWh above the last price before it."""
    steps = decision_steps(day, 15).astype(np.int64)
    offsets, all_ts, all_p, all_e = [0], [], [], []
    for j in range(day.n_contracts):
        rows = day.contract_trades(j)
        ts, p, e = day.trade_ts_us[rows], day.trade_price[rows], day.trade_energy[rows]
        extra = steps[(steps > ts[0]) & (steps < day.gct_us[j])] if ts.size else steps[:0]
        before = p[np.searchsorted(ts, extra, side="left") - 1] + 3.0
        merged_ts = np.concatenate([ts, extra])
        order = np.argsort(merged_ts, kind="stable")
        all_ts.append(merged_ts[order])
        all_p.append(np.concatenate([p, before])[order])
        all_e.append(np.concatenate([e, np.full(extra.size, energy_mwh)])[order])
        offsets.append(offsets[-1] + merged_ts.size)
    return dataclasses.replace(
        day,
        offsets=np.asarray(offsets, dtype=np.int64),
        trade_ts_us=np.concatenate(all_ts),
        trade_price=np.concatenate(all_p),
        trade_energy=np.concatenate(all_e),
    )


def _orders(day: DayInput, s: int, position: np.ndarray) -> list[Order]:
    state = state_of(day)
    orders, _ = decide(new_lp(day, ASSET, CFG), day, state, s, position, ASSET, CFG, False, None)
    return orders


def test_a_decision_is_identical_on_data_truncated_at_t(day: DayInput) -> None:
    full = state_of(day)
    da_plan = run_variant(day, benchmarks(ASSET, CFG)["B0"], CFG, keep_records=True)
    assert da_plan.detail is not None
    position = np.asarray(da_plan.detail["position_mwh"])
    checked = 0
    rng = np.random.default_rng(42)
    for s in sorted(rng.choice(full.n_steps, size=24, replace=False).tolist()):
        t = int(full.steps_us[s])
        cut = day.truncated(t)
        assert (cut.trade_ts_us < t).all()
        part = state_of(cut)
        for name in ("mark", "mark_age_min", "half_spread", "sigma", "last_price"):
            np.testing.assert_array_equal(getattr(full, name)[s], getattr(part, name)[s], name)
        assert _orders(day, s, position) == _orders(cut, s, position)
        checked += bool(_orders(day, s, position))
    assert checked >= 3  # the test must exercise steps that trade


@pytest.mark.parametrize("tied", [False, True], ids=["random_stamps", "trades_at_every_step"])
def test_a_run_on_data_cut_at_t_places_the_same_orders_up_to_t(day: DayInput, tied: bool) -> None:
    # With trades stamped exactly at every decision, an earlier fill that used them would
    # change the position the decision at t starts from.
    day = _with_trades_at_steps(day) if tied else day
    b3 = benchmarks(ASSET, CFG)["B3"]
    full = run_variant(day, b3, CFG, state_of(day), keep_records=True)
    steps = decision_steps(day, 15)
    t = int(steps[len(steps) * 3 // 4])
    cut = day.truncated(t)  # trades strictly before t
    part = run_variant(cut, b3, CFG, state_of(cut), keep_records=True)
    assert full.detail is not None
    assert part.detail is not None
    fields = ("step_us", "contract", "side", "ordered_mwh", "mark_eur_mwh")

    def upto(result: DayResult, last: int, keys: tuple[str, ...]) -> list[tuple[Any, ...]]:
        records = result.detail["records"] if result.detail else []
        return [tuple(r[k] for k in keys) for r in records if int(r["step_us"]) <= last]

    assert len(upto(full, t, fields)) > 10
    assert upto(full, t, fields) == upto(part, t, fields)
    filled = (*fields, "filled_mwh")
    assert upto(full, t - 1, filled) == upto(part, t - 1, filled)


# Accounting ----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", BENCHMARKS)
def test_cash_pnl_and_schedule_reconcile(
    runs: dict[str, DayResult], day: DayInput, name: str
) -> None:
    result = runs[name]
    d = result.detail
    assert d is not None
    asset = benchmarks(ASSET, CFG)[name].asset
    trades = d["trades"]
    sign = {SELL: 1.0, BUY: -1.0}
    cash = sum(sign[side] * qty * price for _, _, side, qty, price, _ in trades)
    fees = sum(qty * fee for *_, qty, _, fee in trades)
    discharge = np.asarray(d["discharge_mw"])
    charge = np.asarray(d["charge_mw"])
    long_, short = np.asarray(d["long_mwh"]), np.asarray(d["short_mwh"])
    degradation = asset.degradation_eur_per_mwh_discharged * day.period_hours * discharge.sum()
    ref = np.where(np.isfinite(day.id1_gct), day.id1_gct, day.da_price)
    premium = CFG.settlement.imbalance_premium_eur_mwh
    imbalance = short @ (np.maximum(day.da_price, ref) + premium) - long_ @ (
        np.minimum(day.da_price, ref) - premium
    )
    assert result.cash_eur == pytest.approx(cash, abs=1e-6)
    assert result.fees_eur == pytest.approx(fees, abs=1e-9)
    operator_fee = asset.operator_fee_eur_per_day(day.day)
    end_gap = d["soc_mwh"][-1] - asset.terminal_soc_share * asset.energy_mwh
    assert result.end_soc_gap_mwh == pytest.approx(end_gap, abs=1e-6)
    eta, price = asset.one_way_efficiency, day.da_price.mean()
    end_value = (
        end_gap * eta * (price - asset.degradation_eur_per_mwh_discharged)
        if end_gap >= 0
        else end_gap * price / eta
    )
    assert result.end_soc_value_eur == pytest.approx(end_value, abs=1e-6)
    assert result.pnl_eur == pytest.approx(
        cash - fees - operator_fee - degradation - imbalance + result.end_soc_value_eur, abs=1e-6
    )
    position = np.zeros(day.n_contracts)
    for _, k, side, qty, _, _ in trades:
        position[k] += sign[side] * qty
    np.testing.assert_allclose(position, d["position_mwh"], atol=1e-9)
    delivered = day.period_hours * (discharge - charge)
    np.testing.assert_allclose(delivered - position, long_ - short, atol=1e-6)
    assert result.accounting_error_eur < 1e-6
    assert result.schedule_error_mwh < 1e-6
    assert result.cycles <= asset.max_cycles_per_day + TOL


def test_auction_and_foresight_benchmarks_leave_no_imbalance(runs: dict[str, DayResult]) -> None:
    for name in ("B0", "B1", "B5"):
        assert runs[name].imbalance_mwh == pytest.approx(0.0, abs=1e-6)


def test_foresight_is_free_of_costs_and_continuous_trading_is_recorded(
    runs: dict[str, DayResult],
) -> None:
    assert runs["B5"].fees_eur == 0
    assert runs["B5"].degradation_eur == 0
    assert runs["B3"].orders > 0
    assert runs["B3"].traded_mwh > 0
    assert runs["B2"].traded_mwh >= runs["B3"].traded_mwh
    assert runs["B3"].priced_cells >= runs["B3"].roll_cells > 0


# Runner --------------------------------------------------------------------------------------


def test_benchmark_selection() -> None:
    assert select_benchmarks("B3") == ("B0", "B3")
    assert select_benchmarks("B4") == ("B0", "B4_M2", "B4_M3")
    assert select_benchmarks("all") == BENCHMARKS
    with pytest.raises(ValueError, match="unknown benchmark"):
        select_benchmarks("B9")


def test_sensitivities_vary_one_setting_and_skip_the_default() -> None:
    names = [v.name for v in sensitivity_variants(ASSET, CFG)]
    assert "B3|participation_cap=0.05" in names
    assert "B3|participation_cap=0.1" not in names
    assert "B0|duration_hours=4" in names
    assert "B3|duration_hours=4" in names
    four = next(v for v in sensitivity_variants(ASSET, CFG) if v.name == "B3|duration_hours=4")
    assert four.asset.energy_mwh == 40.0


def test_parallel_and_serial_runs_agree() -> None:
    days = [synthetic_day(seed=s, n_contracts=12, trades_per_contract=120) for s in (1, 2)]
    days = [dataclasses.replace(d, day=d.day + dt.timedelta(days=i)) for i, d in enumerate(days)]
    variants = [benchmarks(ASSET, CFG)[n] for n in ("B0", "B3")]
    serial = run_days(iter(days), variants, CFG, workers=1)
    parallel = run_days(iter(days), variants, CFG, workers=2)
    assert [(r.day, r.variant, r.pnl_eur) for r in serial] == [
        (r.day, r.variant, r.pnl_eur) for r in parallel
    ]


def test_readme_injection_replaces_only_the_marked_block() -> None:
    text = f"# T\n\nintro\n\n{README_BEGIN}\nold\n{README_END}\n\nrest\n"
    out = inject_readme(text, "| a |\n")
    assert out == f"# T\n\nintro\n\n{README_BEGIN}\n| a |\n{README_END}\n\nrest\n"
    with pytest.raises(ValueError, match="markers"):
        inject_readme("# T\n", "x")


# End to end ----------------------------------------------------------------------------------

FIRST, LAST = dt.date(2026, 3, 2), dt.date(2026, 3, 9)


@pytest.fixture(scope="module")
def backtest_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("backtest")
    store = root / "store"
    build_analytics_store(store, SPEC, FIRST, LAST, seed=11)
    write_imbalance_prices(store, FIRST, LAST, long_price=20.0, short_price=150.0)
    config = root / "config"
    shutil.copytree(CONFIG, config)
    (config / "data.yaml").write_text(
        f"store_start: {FIRST}\nbacktest_start: {FIRST + dt.timedelta(days=2)}\n"
        f"raw_dir: '{root / 'raw'}'\nstore_dir: '{store}'\n",
        encoding="utf-8",
    )
    (config / "stats.yaml").write_text(
        "bootstrap:\n  n_resamples: 200\n  level: 0.95\n  seed: 3\n", encoding="utf-8"
    )
    reports = root / "reports"
    reports.mkdir()
    readme = root / "README.md"
    readme.write_text(f"# R\n\n{README_BEGIN}\n{README_END}\n", encoding="utf-8")
    outcome = CliRunner().invoke(
        app,
        [
            "backtest",
            "--bench",
            "all",
            "--sensitivities",
            "--config-dir",
            str(config),
            "--reports-dir",
            str(reports),
            "--readme",
            str(readme),
            "--no-images",
            "--workers",
            "1",
        ],
    )
    assert outcome.exit_code == 0, outcome.output
    return root


def test_cli_writes_report_metrics_tables_replay_and_readme(backtest_run: Path) -> None:
    reports = backtest_run / "reports"
    md = (reports / "backtest.md").read_text(encoding="utf-8")
    assert "## Assumptions" in md
    assert "![" not in md  # --no-images: no link to a chart that was not rendered
    assert md.count("No PNG in this run") == 3
    pages = sorted(p.name for p in (reports / "figures").glob("backtest_*.html"))
    assert pages == ["backtest_fills.html", "backtest_monthly.html", "backtest_waterfall.html"]
    assert "nan" not in md.lower()
    assert md.endswith("\n")
    assert not md.endswith("\n\n")
    metrics = json.loads((reports / "results.json").read_text(encoding="utf-8"))["metrics"]
    published = {k: m for k, m in metrics.items() if k.startswith("backtest.")}
    for bench in ("b0", "b1", "b2", "b3", "b4_m2", "b4_m3", "b5"):
        assert f"backtest.{bench}.eur_per_mw_year" in published
    assert "backtest.capture_ratio_b3_over_b5" in published
    split = [
        published[f"backtest.b3_exp_minus_b3{part}_eur_per_mw_year"]["value"]
        for part in ("", ".imbalance_premium", ".trading_at_late")
    ]
    assert split[0] == pytest.approx(split[1] + split[2])  # the two parts add up
    assert "## Imbalance at its expected cost (B3_EXP)" in md
    assert "backtest.b3.fill_vs_id1_gct_eur_mwh" in published
    assert "backtest.sensitivity.half_spread_scale.2.b3_minus_b0_eur_per_mw_year" in published
    assert "## Where the continuous value comes from" in md
    assert "Half-spread (x the estimate)" in md
    assert any(k.startswith("backtest.sensitivity.") for k in published)
    for key, m in published.items():
        assert m["n"] >= 1, key
        if m.get("ci") is not None:
            assert m["ci"]["method"] == "block_bootstrap_by_delivery_day", key
    tables = sorted(p.stem for p in (reports / "backtest").glob("*.csv"))
    assert tables == [
        "daily_pnl",
        "fills_by_bucket",
        "monthly_pnl",
        "sensitivity",
        "ticks_by_bucket",
    ]
    assert len(list(reports.glob("replay_*.html"))) == 1
    readme = (backtest_run / "README.md").read_text(encoding="utf-8")
    assert "| Assumption | Value | Config |" in readme
    assert "Round-trip efficiency" in readme


def test_no_agent_code_leaves_the_store_in_backtest_outputs(backtest_run: Path) -> None:
    reports = backtest_run / "reports"
    outputs = [reports / "backtest.md", reports / "results.json", *reports.glob("replay_*.html")]
    outputs += sorted((reports / "backtest").glob("*.csv"))
    for path in outputs:
        text = path.read_text(encoding="utf-8")
        assert not any(code in text for code in AGENTS), path.name


def test_an_unknown_benchmark_is_a_usage_error() -> None:
    outcome = CliRunner().invoke(app, ["backtest", "--bench", "B9"])
    assert outcome.exit_code == 2


def test_auction_gaps_separate_no_result_from_missing_files(tmp_path: Path) -> None:
    day = dt.date(2026, 3, 1)
    pl.DataFrame(
        {"file_date": [day, day], "auction": ["IDA1", "IDA2"], "empty": [True, False]}
    ).write_parquet(tmp_path / AUCTION_FILES)
    gaps = auction_gaps(tmp_path, ["2026-03-02 IDA1", "2026-03-01 IDA2", "2026-03-01 IDA1"])
    assert gaps == {
        "no result": ["2026-03-01 IDA1"],
        "file missing": ["2026-03-02 IDA1"],
        "no zone prices": ["2026-03-01 IDA2"],
    }
    text = auction_gap_text(gaps)
    assert text.startswith("3 auction-days have no price")
    assert "no result (the file holds only" in text
    assert "HTTP 404" in text
    empty: dict[str, list[str]] = {"no result": [], "file missing": [], "no zone prices": []}
    assert auction_gap_text(empty) == "Every intraday auction in the window has a price."


def test_assumptions_table_keeps_three_cells_per_row() -> None:
    # The half-spread row quotes |price change|. Unescaped pipes would split its cell.
    text = assumptions_table(load_asset_config(CONFIG), load_backtest_config(CONFIG))
    for line in text.splitlines():
        assert len(re.findall(r"(?<!\\)\|", line)) == 4, line
    assert r"\|price change\|" in text


def test_operator_fee_follows_the_order_in_force() -> None:
    asset = ASSET
    share = asset.operator_fee_availability_share
    for day, monthly in ((dt.date(2025, 12, 31), 13.31), (dt.date(2026, 1, 1), 14.36)):
        fee = asset.operator_fee(day)
        assert fee is not None
        assert fee.eur_per_mw_month == monthly
        expected = asset.power_mw * share * monthly * 12 / 365
        assert asset.operator_fee_eur_per_day(day) == pytest.approx(expected)
    with pytest.raises(LookupError, match="no operator fee"):
        asset.operator_fee(dt.date(2024, 12, 31))
    free = asset.model_copy(update={"operator_fees": ()})
    assert free.operator_fee_eur_per_day(dt.date(2026, 1, 1)) == 0.0


def test_perfect_foresight_pays_no_operator_fee() -> None:
    asset = ASSET
    b5 = benchmarks(asset, CFG)["B5"].asset
    assert b5.operator_fee_eur_per_day(dt.date(2026, 1, 1)) == 0.0
