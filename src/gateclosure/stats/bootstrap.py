"""Circular block bootstrap over delivery days (SPEC 6).

Trades within a day are dependent, and so are neighbouring days: market conditions carry
over from one day to the next. The resampling unit is therefore a block of `block_days`
consecutive delivery days (Politis and Romano's circular block bootstrap). Each resample
joins blocks that start at random days, wrapping from the last day of the window to the
first, until it holds as many days as the window. A window shorter than two blocks uses
blocks of half its length. With `block_days` = 1 this is the plain bootstrap of days.

Each resample is a vector of day multiplicities (weights). Statistics are written as
functions of per-day aggregates and those weights, so a CI over tens of millions of trades
costs a few small matrix products. Days must be in date order.
"""

from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, Field

from gateclosure.config import DEFAULT_CONFIG_DIR, load_yaml_model

FloatArray = NDArray[np.float64]


class BootstrapConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    n_resamples: int = Field(ge=100)
    level: float = Field(gt=0, lt=1)
    seed: int
    block_days: int = Field(default=1, ge=1)


class _StatsConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    bootstrap: BootstrapConfig


MIN_DEFINED_SHARE = 0.99


class UndefinedStatisticError(ValueError):
    """A statistic has no value on the window: too few observations."""


def load_bootstrap_config(config_dir: Path = DEFAULT_CONFIG_DIR) -> BootstrapConfig:
    return load_yaml_model(config_dir / "stats.yaml", _StatsConfig).bootstrap


def resampling_text(block_days: int) -> str:
    """How the intervals resample days, for the methods sections of the reports."""
    if block_days > 1:
        return (
            f"a circular block bootstrap that resamples runs of {block_days} consecutive "
            "delivery days"
        )
    return "a bootstrap that resamples whole delivery days"


@dataclass(frozen=True)
class Estimate:
    value: float
    low: float
    high: float
    n_days: int
    n_resamples: int
    seed: int
    level: float
    block_days: int


def block_length(n_days: int, block_days: int) -> int:
    """Days per block: `block_days`, or half the window when it is shorter than two blocks."""
    return max(1, min(block_days, n_days // 2))


@lru_cache(maxsize=8)
def day_weights(n_days: int, n_resamples: int, seed: int, block_days: int = 1) -> FloatArray:
    """(n_resamples, n_days) multiplicities of each day in each resample.

    Cached (one draw per window, seed and block length). The returned array is read-only.
    """
    if n_days < 1:
        raise ValueError("bootstrap needs at least one day")
    k = block_length(n_days, block_days)
    rng = np.random.default_rng(seed)
    starts = rng.integers(0, n_days, size=(n_resamples, -(-n_days // k)))
    draws = ((starts[:, :, None] + np.arange(k)) % n_days).reshape(n_resamples, -1)[:, :n_days]
    weights = np.zeros((n_resamples, n_days))
    np.add.at(weights, (np.arange(n_resamples)[:, None], draws), 1.0)
    weights.flags.writeable = False
    return weights


def bootstrap(
    statistic: Callable[[FloatArray], FloatArray],
    n_days: int,
    config: BootstrapConfig,
    *,
    min_defined_share: float = MIN_DEFINED_SHARE,
) -> Estimate:
    """Point estimate (all weights 1) and percentile interval over day resamples.

    `statistic` maps a (k, n_days) weight matrix to k values. A resample can draw no day
    with an observation, which leaves a ratio undefined there. Such resamples are dropped
    from the interval, and the statistic is refused when the point estimate is undefined
    or more than 1 - min_defined_share of resamples are (1% by default).
    """
    with np.errstate(divide="ignore", invalid="ignore"):
        point = float(statistic(np.ones((1, n_days)))[0])
        if not np.isfinite(point):
            raise UndefinedStatisticError(
                f"the statistic is undefined on these {n_days} delivery days (no observations)"
            )
        replicates = statistic(
            day_weights(n_days, config.n_resamples, config.seed, config.block_days)
        )
    finite = replicates[np.isfinite(replicates)]
    if finite.size < min_defined_share * replicates.size:
        raise UndefinedStatisticError(
            f"the statistic is undefined in {replicates.size - finite.size} of "
            f"{replicates.size} resamples of {n_days} delivery days"
        )
    tail = (1.0 - config.level) / 2.0
    low, high = np.quantile(finite, [tail, 1.0 - tail])
    return Estimate(
        value=point,
        low=float(low),
        high=float(high),
        n_days=n_days,
        n_resamples=config.n_resamples,
        seed=config.seed,
        level=config.level,
        block_days=block_length(n_days, config.block_days),
    )


def mean_of_days(values: FloatArray) -> Callable[[FloatArray], FloatArray]:
    """Mean of a per-day quantity (e.g. volume per day)."""
    return lambda w: (w @ values) / w.sum(axis=1)


def ratio_of_sums(
    numerator: FloatArray, denominator: FloatArray
) -> Callable[[FloatArray], FloatArray]:
    """Pooled share, e.g. volume in the last hour / all volume."""
    return lambda w: (w @ numerator) / (w @ denominator)


def median_from_histogram(
    counts: FloatArray, bin_values: FloatArray
) -> Callable[[FloatArray], FloatArray]:
    """Median of pooled observations given per-day counts (n_days, n_bins) over sorted bins."""
    order = np.argsort(bin_values)
    sorted_values = bin_values[order]
    sorted_counts = counts[:, order]

    def statistic(w: FloatArray) -> FloatArray:
        totals = w @ sorted_counts
        cumulative = np.cumsum(totals, axis=1)
        half = cumulative[:, -1:] / 2.0
        index = (cumulative < half).sum(axis=1)
        return sorted_values[np.minimum(index, len(sorted_values) - 1)]

    return statistic


def median_of_days(values: FloatArray) -> Callable[[FloatArray], FloatArray]:
    """Median across days of a per-day quantity (days repeated by their weight)."""
    order = np.argsort(values)
    sorted_values = values[order]

    def statistic(w: FloatArray) -> FloatArray:
        cumulative = np.cumsum(w[:, order], axis=1)
        half = cumulative[:, -1:] / 2.0
        index = (cumulative < half).sum(axis=1)
        return sorted_values[np.minimum(index, len(sorted_values) - 1)]

    return statistic


def pooled_quantile(
    values: FloatArray, day_index: NDArray[np.int64], q: float, *, chunk: int = 100
) -> Callable[[FloatArray], FloatArray]:
    """Quantile of pooled observations, each weighted by its delivery day's multiplicity.

    `day_index[i]` is the position (0..n_days-1) of observation i's delivery day.
    """
    if not 0.0 <= q <= 1.0:
        raise ValueError("q must lie in [0, 1]")
    order = np.argsort(values, kind="stable")
    sorted_values = values[order]
    sorted_days = day_index[order]

    def statistic(w: FloatArray) -> FloatArray:
        out = np.empty(w.shape[0])
        for start in range(0, w.shape[0], chunk):
            block = w[start : start + chunk][:, sorted_days]
            cumulative = np.cumsum(block, axis=1)
            target = q * cumulative[:, -1:]
            index = (cumulative < target).sum(axis=1)
            out[start : start + chunk] = sorted_values[np.minimum(index, len(sorted_values) - 1)]
        return out

    return statistic


def std_from_moments(
    count: FloatArray, total: FloatArray, total_sq: FloatArray
) -> Callable[[FloatArray], FloatArray]:
    """Pooled standard deviation from per-day count, sum and sum of squares."""

    def statistic(w: FloatArray) -> FloatArray:
        n = w @ count
        mean = (w @ total) / n
        variance = (w @ total_sq) / n - mean**2
        return np.sqrt(np.maximum(variance, 0.0))

    return statistic


def day_positions(
    days: NDArray[np.object_] | list[object], all_days: list[object]
) -> NDArray[np.int64]:
    """Map each observation's delivery day to its position in `all_days`."""
    position = {day: i for i, day in enumerate(all_days)}
    return np.array([position[d] for d in days], dtype=np.int64)
