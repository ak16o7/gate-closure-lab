"""The battery LP over one delivery day (HiGHS via highspy).

Per quarter-hour k (length dt hours), with committed net sold position P_k (MWh):

* charge_k, discharge_k in [0, power] (MW, grid side), soc_k in [soc_min, soc_max] (MWh);
* soc_k = soc_{k-1} + sqrt(eta) dt charge_k - dt discharge_k / sqrt(eta), soc_0 = initial,
  soc_K = terminal;
* sum_k dt discharge_k / sqrt(eta) <= cycles x energy (energy drawn from the cells);
* new trades buy_k, sell_k in [0, limit_k] (limit 0 where the contract cannot be traded now);
* delivered energy minus market position is imbalance:
  dt (discharge_k - charge_k) - (P_k + sell_k - buy_k) = long_k - short_k.

Objective (minimised, EUR): sum_k buy_price_k buy_k - sell_price_k sell_k
+ degradation dt discharge_k + penalty (long_k + short_k). Its negative is the plan's value net
of degradation. `set_imbalance_prices` replaces the penalty by prices: short_k then costs
short_price_k per MWh and long_k earns long_price_k. The model is built once per day; each
solve only changes costs and bounds, so HiGHS warm-starts from the previous basis.
"""

from dataclasses import dataclass

import highspy
import numpy as np
from numpy.typing import NDArray

from gateclosure.strategy.config import AssetConfig

FloatArray = NDArray[np.float64]
BLOCKS = ("charge", "discharge", "soc", "buy", "sell", "long", "short")


@dataclass(frozen=True)
class Plan:
    """One LP solution. Energies in MWh per quarter-hour, powers in MW."""

    objective_eur: float
    charge_mw: FloatArray
    discharge_mw: FloatArray
    soc_mwh: FloatArray
    buy_mwh: FloatArray
    sell_mwh: FloatArray
    long_mwh: FloatArray
    short_mwh: FloatArray


class InfeasiblePlanError(RuntimeError):
    """HiGHS did not return an optimal solution (cannot happen with imbalance slack)."""


class BessLp:
    def __init__(
        self,
        asset: AssetConfig,
        n_periods: int,
        period_hours: float,
        *,
        degradation_eur_per_mwh: float,
        imbalance_penalty_eur_mwh: float,
    ) -> None:
        self.k = n_periods
        self.dt = period_hours
        self.asset = asset
        k, dt = n_periods, period_hours
        eta = asset.one_way_efficiency
        inf = highspy.kHighsInf
        e = asset.energy_mwh
        self._col = {
            name: np.arange(i * k, (i + 1) * k, dtype=np.int32) for i, name in enumerate(BLOCKS)
        }
        n_col, n_row = len(BLOCKS) * k, 2 * k + 1

        cost = np.zeros(n_col)
        cost[self._col["discharge"]] = degradation_eur_per_mwh * dt
        cost[self._col["long"]] = imbalance_penalty_eur_mwh
        cost[self._col["short"]] = imbalance_penalty_eur_mwh
        lower = np.zeros(n_col)
        upper = np.full(n_col, inf)
        upper[self._col["charge"]] = asset.power_mw
        upper[self._col["discharge"]] = asset.power_mw
        lower[self._col["soc"]] = asset.soc_min_share * e
        upper[self._col["soc"]] = asset.soc_max_share * e
        terminal = self._col["soc"][-1]
        lower[terminal] = upper[terminal] = asset.terminal_soc_share * e
        upper[self._col["buy"]] = 0.0
        upper[self._col["sell"]] = 0.0

        row_lower = np.zeros(n_row)
        row_upper = np.zeros(n_row)
        row_lower[0] = row_upper[0] = asset.initial_soc_share * e
        row_lower[2 * k] = -inf
        row_upper[2 * k] = asset.max_cycles_per_day * e

        entries: list[list[tuple[int, float]]] = [[] for _ in range(n_col)]
        for j in range(k):
            soc_row, bal_row = j, k + j
            entries[self._col["charge"][j]] = [(soc_row, -eta * dt), (bal_row, -dt)]
            entries[self._col["discharge"][j]] = [
                (soc_row, dt / eta),
                (bal_row, dt),
                (2 * k, dt / eta),
            ]
            soc_entries = [(soc_row, 1.0)]
            if j + 1 < k:
                soc_entries.append((j + 1, -1.0))
            entries[self._col["soc"][j]] = soc_entries
            entries[self._col["buy"][j]] = [(bal_row, 1.0)]
            entries[self._col["sell"][j]] = [(bal_row, -1.0)]
            entries[self._col["long"][j]] = [(bal_row, -1.0)]
            entries[self._col["short"][j]] = [(bal_row, 1.0)]

        lp = highspy.HighsLp()
        lp.num_col_ = n_col
        lp.num_row_ = n_row
        lp.col_cost_ = cost
        lp.col_lower_ = lower
        lp.col_upper_ = upper
        lp.row_lower_ = row_lower
        lp.row_upper_ = row_upper
        lp.a_matrix_.format_ = highspy.MatrixFormat.kColwise
        lp.a_matrix_.start_ = np.cumsum([0] + [len(c) for c in entries]).astype(np.int32)
        lp.a_matrix_.index_ = np.array([r for c in entries for r, _ in c], dtype=np.int32)
        lp.a_matrix_.value_ = np.array([v for c in entries for _, v in c], dtype=np.float64)

        self._highs = highspy.Highs()  # type: ignore[no-untyped-call]
        self._highs.setOptionValue("output_flag", False)
        self._highs.passModel(lp)
        self._trade_cols = np.concatenate([self._col["buy"], self._col["sell"]])
        self._slack_cols = np.concatenate([self._col["long"], self._col["short"]])
        self._penalty = imbalance_penalty_eur_mwh
        self._balance_rows = np.arange(k, 2 * k, dtype=np.int32)

    def set_imbalance_prices(self, short_price: FloatArray, long_price: FloatArray) -> None:
        """Price imbalance instead of penalising it: a short MWh costs short_price, a long MWh
        earns long_price. short_price >= long_price everywhere, or long and short together
        would be a free source of value and the LP unbounded."""
        if short_price.shape != (self.k,) or long_price.shape != (self.k,):
            raise ValueError("one imbalance price per period")
        if not (np.isfinite(short_price).all() and np.isfinite(long_price).all()):
            raise ValueError("imbalance prices must be finite")
        if (short_price < long_price).any():
            raise ValueError("the short price must not lie below the long price")
        costs = np.concatenate([-long_price, short_price])
        self._highs.changeColsCost(2 * self.k, self._slack_cols, costs)

    def set_imbalance_penalty(self) -> None:
        """Back to the penalty: imbalance only where nothing else is feasible."""
        costs = np.full(2 * self.k, self._penalty)
        self._highs.changeColsCost(2 * self.k, self._slack_cols, costs)

    def solve(
        self,
        *,
        position_mwh: FloatArray,
        buy_price: FloatArray,
        sell_price: FloatArray,
        trade_limit_mwh: FloatArray,
    ) -> Plan:
        """Best plan given committed positions (net sold, MWh) and today's tradable prices."""
        h, k = self._highs, self.k
        limit = np.where(trade_limit_mwh > 0, trade_limit_mwh, 0.0)
        prices = np.concatenate(
            [np.where(limit > 0, buy_price, 0.0), -np.where(limit > 0, sell_price, 0.0)]
        )
        h.changeColsCost(2 * k, self._trade_cols, prices)
        h.changeColsBounds(2 * k, self._trade_cols, np.zeros(2 * k), np.concatenate([limit, limit]))
        h.changeRowsBounds(k, self._balance_rows, position_mwh, position_mwh)  # type: ignore[attr-defined]
        h.run()
        if h.getModelStatus() != highspy.HighsModelStatus.kOptimal:
            raise InfeasiblePlanError(str(h.getModelStatus()))
        x = np.asarray(h.getSolution().col_value)
        c = self._col
        return Plan(
            objective_eur=float(h.getInfo().objective_function_value),
            charge_mw=x[c["charge"]],
            discharge_mw=x[c["discharge"]],
            soc_mwh=x[c["soc"]],
            buy_mwh=x[c["buy"]],
            sell_mwh=x[c["sell"]],
            long_mwh=x[c["long"]],
            short_mwh=x[c["short"]],
        )

    def dispatch(self, position_mwh: FloatArray) -> Plan:
        """Physical schedule for fixed positions: least imbalance, then least degradation."""
        zeros = np.zeros(self.k)
        return self.solve(
            position_mwh=position_mwh, buy_price=zeros, sell_price=zeros, trade_limit_mwh=zeros
        )
