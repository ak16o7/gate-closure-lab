"""Fills against the trades that followed, and the half-spread sensitivity."""

import math
from pathlib import Path

import numpy as np
import pytest

from gateclosure.replay.day import DayInput
from gateclosure.replay.state import MarketState, decision_steps, market_state
from gateclosure.strategy.config import load_asset_config, load_backtest_config
from gateclosure.strategy.rolling import Variant, run_variant
from gateclosure.strategy.runner import benchmarks, sensitivity_variants
from synthetic_day import synthetic_day

CONFIG = Path(__file__).resolve().parents[1] / "config"
CFG = load_backtest_config(CONFIG)
ASSET = load_asset_config(CONFIG, CFG.asset)


@pytest.fixture(scope="module")
def day() -> DayInput:
    return synthetic_day()


def _state(day: DayInput) -> MarketState:
    return market_state(
        day,
        decision_steps(day, 15),
        step_minutes=15,
        vwap_window_minutes=CFG.mark.vwap_window_minutes,
        roll_window_minutes=CFG.costs.roll_window_minutes,
        roll_min_pairs=CFG.costs.roll_min_pairs,
        sigma_min_changes=CFG.costs.sigma_min_changes,
    )


def test_fill_markouts_against_id1_gct_reconcile_with_the_fills(day: DayInput) -> None:
    result = run_variant(day, benchmarks(ASSET, CFG)["B3"], CFG, _state(day), keep_records=True)
    assert result.detail is not None
    eur = mwh = 0.0
    for rec in result.detail["records"]:
        late = float(day.id1_gct[int(rec["contract"])])
        if float(rec["filled_mwh"]) > 0 and math.isfinite(late):
            q = float(rec["filled_mwh"])
            eur += int(rec["side"]) * (late - float(rec["price_eur_mwh"])) * q
            mwh += q
    assert mwh > 0  # the test must exercise fills
    assert result.fill_vs_late_eur == pytest.approx(eur)
    assert result.fill_late_mwh == pytest.approx(mwh)
    assert 0 < result.fill_window_mwh <= result.traded_mwh + 1e-9


def test_naive_fills_are_the_window_vwap_so_they_beat_nothing(day: DayInput) -> None:
    result = run_variant(day, benchmarks(ASSET, CFG)["B2"], CFG, _state(day))
    assert result.fill_window_mwh > 0
    assert result.fill_vs_window_eur == pytest.approx(0.0, abs=1e-6)


def test_a_wider_half_spread_makes_every_filled_mwh_dearer(day: DayInput) -> None:
    b3 = benchmarks(ASSET, CFG)["B3"]
    state = _state(day)
    base = run_variant(day, b3, CFG, state)
    wide = run_variant(
        day, Variant("B3|x2", "continuous", ASSET, "M1", spread_scale=2.0), CFG, state
    )
    assert base.traded_mwh > 0
    assert wide.traded_mwh > 0
    assert wide.slippage_eur / wide.traded_mwh > base.slippage_eur / base.traded_mwh
    assert wide.accounting_error_eur < 1e-6
    np.testing.assert_array_equal(state.half_spread, _state(day).half_spread)  # not mutated


@pytest.mark.parametrize("scale", [0.0, -1.0, float("nan"), float("inf")])
def test_the_spread_scale_must_be_a_positive_number(scale: float) -> None:
    with pytest.raises(ValueError, match="spread_scale"):
        Variant("X", "continuous", ASSET, "M1", spread_scale=scale)


def test_the_sensitivities_scale_the_half_spread_of_b3_only() -> None:
    scaled = {v.name: v for v in sensitivity_variants(ASSET, CFG) if v.spread_scale != 1.0}
    expected = {f"B3|half_spread_scale={s:g}" for s in CFG.sensitivities.half_spread_scale}
    assert set(scaled) == expected - {"B3|half_spread_scale=1"}
    b3 = benchmarks(ASSET, CFG)["B3"]
    for v in scaled.values():
        assert (v.fill_model, v.participation_cap, v.step_minutes, v.imbalance) == (
            b3.fill_model,
            b3.participation_cap,
            b3.step_minutes,
            b3.imbalance,
        )
