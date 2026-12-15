"""Fill models M0..M3 (SPEC Phase 3). An order placed at t fills against the contract's trades
in (t, min(t + step, GC)]. OMIE publishes trades, not orders, so every model is an
assumption about how the order would have filled against those trades.

* M0, naive ("what most backtests do"): the full quantity at the window VWAP, or at the mark
  if nothing traded. No size limit.
* M1, aggressive / taker (headline): price = mark +/- (half_spread + kappa sigma sqrt(q / V)),
  q <= cap x V, where V is the window volume. No fill if V = 0. taker_price picks what
  replaces the mark: "last", the last trade before t (the freshest price the decision could
  see), or "window", the VWAP of the window's own trades (the order works through the window
  alongside the trades that make up V, so it pays the level the market moved to).
* M2, passive / maker: a limit at mark -/+ half_spread fills only against trades printing
  strictly through it (below for a buy, above for a sell), q <= cap x their volume, at the
  limit. The rest is cancelled at the end of the window.
* M3, hybrid: M2 until `switch_minutes` before gate closure, then M1.
"""

import math
from dataclasses import dataclass

from gateclosure.replay.day import FloatArray

BUY, SELL = 1, -1
MODELS = ("M0", "M1", "M2", "M3")
TAKER_PRICES = ("mark", "last", "window")


@dataclass(frozen=True)
class Order:
    contract: int
    side: int  # BUY or SELL
    qty_mwh: float
    mark: float
    half_spread: float
    sigma: float
    minutes_to_gct: float
    last: float = math.nan  # last trade before t, NaN if the contract has not traded


@dataclass(frozen=True)
class Fill:
    qty_mwh: float
    price: float  # NaN when nothing filled
    model: str  # the model that set the price (M3 reports M1 or M2)


NO_FILL = float("nan")


def fill_m0(order: Order, prices: FloatArray, energies: FloatArray) -> Fill:
    volume = float(energies.sum())
    price = float(prices @ energies) / volume if volume > 0 else order.mark
    return Fill(order.qty_mwh, price, "M0")


def fill_m1(
    order: Order,
    energies: FloatArray,
    cap: float,
    kappa: float,
    *,
    prices: FloatArray | None = None,
    reference: str = "mark",
) -> Fill:
    """Taker fill around a reference price: the mark, the last trade before t, or the VWAP
    of the window (which needs `prices`)."""
    volume = float(energies.sum())
    if volume <= 0:
        return Fill(0.0, NO_FILL, "M1")
    qty = min(order.qty_mwh, cap * volume)
    cost = order.half_spread + kappa * order.sigma * math.sqrt(qty / volume)
    if reference == "window":
        if prices is None:
            raise ValueError("a window-priced taker fill needs the window's prices")
        level = float(prices @ energies) / volume
    elif reference == "last" and math.isfinite(order.last):
        level = order.last
    else:
        level = order.mark
    return Fill(qty, level + order.side * cost, "M1")


def fill_m2(order: Order, prices: FloatArray, energies: FloatArray, cap: float) -> Fill:
    limit = order.mark - order.side * order.half_spread
    through = prices < limit if order.side == BUY else prices > limit
    volume = float(energies[through].sum())
    qty = min(order.qty_mwh, cap * volume)
    return Fill(qty, limit if qty > 0 else NO_FILL, "M2")


def execute(
    model: str,
    order: Order,
    prices: FloatArray,
    energies: FloatArray,
    *,
    cap: float,
    kappa: float,
    switch_minutes: float,
    taker_price: str = "mark",
) -> Fill:
    if taker_price not in TAKER_PRICES:
        raise ValueError(f"unknown taker price {taker_price!r}, expected one of {TAKER_PRICES}")
    if model == "M0":
        return fill_m0(order, prices, energies)
    if model == "M1":
        return fill_m1(order, energies, cap, kappa, prices=prices, reference=taker_price)
    if model == "M2":
        return fill_m2(order, prices, energies, cap)
    if model == "M3":
        if order.minutes_to_gct <= switch_minutes:
            return fill_m1(order, energies, cap, kappa, prices=prices, reference=taker_price)
        return fill_m2(order, prices, energies, cap)
    raise ValueError(f"unknown fill model {model!r}, expected one of {MODELS}")
