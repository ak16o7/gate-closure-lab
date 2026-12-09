"""A synthetic delivery day built straight into a DayInput, dense enough for the Roll estimator.

Each contract trades around a random-walk mid with a bid-ask bounce; trades cluster in the
hours before gate closure, some share a timestamp (one aggressor, several fills), and none
fall inside the two halts.
"""

import datetime as dt

import numpy as np

from gateclosure.replay.day import US_PER_MINUTE, DayInput, to_us

DAY = dt.date(2026, 3, 10)
MIDNIGHT_UTC = dt.datetime(2026, 3, 9, 23, 0, tzinfo=dt.UTC)  # 00:00 Europe/Madrid (CET)
EDGES = (0, 15, 30, 60, 120, 240, 480)
QUARTER_US = 15 * US_PER_MINUTE


def _vwap(ts: np.ndarray, p: np.ndarray, e: np.ndarray, lo: int, hi: int) -> float:
    inside = (ts >= lo) & (ts <= hi)
    volume = e[inside].sum()
    return float((p[inside] * e[inside]).sum() / volume) if volume > 0 else float("nan")


def synthetic_day(
    seed: int = 0, n_contracts: int = 32, trades_per_contract: int = 240, half_spread: float = 0.8
) -> DayInput:
    rng = np.random.default_rng(seed)
    t0 = to_us(MIDNIGHT_UTC)
    start = t0 + QUARTER_US * np.arange(n_contracts, dtype=np.int64)
    gct = start - 60 * US_PER_MINUTE
    open_us = t0 - (8 * 60 + 40) * US_PER_MINUTE  # D-1 15:20 local
    halts = (
        (t0 - 120 * US_PER_MINUTE, t0 - 100 * US_PER_MINUTE),  # D-1 22:00-22:20 local
        (t0 + 600 * US_PER_MINUTE, t0 + 620 * US_PER_MINUTE),  # D 10:00-10:20 local
    )
    hour = np.arange(n_contracts) / 4.0
    da = 70.0 + 40.0 * np.sin(2 * np.pi * (hour - 6) / 24) + rng.normal(0, 6, n_contracts)
    offsets = [0]
    all_ts: list[np.ndarray] = []
    all_p: list[np.ndarray] = []
    all_e: list[np.ndarray] = []
    id1 = np.full(n_contracts, np.nan)
    id3 = np.full(n_contracts, np.nan)
    for j in range(n_contracts):
        left = np.sort(480 * rng.beta(1.0, 2.5, size=trades_per_contract))[::-1]
        ts = gct[j] - (left * US_PER_MINUTE).astype(np.int64)
        ts = ts - ts % 1_000_000  # one-second stamps
        dup = rng.random(ts.size) < 0.3
        ts[1:][dup[1:]] = ts[:-1][dup[1:]]  # one aggressor filling several orders
        ts = np.maximum.accumulate(ts)
        keep = np.ones(ts.size, dtype=bool)
        for h0, h1 in halts:
            keep &= ~((ts >= h0) & (ts < h1))
        ts = ts[keep]
        mid = da[j] + np.cumsum(rng.normal(0, 0.6, ts.size))
        price = np.round(mid + half_spread * rng.choice([-1.0, 1.0], ts.size), 2)
        energy = rng.choice([0.1, 0.25, 0.5, 1.0, 2.5], ts.size)
        all_ts.append(ts)
        all_p.append(price)
        all_e.append(energy)
        offsets.append(offsets[-1] + ts.size)
        id1[j] = _vwap(ts, price, energy, int(gct[j] - 60 * US_PER_MINUTE), int(gct[j]))
        id3[j] = _vwap(ts, price, energy, int(gct[j] - 180 * US_PER_MINUTE), int(gct[j]))
    ida = {
        "IDA1": da + rng.normal(0, 5, n_contracts),
        "IDA2": da + rng.normal(0, 6, n_contracts),
        "IDA3": np.where(hour >= 12, da + rng.normal(0, 7, n_contracts), np.nan),
    }
    return DayInput(
        day=DAY,
        period_hours=0.25,
        start_us=start,
        gct_us=gct,
        open_us=int(open_us),
        halts_us=tuple((int(a), int(b)) for a, b in halts),
        da_price=da,
        id1_gct=id1,
        id3_gct=id3,
        ida_price=ida,
        offsets=np.asarray(offsets, dtype=np.int64),
        trade_ts_us=np.concatenate(all_ts).astype(np.int64),
        trade_price=np.concatenate(all_p),
        trade_energy=np.concatenate(all_e),
        fallback_half_spread=np.full(len(EDGES), 0.6),
        fallback_sigma=np.full(len(EDGES), 2.5),
        bucket_edges_minutes=EDGES,
    )
