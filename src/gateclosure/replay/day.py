"""Everything the replay of one delivery day needs, as plain arrays (cheap to send to workers).

Times are int64 microseconds since the Unix epoch, UTC. Trades are those with a leg in the
reference zone and a known timestamp, sorted by contract and time; contract j owns rows
offsets[j]:offsets[j + 1].
"""

import datetime as dt
from dataclasses import dataclass, field

import numpy as np
import polars as pl
from numpy.typing import NDArray

FloatArray = NDArray[np.float64]
IntArray = NDArray[np.int64]
US_PER_MINUTE = 60_000_000
EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def to_us(ts: dt.datetime) -> int:
    return (ts - EPOCH) // dt.timedelta(microseconds=1)


def from_us(us: int) -> dt.datetime:
    return EPOCH + dt.timedelta(microseconds=int(us))


@dataclass(frozen=True)
class DayInput:
    day: dt.date
    period_hours: float
    start_us: IntArray  # (K,) delivery start of each contract
    gct_us: IntArray  # (K,) gate closure
    open_us: int  # earliest trading time of the day's contracts
    halts_us: tuple[tuple[int, int], ...]  # continuous-trading halts [start, end)
    da_price: FloatArray  # (K,) day-ahead price
    id1_gct: FloatArray  # (K,) NaN where the contract did not trade in the window
    id3_gct: FloatArray  # (K,)
    ida_price: dict[str, FloatArray]  # auction -> (K,) clearing price, NaN where none
    offsets: IntArray  # (K + 1,)
    trade_ts_us: IntArray  # (N,)
    trade_price: FloatArray  # (N,)
    trade_energy: FloatArray  # (N,) MWh
    fallback_half_spread: FloatArray  # (B,) EUR/MWh by bucket of minutes to gate closure
    fallback_sigma: FloatArray  # (B,)
    bucket_edges_minutes: tuple[int, ...] = field(default=())
    # Published imbalance prices per contract (EUR/MWh), NaN where none; None without them.
    imbalance_long_price: FloatArray | None = None
    imbalance_short_price: FloatArray | None = None
    # Expected cost of staying short (short price - late price) and long (late price - long
    # price) per contract, EUR/MWh, estimated from earlier days only; None without them.
    imbalance_short_premium: FloatArray | None = None
    imbalance_long_premium: FloatArray | None = None

    @property
    def n_contracts(self) -> int:
        return int(self.start_us.shape[0])

    def contract_trades(self, j: int) -> slice:
        return slice(int(self.offsets[j]), int(self.offsets[j + 1]))

    def truncated(self, t_us: int) -> "DayInput":
        """The same day with every trade at or after t removed (no-look-ahead tests)."""
        keep = self.trade_ts_us < t_us
        contract = np.repeat(np.arange(self.n_contracts), np.diff(self.offsets))
        counts = np.bincount(contract[keep], minlength=self.n_contracts)
        offsets = np.concatenate([[0], np.cumsum(counts)]).astype(np.int64)
        return DayInput(
            day=self.day,
            period_hours=self.period_hours,
            start_us=self.start_us,
            gct_us=self.gct_us,
            open_us=self.open_us,
            halts_us=self.halts_us,
            da_price=self.da_price,
            id1_gct=self.id1_gct,
            id3_gct=self.id3_gct,
            ida_price=self.ida_price,
            offsets=offsets,
            trade_ts_us=self.trade_ts_us[keep],
            trade_price=self.trade_price[keep],
            trade_energy=self.trade_energy[keep],
            fallback_half_spread=self.fallback_half_spread,
            fallback_sigma=self.fallback_sigma,
            bucket_edges_minutes=self.bucket_edges_minutes,
            imbalance_long_price=self.imbalance_long_price,
            imbalance_short_price=self.imbalance_short_price,
            imbalance_short_premium=self.imbalance_short_premium,
            imbalance_long_premium=self.imbalance_long_premium,
        )


def _us(column: pl.Series) -> IntArray:
    return column.dt.cast_time_unit("us").dt.epoch("us").to_numpy().astype(np.int64)


def trade_arrays(
    zone_trades: pl.DataFrame, starts: pl.Series
) -> tuple[IntArray, IntArray, FloatArray, FloatArray]:
    """offsets, ts, price, energy for the trades of the contracts `starts` (in that order)."""
    order = pl.DataFrame({"delivery_start_utc": starts}).with_row_index("contract")
    rows = (
        zone_trades.select("delivery_start_utc", "trade_ts_utc", "price_eur_mwh", "energy_mwh")
        .join(order, on="delivery_start_utc")
        .sort("contract", "trade_ts_utc", maintain_order=True)
    )
    counts = np.bincount(rows["contract"].to_numpy(), minlength=starts.len())
    offsets = np.concatenate([[0], np.cumsum(counts)]).astype(np.int64)
    return (
        offsets,
        _us(rows["trade_ts_utc"]),
        rows["price_eur_mwh"].to_numpy().astype(np.float64),
        rows["energy_mwh"].to_numpy().astype(np.float64),
    )
