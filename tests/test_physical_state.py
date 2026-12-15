"""The battery's physical state: dispatch in delivery order, a locked past, no look-ahead.

A plan may only change what the battery has not done yet. These tests pin that down for the
quarter-hour dispatch rule, the LP's locks and a full B3 day, and check that the battery's
state at any time depends only on trades before that time.
"""

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from gateclosure.execution.fills import BUY, SELL, Order, execute
from gateclosure.replay.day import DayInput
from gateclosure.replay.state import decision_steps, market_state
from gateclosure.strategy import bess_lp
from gateclosure.strategy.bess_lp import BessLp
from gateclosure.strategy.config import load_asset_config, load_backtest_config
from gateclosure.strategy.rolling import (
    DayResult,
    end_of_day_value,
    quarter_hour_dispatch,
    run_variant,
)
from gateclosure.strategy.runner import benchmarks
from synthetic_day import synthetic_day

CONFIG = Path(__file__).resolve().parents[1] / "config"
CFG = load_backtest_config(CONFIG)
ASSET = load_asset_config(CONFIG, CFG.asset)
DT = 0.25
TOL = 1e-6
E = ASSET.energy_mwh
ETA = ASSET.one_way_efficiency
SOC_MIN, SOC_MAX = ASSET.soc_min_share * E, ASSET.soc_max_share * E


@pytest.fixture(scope="module")
def day() -> DayInput:
    return synthetic_day()


def _state(day: DayInput) -> Any:
    return market_state(
        day,
        decision_steps(day, 15),
        step_minutes=15,
        vwap_window_minutes=CFG.mark.vwap_window_minutes,
        roll_window_minutes=CFG.costs.roll_window_minutes,
        roll_min_pairs=CFG.costs.roll_min_pairs,
        sigma_min_changes=CFG.costs.sigma_min_changes,
    )


def _b3(day: DayInput) -> DayResult:
    return run_variant(day, benchmarks(ASSET, CFG)["B3"], CFG, _state(day), keep_records=True)


# The quarter-hour dispatch rule ---------------------------------------------------------------


BUDGET = ASSET.max_cycles_per_day * E


@settings(max_examples=400, deadline=None)
@given(
    soc=st.floats(SOC_MIN, SOC_MAX, allow_nan=False),
    position=st.floats(-6, 6, allow_nan=False),
    drawn=st.floats(0, BUDGET, allow_nan=False),
)
def test_a_quarter_hour_delivers_what_it_can_and_never_breaks_a_limit(
    soc: float, position: float, drawn: float
) -> None:
    charge, discharge = quarter_hour_dispatch(ASSET, DT, soc, position, drawn)
    assert charge >= -TOL
    assert discharge >= -TOL
    assert charge + discharge <= ASSET.power_mw + TOL
    after = soc + ETA * DT * charge - DT * discharge / ETA
    assert SOC_MIN - TOL <= after <= SOC_MAX + TOL
    assert drawn + DT * discharge / ETA <= BUDGET + TOL
    delivered = DT * (discharge - charge)
    if position >= 0:
        assert -TOL <= delivered <= position + TOL  # a sale is never over-delivered
    else:
        assert position - TOL <= delivered <= TOL  # a purchase is never over-absorbed


def test_a_feasible_position_is_delivered_exactly_without_switching() -> None:
    assert quarter_hour_dispatch(ASSET, DT, 10.0, 1.5) == pytest.approx((0.0, 6.0))
    assert quarter_hour_dispatch(ASSET, DT, 10.0, -1.5) == pytest.approx((6.0, 0.0))


def test_a_full_battery_absorbs_a_purchase_only_by_switching_within_power() -> None:
    charge, discharge = quarter_hour_dispatch(ASSET, DT, SOC_MAX, -2.5)
    assert discharge > 0
    assert charge + discharge == pytest.approx(ASSET.power_mw)
    assert ETA * DT * charge - DT * discharge / ETA == pytest.approx(0.0, abs=1e-9)
    absorbed = DT * (charge - discharge)
    assert 0 < absorbed < 0.2  # a small fraction of the 2.5 MWh bought: the rest is long


def test_an_empty_battery_cannot_deliver() -> None:
    assert quarter_hour_dispatch(ASSET, DT, SOC_MIN, 2.0) == (0.0, 0.0)


def test_a_spent_cycle_budget_stops_the_discharge() -> None:
    assert quarter_hour_dispatch(ASSET, DT, 15.0, 2.0, BUDGET) == (0.0, 0.0)
    charge, discharge = quarter_hour_dispatch(ASSET, DT, SOC_MAX, -2.5, BUDGET)
    assert discharge == 0.0  # a full battery with no budget left cannot switch either
    assert charge == pytest.approx(0.0, abs=1e-9)


# Locks in the LP ------------------------------------------------------------------------------


def _lp(k: int = 8) -> BessLp:
    return BessLp(
        ASSET,
        k,
        DT,
        degradation_eur_per_mwh=4.0,
        imbalance_penalty_eur_mwh=1e4,
        terminal_penalty_eur_mwh=1e3,
    )


@settings(max_examples=40, deadline=None)
@given(prices=st.lists(st.floats(-500, 500, allow_nan=False), min_size=8, max_size=8))
def test_a_locked_quarter_hour_never_changes_and_power_is_shared(prices: list[float]) -> None:
    lp = _lp()
    position = np.zeros(8)
    position[0] = 1.0
    lp.lock(0, 0.0, 4.0, 1.0)
    lp.lock(1, 2.0, 0.0, 0.0)  # drew 0.5 MWh it never bought: 0.5 MWh short
    p = np.asarray(prices)
    plan = lp.solve(
        position_mwh=position, buy_price=p, sell_price=p, trade_limit_mwh=np.full(8, 10.0)
    )
    assert plan.charge_mw[:2] == pytest.approx([0.0, 2.0])
    assert plan.discharge_mw[:2] == pytest.approx([4.0, 0.0])
    assert plan.short_mwh[1] == pytest.approx(0.5)
    assert plan.buy_mwh[:2] == pytest.approx([0.0, 0.0])
    assert plan.sell_mwh[:2] == pytest.approx([0.0, 0.0])
    assert (plan.charge_mw + plan.discharge_mw <= ASSET.power_mw + TOL).all()


def test_quarter_hours_lock_in_order() -> None:
    lp = _lp()
    with pytest.raises(ValueError, match="out of order"):
        lp.lock(1, 0.0, 0.0, 0.0)


def test_a_past_that_misses_the_target_leaves_the_plan_feasible() -> None:
    lp = _lp(4)
    for j in range(3):
        lp.lock(j, 0.0, 10.0, 2.5)  # discharged at full power for three quarter-hours
    plan = lp.dispatch(np.full(4, 2.5))
    assert plan.soc_mwh[-1] < ASSET.terminal_soc_share * E - 5


def test_deeply_negative_prices_cannot_buy_more_than_the_battery_can_take() -> None:
    lp = _lp()
    p = np.full(8, -500.0)
    plan = lp.solve(
        position_mwh=np.zeros(8), buy_price=p, sell_price=p, trade_limit_mwh=np.full(8, 10.0)
    )
    assert (plan.charge_mw + plan.discharge_mw <= ASSET.power_mw + TOL).all()
    assert (plan.buy_mwh <= ASSET.power_mw * DT + TOL).all()


# A full day -----------------------------------------------------------------------------------


def test_the_battery_runs_the_rule_on_its_final_positions(day: DayInput) -> None:
    result = _b3(day)
    d = result.detail
    assert d is not None
    soc, drawn = ASSET.initial_soc_share * E, 0.0
    for j, position in enumerate(d["position_mwh"]):
        charge, discharge = quarter_hour_dispatch(ASSET, day.period_hours, soc, position, drawn)
        assert d["charge_mw"][j] == pytest.approx(charge, abs=1e-6)
        assert d["discharge_mw"][j] == pytest.approx(discharge, abs=1e-6)
        soc += ETA * day.period_hours * charge - day.period_hours * discharge / ETA
        drawn += day.period_hours * discharge / ETA
    assert result.end_soc_gap_mwh == pytest.approx(soc - ASSET.terminal_soc_share * E, abs=1e-6)


def test_every_plan_starts_from_what_the_battery_did(
    day: DayInput, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[int, bess_lp.Plan]] = []
    solve = bess_lp.BessLp.solve

    def spy(self: BessLp, **kwargs: Any) -> bess_lp.Plan:
        plan = solve(self, **kwargs)
        seen.append((self.locked, plan))
        return plan

    monkeypatch.setattr(bess_lp.BessLp, "solve", spy)
    result = _b3(day)
    d = result.detail
    assert d is not None
    charge, discharge = np.asarray(d["charge_mw"]), np.asarray(d["discharge_mw"])
    with_past = [(n, plan) for n, plan in seen if n > 0]
    assert len(with_past) > 20
    for n, plan in with_past:
        np.testing.assert_allclose(plan.charge_mw[:n], charge[:n], atol=1e-6)
        np.testing.assert_allclose(plan.discharge_mw[:n], discharge[:n], atol=1e-6)


def test_the_battery_state_at_t_ignores_trades_after_t(day: DayInput) -> None:
    full = _b3(day)
    steps = decision_steps(day, 15)
    t = int(steps[len(steps) * 2 // 3])
    part = _b3(day.truncated(t))
    closed = day.gct_us <= t
    assert closed.sum() >= 4
    for key in ("charge_mw", "discharge_mw", "soc_mwh", "position_mwh"):
        a = np.asarray(full.detail[key] if full.detail else [])[closed]
        b = np.asarray(part.detail[key] if part.detail else [])[closed]
        np.testing.assert_allclose(a, b, atol=1e-9, err_msg=key)


def test_energy_left_at_the_end_of_the_day_is_valued_as_grid_energy() -> None:
    price = 80.0
    surplus = end_of_day_value(ASSET, 1.0, price)
    shortfall = end_of_day_value(ASSET, -1.0, price)
    assert surplus == pytest.approx(ETA * (price - ASSET.degradation_eur_per_mwh_discharged))
    assert shortfall == pytest.approx(-price / ETA)
    assert surplus < price < -shortfall  # a round trip through the battery never pays
    assert end_of_day_value(ASSET, 0.0, price) == 0.0


# Taker fills priced from the window ----------------------------------------------------------


def test_a_window_priced_taker_pays_the_level_the_market_moved_to() -> None:
    prices = np.array([80.0, 80.0, 82.0])
    energies = np.array([10.0, 20.0, 10.0])
    order = Order(0, BUY, 1.0, mark=50.0, half_spread=1.0, sigma=0.0, minutes_to_gct=90)
    kw: dict[str, Any] = {"cap": 0.1, "kappa": 0.0, "switch_minutes": 30}
    at_mark = execute("M1", order, prices, energies, **kw)
    at_window = execute("M1", order, prices, energies, taker_price="window", **kw)
    assert at_mark.price == pytest.approx(51.0)
    assert at_window.price == pytest.approx(80.5 + 1.0)
    assert at_window.qty_mwh == at_mark.qty_mwh == pytest.approx(1.0)
    sell = Order(0, SELL, 1.0, mark=50.0, half_spread=1.0, sigma=0.0, minutes_to_gct=10)
    assert execute("M3", sell, prices, energies, taker_price="window", **kw).price == (
        pytest.approx(80.5 - 1.0)
    )


def test_a_last_priced_taker_pays_the_last_trade_before_t() -> None:
    prices, energies = np.array([80.0]), np.array([10.0])
    kw: dict[str, Any] = {"cap": 0.1, "kappa": 0.0, "switch_minutes": 30, "taker_price": "last"}
    order = Order(0, BUY, 1.0, mark=50.0, half_spread=1.0, sigma=0.0, minutes_to_gct=90, last=60.0)
    assert execute("M1", order, prices, energies, **kw).price == pytest.approx(61.0)
    unseen = Order(0, BUY, 1.0, mark=50.0, half_spread=1.0, sigma=0.0, minutes_to_gct=90)
    assert execute("M1", unseen, prices, energies, **kw).price == pytest.approx(51.0)


def test_the_last_trade_is_the_one_before_t(day: DayInput) -> None:
    state = _state(day)
    s, k = state.n_steps // 2, 20
    rows = day.contract_trades(k)
    ts, p = day.trade_ts_us[rows], day.trade_price[rows]
    before = ts < state.steps_us[s]
    assert before.any()
    assert state.last_price[s, k] == p[before][-1]


def test_an_unknown_taker_price_is_rejected() -> None:
    order = Order(0, BUY, 1.0, mark=50.0, half_spread=1.0, sigma=0.0, minutes_to_gct=90)
    with pytest.raises(ValueError, match="taker price"):
        execute(
            "M1",
            order,
            np.ones(1),
            np.ones(1),
            cap=0.1,
            kappa=0.0,
            switch_minutes=30,
            taker_price="vwap",
        )
