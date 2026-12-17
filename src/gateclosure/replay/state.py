"""Decision steps and per-contract market state, built only from trades before each step.

For every step t and contract j (arrays of shape (steps, contracts)):

* mark: VWAP of the trades in [t - w, t). Else the last trade before t. Else day-ahead
* mark_age_min: minutes since the last trade before t (inf if none)
* last_price: the last trade before t (NaN if none)
* half_spread: Roll estimator sqrt(-cov(dp_i, dp_{i-1})) on the trade-to-trade price changes
  in [t - r, t), if there are enough pairs and the autocovariance is negative. Else the
  fallback for the bucket of minutes to gate closure (from earlier delivery days)
* sigma: std of the same price changes, with the same kind of fallback.

These use `searchsorted(..., side="left")` at t, so a trade stamped exactly t is unseen. The
fill window of an order placed at t is [t, min(t + step, GC)): `win_lo:win_hi` index the
day's trade arrays, `win_volume` and `win_vwap` summarise it. A trade stamped exactly at the
next decision belongs to the next window, so no fill the next decision knows about uses it.
Fill windows are used to execute orders, never to decide them.
"""

from dataclasses import dataclass
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from gateclosure.replay.day import US_PER_MINUTE, DayInput, FloatArray, IntArray


@dataclass(frozen=True)
class MarketState:
    steps_us: IntArray  # (S,)
    step_minutes: int
    mark: FloatArray  # (S, K)
    mark_age_min: FloatArray
    half_spread: FloatArray
    sigma: FloatArray
    minutes_to_gct: FloatArray
    win_lo: IntArray
    win_hi: IntArray
    win_volume: FloatArray
    win_vwap: FloatArray
    roll_defined: NDArray[np.bool_]  # half_spread came from Roll, not the fallback
    last_price: FloatArray  # (S, K) last trade before t, NaN if none

    @property
    def n_steps(self) -> int:
        return int(self.steps_us.shape[0])


def decision_steps(day: DayInput, step_minutes: int) -> IntArray:
    """Steps on the step_minutes grid from the contracts' opening to the last gate closure."""
    step = step_minutes * US_PER_MINUTE
    first = -(-day.open_us // step) * step
    last = int(day.gct_us.max())
    return np.arange(first, last, step, dtype=np.int64)


def bucket_index(
    minutes: FloatArray, edges: tuple[int, ...], *, upper_closed: bool = False
) -> IntArray:
    """Bucket of minutes to gate closure: [edge_i, edge_{i+1}), or (edge_i, edge_{i+1}] with
    `upper_closed`. The last bucket is open."""
    side: Literal["left", "right"] = "left" if upper_closed else "right"
    idx = np.searchsorted(np.asarray(edges, dtype=np.float64), minutes, side=side) - 1
    return np.clip(idx, 0, len(edges) - 1).astype(np.int64)


def _cum(values: FloatArray) -> FloatArray:
    return np.concatenate([[0.0], np.cumsum(values)])


def market_state(
    day: DayInput,
    steps_us: IntArray,
    *,
    step_minutes: int,
    vwap_window_minutes: int,
    roll_window_minutes: int,
    roll_min_pairs: int,
    sigma_min_changes: int,
) -> MarketState:
    s, k = steps_us.shape[0], day.n_contracts
    shape = (s, k)
    mark = np.empty(shape)
    last_price = np.full(shape, np.nan)
    age = np.full(shape, np.inf)
    half = np.full(shape, np.nan)
    sigma = np.full(shape, np.nan)
    roll = np.zeros(shape, dtype=bool)
    win_lo = np.zeros(shape, dtype=np.int64)
    win_hi = np.zeros(shape, dtype=np.int64)
    win_volume = np.zeros(shape)
    win_vwap = np.full(shape, np.nan)
    t = steps_us.astype(np.int64)
    vwap_back = vwap_window_minutes * US_PER_MINUTE
    roll_back = roll_window_minutes * US_PER_MINUTE
    step = step_minutes * US_PER_MINUTE
    minutes_to_gct = (day.gct_us[None, :] - t[:, None]) / US_PER_MINUTE

    for j in range(k):
        rows = day.contract_trades(j)
        ts = day.trade_ts_us[rows]
        p = day.trade_price[rows]
        e = day.trade_energy[rows]
        base = rows.start
        n = ts.shape[0]

        hi = np.searchsorted(ts, t, side="left")
        lo_v = np.searchsorted(ts, t - vwap_back, side="left")
        cum_e, cum_pe = _cum(e), _cum(p * e)
        energy = cum_e[hi] - cum_e[lo_v]
        with np.errstate(invalid="ignore", divide="ignore"):
            vwap = (cum_pe[hi] - cum_pe[lo_v]) / energy
        last = np.where(hi > 0, p[np.maximum(hi - 1, 0)] if n else 0.0, np.nan)
        mark[:, j] = np.where(energy > 0, vwap, np.where(hi > 0, last, day.da_price[j]))
        last_price[:, j] = last
        if n:
            age[:, j] = np.where(hi > 0, (t - ts[np.maximum(hi - 1, 0)]) / US_PER_MINUTE, np.inf)

        # Trade-to-trade changes: change i is p_i - p_{i-1} (i >= 1). Pair i is
        # (change i, change i-1) (i >= 2). Window trades are [lo_r, hi).
        lo_r = np.searchsorted(ts, t - roll_back, side="left")
        change = np.zeros(n)
        if n > 1:
            change[1:] = np.diff(p)
        prev = np.zeros(n)
        if n > 2:
            prev[2:] = change[1:-1]
        paired = np.zeros(n)
        if n > 2:
            paired[2:] = 1.0
        c1, c2 = _cum(change), _cum(change**2)
        cxy, cx, cy = _cum(change * prev * paired), _cum(change * paired), _cum(prev * paired)

        n_changes = hi - lo_r - 1
        a = np.minimum(lo_r + 1, hi)
        sum1, sum2 = c1[hi] - c1[a], c2[hi] - c2[a]
        n_pairs = hi - lo_r - 2
        b = np.minimum(lo_r + 2, hi)
        sxy, sx, sy = cxy[hi] - cxy[b], cx[hi] - cx[b], cy[hi] - cy[b]
        with np.errstate(invalid="ignore", divide="ignore"):
            cov = sxy / n_pairs - (sx / n_pairs) * (sy / n_pairs)
            var = (sum2 - sum1**2 / n_changes) / (n_changes - 1)
        roll_ok = (n_pairs >= roll_min_pairs) & (cov < 0)
        roll[:, j] = roll_ok
        half[:, j] = np.where(roll_ok, np.sqrt(np.where(roll_ok, -cov, 0.0)), np.nan)
        sigma_ok = n_changes >= sigma_min_changes
        sigma[:, j] = np.where(
            sigma_ok, np.sqrt(np.maximum(np.where(sigma_ok, var, 0.0), 0.0)), np.nan
        )

        end = np.minimum(t + step, day.gct_us[j])
        f_lo = np.searchsorted(ts, t, side="left")
        f_hi = np.maximum(np.searchsorted(ts, end, side="left"), f_lo)
        volume = cum_e[f_hi] - cum_e[f_lo]
        win_lo[:, j], win_hi[:, j] = base + f_lo, base + f_hi
        win_volume[:, j] = volume
        with np.errstate(invalid="ignore", divide="ignore"):
            win_vwap[:, j] = np.where(volume > 0, (cum_pe[f_hi] - cum_pe[f_lo]) / volume, np.nan)

    buckets = bucket_index(minutes_to_gct, day.bucket_edges_minutes)
    half = np.where(np.isnan(half), day.fallback_half_spread[buckets], half)
    sigma = np.where(np.isnan(sigma), day.fallback_sigma[buckets], sigma)
    return MarketState(
        steps_us=t,
        step_minutes=step_minutes,
        mark=mark,
        mark_age_min=age,
        half_spread=half,
        sigma=sigma,
        minutes_to_gct=minutes_to_gct,
        win_lo=win_lo,
        win_hi=win_hi,
        win_volume=win_volume,
        win_vwap=win_vwap,
        roll_defined=roll,
        last_price=last_price,
    )


def halted(day: DayInput, steps_us: IntArray) -> NDArray[np.bool_]:
    """True where a step falls inside a continuous-trading halt."""
    out = np.zeros(steps_us.shape[0], dtype=bool)
    for start, end in day.halts_us:
        out |= (steps_us >= start) & (steps_us < end)
    return out
