"""B3_EXP: decisions that price an open position at its expected imbalance cost."""

import dataclasses
import datetime as dt
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from gateclosure.replay.day import DayInput
from gateclosure.replay.state import decision_steps, market_state
from gateclosure.strategy.bess_lp import BessLp
from gateclosure.strategy.config import (
    ExpectedImbalanceConfig,
    load_asset_config,
    load_backtest_config,
)
from gateclosure.strategy.rolling import Variant, decide, new_lp, run_variant
from gateclosure.strategy.runner import (
    EXPECTED,
    PREMIUM_SUMS,
    benchmarks,
    expected_premiums,
    sensitivity_variants,
)
from synthetic_day import synthetic_day

CONFIG = Path(__file__).resolve().parents[1] / "config"
CFG = load_backtest_config(CONFIG)
ASSET = load_asset_config(CONFIG, CFG.asset)
K = 8
EXP = ExpectedImbalanceConfig(
    reference_index="id1_gct", lookback_days=10, lag_days=2, min_premium_eur_mwh=0.0
)


def _lp() -> BessLp:
    return BessLp(
        ASSET,
        K,
        0.25,
        degradation_eur_per_mwh=0.0,
        imbalance_penalty_eur_mwh=1e4,
        terminal_penalty_eur_mwh=1e3,
    )


# LP ---------------------------------------------------------------------------------------------


def test_prices_replace_the_penalty_and_the_penalty_comes_back() -> None:
    position = np.zeros(K)
    position[0] = 5.0  # sold 20 MW for a quarter-hour, twice the battery's power
    fresh = _lp().dispatch(position)
    assert fresh.short_mwh.sum() > 2.0
    lp = _lp()
    lp.set_imbalance_prices(np.full(K, 100.5), np.full(K, 99.5))
    priced = lp.dispatch(position)
    assert priced.objective_eur < fresh.objective_eur / 10  # 100.5 EUR/MWh, not 10,000
    lp.set_imbalance_penalty()
    assert lp.dispatch(position).objective_eur == pytest.approx(fresh.objective_eur)


def test_imbalance_prices_must_not_make_the_lp_a_money_pump() -> None:
    lp = _lp()
    with pytest.raises(ValueError, match="short price"):
        lp.set_imbalance_prices(np.full(K, 50.0), np.full(K, 60.0))
    with pytest.raises(ValueError, match="finite"):
        lp.set_imbalance_prices(np.full(K, np.nan), np.full(K, 0.0))
    with pytest.raises(ValueError, match="one imbalance price"):
        lp.set_imbalance_prices(np.zeros(K + 1), np.zeros(K + 1))


def test_an_open_position_is_left_open_when_closing_costs_more_than_staying_open() -> None:
    lp = _lp()
    position = np.zeros(K)
    position[3] = -0.05  # bought 0.05 MWh too many. The battery is full and idle
    mark = np.full(K, 80.0)
    limit = np.full(K, 10.0)
    cost = 3.0  # half-spread + fee per side
    lp.set_imbalance_prices(mark + 1.0, mark - 1.0)  # staying long loses 1 EUR/MWh
    plan = lp.solve(
        position_mwh=position, buy_price=mark + cost, sell_price=mark - cost, trade_limit_mwh=limit
    )
    assert plan.sell_mwh[3] == pytest.approx(0.0, abs=1e-9)
    lp.set_imbalance_prices(mark + 10.0, mark - 10.0)  # staying long loses 10 EUR/MWh
    plan = lp.solve(
        position_mwh=position, buy_price=mark + cost, sell_price=mark - cost, trade_limit_mwh=limit
    )
    assert plan.long_mwh[3] == pytest.approx(0.0, abs=1e-9)


# Premiums from earlier days only --------------------------------------------------------------


def _daily(days: list[dt.date], short: float, long_: float) -> pl.DataFrame:
    rows = [
        {
            "delivery_date": d,
            "hour_local": h,
            "quarter_hours": 4.0,
            "short_cost_sum": 4.0 * short,
            "long_cost_sum": 4.0 * long_,
        }
        for d in days
        for h in range(24)
    ]
    return pl.DataFrame(rows).cast({"hour_local": pl.Int8})


def test_premiums_use_only_days_that_end_lag_days_before_the_day_traded() -> None:
    day = dt.date(2026, 3, 20)
    window = [day - dt.timedelta(days=k) for k in range(2, 12)]  # D-2 .. D-11
    recent = [day - dt.timedelta(days=1), day]  # not yet published
    old = [day - dt.timedelta(days=12)]  # beyond the lookback
    daily = pl.concat(
        [_daily(window, 10.0, 20.0), _daily(recent, 999.0, 999.0), _daily(old, -999.0, -999.0)]
    )
    premiums = expected_premiums(daily, day, EXP)
    assert premiums is not None
    np.testing.assert_allclose(premiums[0], 10.0)
    np.testing.assert_allclose(premiums[1], 20.0)


def test_a_missing_hour_takes_the_window_mean_and_negative_premiums_are_floored() -> None:
    day = dt.date(2026, 3, 20)
    daily = _daily([day - dt.timedelta(days=3)], -5.0, 8.0).filter(pl.col("hour_local") != 7)
    premiums = expected_premiums(daily, day, EXP)
    assert premiums is not None
    short, long_ = premiums
    assert short.tolist() == [0.0] * 24  # floored at min_premium_eur_mwh
    assert long_[7] == pytest.approx(8.0)


def test_no_premiums_without_earlier_data() -> None:
    empty = pl.DataFrame(
        schema={"delivery_date": pl.Date(), "hour_local": pl.Int8()}
        | {c: pl.Float64() for c in PREMIUM_SUMS}
    )
    assert expected_premiums(empty, dt.date(2026, 3, 20), EXP) is None


# The variant ----------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def day() -> DayInput:
    base = synthetic_day()
    n = base.n_contracts
    short = np.where(np.arange(n) % 2 == 0, 0.2, 15.0)
    long_ = np.where(np.arange(n) % 3 == 0, 0.3, 12.0)
    published = base.da_price + 5.0
    return dataclasses.replace(
        base,
        imbalance_short_premium=short,
        imbalance_long_premium=long_,
        imbalance_short_price=published + 10.0,
        imbalance_long_price=published - 10.0,
    )


def _state(day: DayInput):  # type: ignore[no-untyped-def]
    return market_state(
        day,
        decision_steps(day, 15),
        step_minutes=15,
        vwap_window_minutes=CFG.mark.vwap_window_minutes,
        roll_window_minutes=CFG.costs.roll_window_minutes,
        roll_min_pairs=CFG.costs.roll_min_pairs,
        sigma_min_changes=CFG.costs.sigma_min_changes,
    )


def _variant() -> Variant:
    return next(v for v in sensitivity_variants(ASSET, CFG) if v.name == EXPECTED)


def test_the_sensitivities_include_b3_exp_with_b3s_fills() -> None:
    variant = _variant()
    b3 = benchmarks(ASSET, CFG)["B3"]
    assert variant.imbalance == "expected"
    assert (variant.fill_model, variant.participation_cap, variant.step_minutes) == (
        b3.fill_model,
        b3.participation_cap,
        b3.step_minutes,
    )
    with pytest.raises(ValueError, match="continuous"):
        Variant("X", "day_ahead", ASSET, imbalance="expected")


def test_b3_exp_reconciles_and_records_its_expected_imbalance_cost(day: DayInput) -> None:
    result = run_variant(day, _variant(), CFG, _state(day))
    assert result.accounting_error_eur < 1e-6
    assert result.schedule_error_mwh < 1e-6
    if result.imbalance_mwh > 0:
        assert result.imbalance_expected_eur > 0


def test_b3_exp_trades_like_b3_on_a_day_without_premiums(day: DayInput) -> None:
    bare = dataclasses.replace(day, imbalance_short_premium=None, imbalance_long_premium=None)
    exp = run_variant(bare, _variant(), CFG, _state(bare))
    b3 = run_variant(bare, benchmarks(ASSET, CFG)["B3"], CFG, _state(bare))
    assert exp.pnl_eur == pytest.approx(b3.pnl_eur)
    assert exp.orders == b3.orders


def test_b3_exp_decisions_are_identical_on_data_truncated_at_t(day: DayInput) -> None:
    full = _state(day)
    da_plan = run_variant(day, benchmarks(ASSET, CFG)["B0"], CFG, keep_records=True)
    assert da_plan.detail is not None
    position = np.asarray(da_plan.detail["position_mwh"])
    expected = (day.imbalance_short_premium, day.imbalance_long_premium)
    rng = np.random.default_rng(7)
    checked = 0
    for s in sorted(rng.choice(full.n_steps, size=16, replace=False).tolist()):
        cut = day.truncated(int(full.steps_us[s]))

        def orders(d: DayInput, s: int = s) -> list[object]:
            out, _ = decide(
                new_lp(d, ASSET, CFG), d, _state(d), s, position, ASSET, CFG, False, None, expected
            )  # type: ignore[arg-type]
            return list(out)

        assert orders(day) == orders(cut)
        checked += bool(orders(day))
    assert checked >= 2
