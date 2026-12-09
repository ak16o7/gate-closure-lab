"""Day-block bootstrap: weights, point estimates and intervals."""

import numpy as np
import pytest

from gateclosure.stats.bootstrap import (
    BootstrapConfig,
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
