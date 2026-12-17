"""Circular block bootstrap over delivery days: weights, point estimates and intervals."""

import numpy as np
import pytest

from gateclosure.stats.bootstrap import (
    BootstrapConfig,
    block_length,
    bootstrap,
    day_weights,
    mean_of_days,
    median_from_histogram,
    median_of_days,
    ratio_of_sums,
)

CONFIG = BootstrapConfig(n_resamples=500, level=0.9, seed=7)


def test_weights_resample_whole_days_with_replacement() -> None:
    w = day_weights(10, 300, seed=1)
    assert w.shape == (300, 10)
    assert (w.sum(axis=1) == 10).all()
    assert np.array_equal(w, w.round())
    assert np.array_equal(w, day_weights(10, 300, seed=1))
    assert not np.array_equal(w, day_weights(10, 300, seed=2))


def test_zero_days_is_an_error() -> None:
    with pytest.raises(ValueError, match="at least one day"):
        day_weights(0, 10, seed=1)


def test_point_estimate_uses_every_day_once_and_lies_inside_the_interval() -> None:
    values = np.array([1.0, 2.0, 3.0, 10.0, 4.0])
    est = bootstrap(mean_of_days(values), len(values), CONFIG)
    assert est.value == pytest.approx(4.0)
    assert est.low <= est.value <= est.high
    assert (est.n_days, est.n_resamples, est.seed, est.level) == (5, 500, 7, 0.9)


def test_a_constant_statistic_has_a_degenerate_interval() -> None:
    est = bootstrap(mean_of_days(np.full(8, 3.5)), 8, CONFIG)
    assert est.low == est.value == est.high == pytest.approx(3.5)


def test_ratio_of_sums_pools_volume_rather_than_averaging_daily_shares() -> None:
    near_gc = np.array([1.0, 90.0])
    total = np.array([10.0, 100.0])
    est = bootstrap(ratio_of_sums(near_gc, total), 2, CONFIG)
    assert est.value == pytest.approx(91 / 110)


def test_histogram_median_matches_the_median_of_the_pooled_observations() -> None:
    bins = np.array([5.0, 0.1, 1.0, 2.0])  # unsorted on purpose
    counts = np.array([[1.0, 3.0, 0.0, 2.0], [0.0, 1.0, 4.0, 1.0]])
    pooled = np.repeat(np.tile(bins, 2), counts.ravel().astype(int))
    stat = median_from_histogram(counts, bins)
    assert stat(np.ones((1, 2)))[0] == pytest.approx(np.quantile(pooled, 0.5, method="lower"))
    only_day_two = stat(np.array([[0.0, 1.0]]))[0]
    assert only_day_two == pytest.approx(1.0)


def test_median_of_days() -> None:
    stat = median_of_days(np.array([7.0, 1.0, 4.0]))
    assert stat(np.ones((1, 3)))[0] == 4.0
    assert stat(np.array([[3.0, 0.0, 0.0]]))[0] == 7.0


def test_one_day_blocks_are_the_plain_bootstrap_of_days() -> None:
    rng = np.random.default_rng(3)
    draws = rng.integers(0, 12, size=(50, 12))
    plain = np.zeros((50, 12))
    np.add.at(plain, (np.arange(50)[:, None], draws), 1.0)
    np.testing.assert_array_equal(day_weights(12, 50, 3, 1), plain)


def _splits_into_runs(rest: np.ndarray, k: int, blocks: int) -> bool:
    """Whether `rest` is exactly the sum of `blocks` circular runs of k consecutive days."""
    if blocks == 0:
        return not rest.any()
    n = rest.size
    for i in range(n):
        run = [(i + j) % n for j in range(k)]
        if all(rest[d] >= 1 for d in run):
            rest[run] -= 1
            if _splits_into_runs(rest, k, blocks - 1):
                return True
            rest[run] += 1
    return False


def test_blocks_are_runs_of_consecutive_days_that_wrap_around() -> None:
    n, k = 20, 5
    w = day_weights(n, 400, 11, k)
    assert (w.sum(axis=1) == n).all()
    for row in w[:60]:
        assert _splits_into_runs(row.copy(), k, n // k)
    wraps = [row for row in w if row[-1] and row[0] and not row[n // 2]]
    assert wraps  # some blocks run from the last day of the window to the first


def test_a_short_window_uses_blocks_of_half_its_length() -> None:
    assert block_length(345, 7) == 7
    assert block_length(10, 7) == 5
    assert block_length(3, 7) == 1
    assert block_length(1, 7) == 1
    est = bootstrap(mean_of_days(np.arange(10.0)), 10, CONFIG.model_copy(update={"block_days": 7}))
    assert est.block_days == 5


def test_blocks_widen_the_interval_of_days_that_move_together() -> None:
    rng = np.random.default_rng(0)
    days = np.zeros(400)
    for i in range(1, days.size):  # AR(1) with a lag-one correlation of 0.8
        days[i] = 0.8 * days[i - 1] + rng.normal()
    plain = bootstrap(mean_of_days(days), days.size, CONFIG)
    blocks = bootstrap(mean_of_days(days), days.size, CONFIG.model_copy(update={"block_days": 14}))
    assert blocks.value == plain.value
    assert blocks.high - blocks.low > 1.5 * (plain.high - plain.low)
